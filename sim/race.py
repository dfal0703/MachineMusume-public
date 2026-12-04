"""경기: 참가자의 모델 번들들을 샌드박스에서 실행하며 Arena 에서 경기를 끝까지 계산한다. 서버의 경기 워커가 부르는 함수다.

    result = run_race([번들_바이트, ...], seed=123, config=ArenaConfig(weather="rain"))
    result.ranking        # 순위대로 라인 번호
    result.replay         # 리플레이(바이트). sim.replay.Replay.from_bytes 로 읽는다

이 함수는 입출력이 없다(파일, 네트워크, 시계를 쓰지 않는다). 번들 바이트를 받아 결과를 돌려줄 뿐이다.
OS 수준의 격리(별도 프로세스, 네트워크 없음, 메모리·시간 한도)는 이 함수를 부르는 서버 워커의 몫이다.

규칙(실격 기준, 순위 계산)은 **임시(제안)** 이다:
- 번들을 읽거나 인스턴스화하지 못하면, 차원이나 인터페이스 버전이 맞지 않으면, 경기 중 모델이 오류(연산량 초과 등)를 내면
  그 유닛은 실격이다. 실격이 되면 그 뒤로는 토크 0 으로 서 있다(쓰러진다).
- 순위: 실격이 아닌 유닛이 먼저. 그중 결승선을 넘은 유닛이 먼저(빠른 순), 못 넘었으면 멀리 간 순.
"""
import math
from dataclasses import asdict, dataclass

import numpy as np
from sdk import bundle as _bundle
from sdk import runner as _runner

from . import ACT_DIM, CONTROL_HZ, INTERFACE_VERSION, OBS_DIM
from .arena import Arena, ArenaConfig
from .replay import Replay

VALID_REPLAY_HZ = (50, 25, 10, 5)


class RaceCancelled(Exception):
    """`should_stop` 이 참을 돌려줘서 경기를 중단했다. 결과는 없다. `time` 은 중단한 시점의 경기 시간(초)이다.

    이 예외는 run_race 자신의 반복문에서 올라오므로 샌드박스 러너가 삼키거나 그 유닛의 실격으로 바꿀 수 없다.
    """

    def __init__(self, time):
        super().__init__(f"경기가 {time:.2f}초 시점에서 중단됐다")
        self.time = time

# 경기 설정의 상한. 서버가 사용자 요청에서 설정을 만들더라도 서버를 오래 묶지 못하게 이 함수가 직접 막는다.
MAX_DURATION = 120.0        # 초
MAX_TRACK_LENGTH = 1000.0   # m


@dataclass
class UnitResult:
    lane: int
    name: str            # manifest 의 이름. 읽지 못했으면 ""
    distance: float      # 출발선에서 앞으로 간 거리 (m)
    finished: bool
    finish_time: float   # 결승선을 넘은 시각(초). 못 넘었으면 -1
    dq: str              # 실격 사유 코드. 정상이면 ""
    dq_message: str
    dq_time: float       # 실격된 시각(초). 정상이면 -1
    violations: int      # 행동에 NaN/무한대를 낸 제어 스텝 수
    max_fuel: int        # 제어 스텝 하나에 쓴 최대 연산량


@dataclass
class RaceResult:
    seed: int
    config: dict
    units: list
    ranking: list        # 순위대로 라인 번호
    time_used: float     # 계산한 경기 시간(초)
    replay: bytes

    def to_dict(self):
        """JSON 으로 보낼 수 있는 요약 (리플레이 제외)."""
        d = asdict(self)
        del d["replay"]
        return d


def rank(units):
    """UnitResult 목록을 순위대로 정렬한 라인 번호를 돌려준다."""
    def key(u):
        return (u.dq != "", not u.finished, u.finish_time if u.finished else math.inf, -u.distance, u.lane)
    return [u.lane for u in sorted(units, key=key)]


