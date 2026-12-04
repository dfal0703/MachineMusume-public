"""경기 워커가 하는 일. 소켓과 프로세스를 모르는 순수 함수라서 그 자리에서 시험할 수 있다.

    validate_bundle(blob)             업로드 검증: 번들 읽기 + 경기와 맞는지 + 샌드박스에서 시험 실행 (sdk.runner)
    run_match(spec, units, ...)       경기를 끝까지 계산해 (결과 요약, [리플레이 바이트]) 를 돌려준다

경기 규칙(관측·행동, 실격 기준, 순위, 리플레이 형식)은 `sim.race.run_race` 의 것이고, 방 규칙(개인당 출전 모델 수, 봇)은
`sim.rules.run_room_race` 의 것이다 (클라이언트 PC 가 만든 sim/). 이 모듈은 그 바깥을 맡는다: 요청 검증, 설정 만들기,
**경기 전체의 벽시계 한도**(run_race 의 should_stop 으로), 결과에 주인(사용자)과 칸 붙이기.
모델 실행은 sdk.runner 가 한다. OS 수준 격리(계정, 네트워크 없음, 메모리 한도)는 이 코드의 일이 아니라 워커 서비스와 자식 프로세스가 건다.

요청 자체가 잘못됐거나 한도를 넘으면 JobError. 번들이 규칙에 어긋나거나 모델이 트랩하는 것은 오류가 아니라 '결과'다
(번들 검증은 ok=False, 경기는 그 유닛의 실격 dq 코드). 사용자에게 이유를 보여 줘야 하기 때문이다.
"""
import math
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))  # 저장소 루트 (sim, sdk, common 패키지)
for _p in (_HERE, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import sim  # noqa: E402
from sdk import bundle, runner  # noqa: E402
from sim.arena import ArenaConfig  # noqa: E402
from sim.race import MAX_DURATION, VALID_REPLAY_HZ, RaceCancelled  # noqa: E402
from sim.rules import Entry, RoomOptions, RulesError, model_fingerprint, run_room_race  # noqa: E402

SIM_NAME = "race"
MAX_UNITS = 32            # sim.race.run_race 의 상한과 같다
MAX_USER_CHARS = 64
MAX_MESSAGE_CHARS = 300
CONFIG_FIELDS = {"track_length", "lane_width", "duration", "weather", "first_obstacle_x",
                 "obstacle_gap", "obstacle_height", "obstacle_depth"}
TUPLE_FIELDS = {"obstacle_gap", "obstacle_height", "obstacle_depth"}


class JobError(Exception):
    """요청이 잘못됐거나 한도를 넘었다. code 는 짧은 영문 식별자."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _short(text):
    text = str(text)
    return text if len(text) <= MAX_MESSAGE_CHARS else text[:MAX_MESSAGE_CHARS] + "…"


def _is_int(v):
    return type(v) is int


# ---------- 업로드 검증 ----------

def validate_bundle(blob, sim_name=None, steps=200, limits=None):
    """번들을 읽고, 경기와 계약이 맞는지(interface, 관측·행동 차원) 보고, 샌드박스에서 무작위 관측으로 steps 번 돌려 본다.
    돌려 본 스텝당 연산량이 **대표 모델 등록 기준**(sdk.runner.UPLOAD_MAX_FUEL_PER_STEP = 1,000,000, 사용자 결정)을 넘으면 too_heavy 로 거절한다.
    (결과 payload, []) 를 돌려준다. 번들이 규칙에 어긋나는 것은 오류가 아니라 ok=False 결과다.

    보고서의 fingerprint 는 같은 모델인지 가르는 지문이다(sim.rules.model_fingerprint: 모델 본체와 데이터의 해시, 이름과 세대는 안 본다).
    클라이언트가 서버에 있는 모델과 같은 모델인지 볼 때 쓴다(방은 같은 모델을 여러 번 내도 막지 않는다). generation 은 번들에 적힌 세대 표시(올린 사람이 적은 값, 검증하지 않는다)다."""
    if sim_name not in (None, SIM_NAME):
        raise JobError("unknown_sim", f"알 수 없는 경기 종류: {sim_name!r} (가능: {SIM_NAME!r})")
    try:
        b = bundle.read_bundle(blob)
        m = b.manifest
        if m["interface"] != sim.INTERFACE_VERSION:
            raise runner.PolicyError("interface_mismatch", f"모델의 interface {m['interface']} 이 경기의 {sim.INTERFACE_VERSION} 과 다르다")
        if (m["obs_dim"], m["act_dim"]) != (sim.OBS_DIM, sim.ACT_DIM):
            raise runner.PolicyError("dim_mismatch", f"모델의 차원 ({m['obs_dim']}, {m['act_dim']}) 이 경기의 ({sim.OBS_DIM}, {sim.ACT_DIM}) 와 다르다")
        r = runner.PolicyRunner(b, seed=0, limits=limits or runner.Limits())
        rep = runner.trial_run(r, steps=steps, seed=0)
        runner.check_upload(rep)
    except bundle.BundleError as e:
        return {"ok": False, "kind": "validate_bundle", "error": {"source": "bundle", "code": e.code, "message": _short(e.message)}}, []
    except runner.PolicyError as e:
        return {"ok": False, "kind": "validate_bundle", "error": {"source": "runner", "code": e.code, "message": _short(e.message)}}, []
    return {"ok": True, "kind": "validate_bundle", "report": {
        "name": b.manifest["name"], "obs_dim": r.obs_dim, "act_dim": r.act_dim, "steps": rep.steps,
        "max_fuel_per_step": rep.max_fuel_per_step, "violations": rep.violations, "bundle_bytes": len(blob),
        "fingerprint": model_fingerprint(blob).hex(), "generation": bundle.generation_of(b.manifest)}}, []


# ---------- 경기 ----------

def _arena_config(raw):
    if raw is None:
        return ArenaConfig()
    if not isinstance(raw, dict):
        raise JobError("bad_request", "config 는 객체여야 한다")
    unknown = sorted(set(raw) - CONFIG_FIELDS)
    if unknown:
        raise JobError("bad_request", f"알 수 없는 설정 항목: {unknown}")
    kwargs = {}
    for key, value in raw.items():
        if key in TUPLE_FIELDS:
            if not isinstance(value, (list, tuple)) or len(value) != 2 or not all(type(x) in (int, float) and math.isfinite(x) for x in value):
                raise JobError("bad_request", f"{key} 는 유한한 수 두 개의 목록이어야 한다")
            value = tuple(float(x) for x in value)
        elif key == "weather":
            if not isinstance(value, str):
                raise JobError("bad_request", "weather 는 문자열이어야 한다")
        elif type(value) not in (int, float) or not math.isfinite(value):
            raise JobError("bad_request", f"{key} 는 유한한 수여야 한다")
        kwargs[key] = value
    try:
        cfg = ArenaConfig(**kwargs)
    except (TypeError, ValueError) as e:
        raise JobError("bad_request", _short(e)) from None
    return cfg


def _check_spec(spec):
    if not isinstance(spec, dict):
        raise JobError("bad_request", "spec 은 객체여야 한다")
    name = spec.get("sim", SIM_NAME)
    if name != SIM_NAME:
        raise JobError("unknown_sim", f"알 수 없는 경기 종류: {name!r} (가능: {SIM_NAME!r})")
    seed = spec.get("seed", 0)
    if not _is_int(seed) or not (0 <= seed < 2 ** 31):
        raise JobError("bad_request", "seed 는 0 이상 2^31 미만의 정수여야 한다")
    hz = spec.get("replay_hz", 25)
    if not _is_int(hz) or hz not in VALID_REPLAY_HZ:
        raise JobError("bad_request", f"replay_hz 는 {VALID_REPLAY_HZ} 중 하나여야 한다")
    config = _arena_config(spec.get("config"))
    return seed, hz, config


def _check_units(units):
    """요청의 유닛(사람 모델)을 sim.rules.Entry 목록으로 바꾼다. 봇은 spec 의 options 에 있어서 여기에는 사람 모델만 온다."""
    if not isinstance(units, list) or len(units) > MAX_UNITS:
        raise JobError("bad_request", f"유닛은 {MAX_UNITS}개 이하의 목록이어야 한다")
    entries = []
    for u in units:
        if not isinstance(u, dict) or not isinstance(u.get("user"), str) or not isinstance(u.get("bundle"), (bytes, bytearray)):
            raise JobError("bad_request", "유닛은 {user: 문자열, slot: 정수(선택), bundle: 바이트} 여야 한다")
        if not (1 <= len(u["user"]) <= MAX_USER_CHARS) or not u["user"].isprintable():
            raise JobError("bad_request", f"user 는 1~{MAX_USER_CHARS}자의 출력 가능한 문자열이어야 한다")
        slot = u.get("slot", 1)  # 칸을 안 주면 1번 칸 (칸 번호의 범위는 규칙이 검사한다)
        if not _is_int(slot):
            raise JobError("bad_request", "slot 은 정수여야 한다")
        entries.append(Entry(u["user"], slot, bytes(u["bundle"])))
    return entries


def _room_options(raw):
    try:
        return RoomOptions() if raw is None else RoomOptions.from_dict(raw)
    except RulesError as e:
        raise JobError(e.code, e.message) from None


def run_match(spec, units, wall_seconds=60.0, limits=None):
    """경기를 끝까지 계산한다. units: [{"user": 주인, "slot": 대표 모델 칸(선택, 기본 1), "bundle": 번들 바이트}, ...] (순서가 라인 번호,
    봇은 그 뒤에 온다).

    spec: {"seed": 정수, "config": {ArenaConfig 항목들}, "replay_hz": 25, "options": {"kind", "models_per_player", "bots"}}  (모두 선택)
    돌려주는 값: (요약 dict, [리플레이 바이트]). 요약은 sim.race.RaceResult.to_dict() 에 "options" 를 더하고, 유닛마다
    "user"(주인, 봇이면 ""), "slot"(봇이면 0), "bot_id"(사람이면 "") 를 붙인 것이다. 유닛의 "name" 은 라인 이름(주인 아이디, 한 사람이
    둘 이상 내면 "아이디#칸", 봇은 봇 이름)이다.
    방 규칙을 어기면(개인당 모델 수, 같은 칸 중복, 없는 봇...) 규칙의 코드(too_many_models, unknown_bot...)로 JobError.
    모델이 규칙을 어기면 그 유닛만 실격이고(sim 이 처리) 경기는 계속된다.
    wall_seconds 안에 끝나지 않으면 JobError('match_timeout'). 이 경우 결과를 내지 않는다.
    마감은 run_race 의 should_stop 으로 건다: 제어 스텝마다(경기 시간 0.02초마다) 시각을 확인하고, 넘었으면 run_race 가 자기 반복문에서
    RaceCancelled 를 올린다. 그래서 모델의 트랩으로 둔갑하지 않고, 소멸자에서 삼켜지지 않고, 어느 스레드에서든 동작한다.
    """
    seed, replay_hz, config = _check_spec(spec)
    options = _room_options(spec.get("options"))
    entries = _check_units(units)
    if not (config.duration <= MAX_DURATION):
        raise JobError("bad_request", f"경기 시간은 {MAX_DURATION:g}초 이하여야 한다")
    started = time.monotonic()
    deadline = started + wall_seconds
    try:
        result = run_room_race(options, entries, seed=seed, config=config, replay_hz=replay_hz, limits=limits or runner.Limits(),
                               should_stop=lambda: time.monotonic() > deadline)
    except RaceCancelled:
        raise JobError("match_timeout", f"경기 계산이 {wall_seconds:g}초 안에 끝나지 않았다") from None
    except RulesError as e:  # 방 규칙 위반 (RulesError 는 ValueError 이므로 먼저 잡는다)
        raise JobError(e.code, _short(e.message)) from None
    except ValueError as e:  # sim 이 설정 상한(시간, 트랙 길이 등)을 어긴 요청을 거절한 것
        raise JobError("bad_request", _short(e)) from None
    payload = {"ok": True, "kind": "match", "sim": SIM_NAME, **result.race.to_dict(), "options": options.to_dict(),
               "replay_bytes": len(result.race.replay), "wall_seconds": round(time.monotonic() - started, 3)}
    for u, lane in zip(payload["units"], result.lineup.lanes):
        u["user"], u["slot"], u["bot_id"] = lane.owner, lane.slot, lane.bot_id
    return payload, [result.race.replay]
