"""훈련장: 학습 프로그램이 조종하는 유닛(기본 하나)이 달리며 관측을 주고 행동을 받는다. **보상은 주지 않는다.**

학습 프로그램(어떤 언어든)이 이 환경과 주고받는 것은 관측 벡터와 행동 벡터뿐이다. 학습 목표는 사용자가 정한다.
경기와 같은 Arena 를 쓰므로 물리와 관측·행동 형식이 경기와 똑같다. (장애물 배치만 시드로 달라진다)

    env = TrainingEnv(weather="rain")
    obs = env.reset(seed=1)
    while True:
        obs, done, info = env.step(action)     # action: 길이 ACT_DIM, [-1, 1]
        if done: break

조종하는 유닛이 둘 이상이면(`units=2`, 훈련장 방에서 개인당 출전 모델 수가 2~3일 때) 관측은 (units, OBS_DIM), 행동은 (units, ACT_DIM)이고
`info`의 `distance`, `finished`, `fallen`은 유닛마다의 목록이다. 한 판은 조종하는 유닛이 모두 결승선을 지나거나 제한 시간이 되면 끝난다.

이 클래스는 파이썬 라이브러리다. **학습 프로그램과의 기본 연결 방식이 파이썬 라이브러리**이고(사용자 동의, 2026-11-16),
다른 언어의 학습 프로그램을 위한 통신 방식(소켓 등)은 나중에 이것 위에 얹는다.
"""
import numpy as np

from . import ACT_DIM, OBS_DIM
from .arena import Arena, ArenaConfig, WEATHERS


class TrainingEnv:
    obs_dim = OBS_DIM
    act_dim = ACT_DIM

    def __init__(self, weather="clear", duration=None, track_length=None, bots=(), units=1):
        """duration, track_length 를 생략하면 경기와 같은 기본값(ArenaConfig)을 쓴다.

        bots: 같은 트랙에 함께 달릴 봇의 id 들 (sim.bots). 훈련장 방의 "봇 추가" 옵션이다. 봇은 다른 라인을 달리고,
        학습하는 유닛은 0번 라인부터다. 학습하는 쪽의 관측에는 다른 유닛이 들어 있지 않고, 봇이 있으면 info["rivals"]에
        봇들이 앞으로 간 거리가 들어간다. 봇을 쓰려면 sdk(wasmtime)가 필요하다.

        units: 학습 프로그램이 조종하는 유닛의 수 (기본 1). 1 이면 관측·행동·정보의 모양이 위의 설명 그대로이고,
        2 이상이면 유닛 차원이 앞에 붙는다. 유닛과 봇을 합쳐 32개까지.
        """
        if weather not in WEATHERS:
            raise ValueError(f"알 수 없는 날씨 {weather!r} (가능: {sorted(WEATHERS)})")
        from . import bots as bots_mod
        if isinstance(units, bool) or not isinstance(units, int) or units < 1:
            raise ValueError(f"조종하는 유닛 수는 1 이상의 정수여야 한다 (받은 값: {units!r})")
        self.units = units
        self.bots = tuple(bots)
        if units + len(self.bots) > 32:
            raise ValueError(f"조종하는 유닛({units}개)과 봇({len(self.bots)}개)을 합쳐 32개까지")
        for b in self.bots:
            try:
                bots_mod.get(b)
            except bots_mod.BotError as e:
                raise ValueError(str(e)) from None
        d = ArenaConfig()
        self.config = ArenaConfig(weather=weather,
                                  duration=d.duration if duration is None else float(duration),
                                  track_length=d.track_length if track_length is None else float(track_length))
        self.arena = None
        self.seed = None
        self._done = True
        self._runners = []
        self._obs = None

    def reset(self, seed=None):
        """새 에피소드를 시작하고 첫 관측을 돌려준다. seed 를 생략하면 무작위로 정하고 self.seed 에 남긴다."""
        if seed is None:
            seed = int(np.random.SeedSequence().entropy % (2 ** 31))
        self.seed = int(seed)
        self.arena = Arena(self.units + len(self.bots), self.config, self.seed)
        self._runners = []
        if self.bots:
            from sdk import runner as runner_mod            # 봇이 있을 때만 wasmtime 이 필요하다
            from . import bots as bots_mod
            for i, bot_id in enumerate(self.bots):
                self._runners.append(runner_mod.load(bots_mod.bundle(bot_id), seed=(self.seed * 1000 + i + 1) & 0x7FFFFFFF))
        self._done = False
        self._obs = self.arena.observe()
        return self._mine(self._obs)

    def _mine(self, per_unit):
        """유닛별 배열에서 조종하는 유닛의 것만: 유닛이 하나면 그 유닛의 것, 둘 이상이면 (units, ...)."""
        return per_unit[0] if self.units == 1 else per_unit[:self.units].copy()

    def step(self, action):
        """행동을 적용하고 (관측, 끝났는가, 정보)를 돌려준다. 정보에는 보상이 없다.

        action: 유닛이 하나면 (ACT_DIM,), 둘 이상이면 (units, ACT_DIM). 값은 [-1, 1]로 잘리고 NaN 은 0 이 된다.
        """
        if self.arena is None or self._done:
            raise RuntimeError("reset() 을 먼저 부른다 (에피소드가 끝났으면 다시 reset())")
        a = np.asarray(action, dtype=np.float64)
        want = (ACT_DIM,) if self.units == 1 else (self.units, ACT_DIM)
        if a.shape != want:
            raise ValueError(f"행동은 {want} 모양이어야 한다 (받은 모양: {a.shape})")
        actions = np.zeros((self.units + len(self.bots), ACT_DIM))
        actions[:self.units] = a.reshape(self.units, ACT_DIM)
        if self._runners:
            from sdk import runner as runner_mod
            for i, r in enumerate(self._runners):
                if r is None:
                    continue
                try:
                    actions[self.units + i] = r.step(self._obs[self.units + i])
                except runner_mod.PolicyError:
                    self._runners[i] = None                 # 오류가 난 봇은 이후 토크 0 으로 서 있는다 (경기의 실격과 같다)
        self.arena.step(actions)
        progress = self.arena.progress()
        finished = progress[:self.units] >= self.config.track_length
        self._done = bool(finished.all()) or self.arena.time_up
        fallen = self.arena.fallen()[:self.units]
        if self.units == 1:
            info = {"time": self.arena.time, "distance": float(progress[0]), "finished": bool(finished[0]), "fallen": bool(fallen[0])}
        else:
            info = {"time": self.arena.time, "distance": [float(x) for x in progress[:self.units]],
                    "finished": [bool(x) for x in finished], "fallen": [bool(x) for x in fallen]}
        if self.bots:
            info["rivals"] = [float(x) for x in progress[self.units:]]
        self._obs = self.arena.observe()
        return self._mine(self._obs), self._done, info

    def poses(self):
        """화면에 그리기 위한 몸체 자세 (sim.replay 와 같은 형식): (유닛 수, 몸체 수, 7). 조종하는 유닛이 먼저이고 봇이 뒤에 온다."""
        return self.arena.poses()