def _load(blob, lane, seed, limits):
    """(runner, 이름, 실격 코드, 실격 메시지). 실패하면 runner 는 None."""
    try:
        b = _bundle.read_bundle(blob)
    except _bundle.BundleError as e:
        return None, "", e.code, e.message
    name = b.manifest["name"]
    m = b.manifest
    if m["interface"] != INTERFACE_VERSION:
        return None, name, "interface_mismatch", f"모델의 interface {m['interface']} 이 경기의 {INTERFACE_VERSION} 과 다르다"
    if m["obs_dim"] != OBS_DIM or m["act_dim"] != ACT_DIM:
        return None, name, "dim_mismatch", f"모델의 차원 ({m['obs_dim']}, {m['act_dim']}) 이 경기의 ({OBS_DIM}, {ACT_DIM}) 와 다르다"
    try:
        return _runner.PolicyRunner(b, seed=(seed * 1000 + lane) & 0x7FFFFFFF, limits=limits), name, "", ""
    except _runner.PolicyError as e:
        return None, name, e.code, e.message


def run_race(bundles, seed, config=ArenaConfig(), replay_hz=25, limits=_runner.Limits(), should_stop=None):
    """경기를 끝까지 계산한다.

    should_stop: (선택) 인자 없는 함수. **제어 스텝마다 한 번**(경기 시간 0.02초마다) 부르고, 참을 돌려주면 `RaceCancelled` 를 올리고
    중단한다. 벽시계 마감이 필요한 호출자가 `lambda: time.monotonic() > deadline` 처럼 쓴다. 중단까지 걸리는 시간은 최대 한 제어 스텝의
    계산 시간이다(유닛마다 연산량 한도 5,000,000 은 약 8ms 이하이므로 유닛 10개가 모두 한도를 쓰면 약 80ms). should_stop 이 올린 예외는
    그대로 밖으로 나간다.
    """
    if should_stop is not None and not callable(should_stop):
        raise TypeError("should_stop 은 인자 없는 함수여야 한다")
    n = len(bundles)
    if not (1 <= n <= 32):
        raise ValueError("참가 유닛은 1~32개")
    if replay_hz not in VALID_REPLAY_HZ:
        raise ValueError(f"replay_hz 는 {VALID_REPLAY_HZ} 중 하나")
    every = CONTROL_HZ // replay_hz

    runners, names = [], []
    units = [UnitResult(lane=i, name="", distance=0.0, finished=False, finish_time=-1.0, dq="", dq_message="",
                        dq_time=-1.0, violations=0, max_fuel=0) for i in range(n)]
    for i, blob in enumerate(bundles):
        r, name, code, msg = _load(blob, i, seed, limits)
        runners.append(r)
        units[i].name = name
        if code:
            units[i].dq, units[i].dq_message, units[i].dq_time = code, msg, 0.0

    for label, v, hi in (("경기 시간", config.duration, MAX_DURATION), ("트랙 길이", config.track_length, MAX_TRACK_LENGTH)):
        if not math.isfinite(v) or v > hi:
            raise ValueError(f"{label}은 유한한 값이고 {hi:g} 이하여야 한다 (받은 값: {v})")
    steps = int(round(config.duration * CONTROL_HZ))
    if steps < 1:
        raise ValueError("경기 시간은 1제어 스텝(0.02초) 이상")
    arena = Arena(n, config, seed)
    frames = [arena.poses()]
    for k in range(1, steps + 1):
        if should_stop is not None and should_stop():
            raise RaceCancelled(arena.time)
        obs = arena.observe()
        actions = np.zeros((n, ACT_DIM), dtype=np.float64)
        for i, r in enumerate(runners):
            u = units[i]
            if r is None or u.dq:
                continue
            try:
                actions[i] = r.step(obs[i])
            except _runner.PolicyError as e:
                u.dq, u.dq_message, u.dq_time = e.code, e.message, arena.time
                runners[i] = None
                continue
            u.max_fuel = max(u.max_fuel, r.last_fuel)
            u.violations = r.violations
        arena.step(actions)
        xs = arena.progress()
        for i, u in enumerate(units):
            u.distance = float(xs[i])
            if not u.finished and xs[i] >= config.track_length:
                u.finished, u.finish_time = True, arena.time
        if k % every == 0:
            frames.append(arena.poses())
        if all(u.finished or u.dq for u in units):
            break
    if (k % every) != 0:
        frames.append(arena.poses())          # 마지막 장면은 항상 넣는다
    replay = Replay.from_poses(np.stack(frames), replay_hz).to_bytes()
    return RaceResult(seed=int(seed), config=asdict(config), units=units, ranking=rank(units),
                      time_used=arena.time, replay=replay)
