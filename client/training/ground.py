"""훈련장 방: 내 모델(들)을 봇과 함께 달리게 하며, 한 판이 끝날 때마다 모델의 세대를 올리고 훈련 데이터를 로컬에 저장한다. Qt 를 쓰지 않는다.

사용자가 정한 훈련장의 성격 (docs/MODEL_INTERFACE.md):
- **개인방**이다: 내 모델만 낼 수 있다. 라인 수, 봇, 개인당 출전 모델 수(1~3)를 정한다 (`sim.rules.RoomOptions`, kind="training").
- **로컬**에서 계산하고 로컬에 저장한다. 서버는 관여하지 않는다.
- **한 판을 거칠 때마다 출전한 모델의 세대가 1 오르고, 그 판이 훈련 데이터로 저장된다.** 끝까지 가지 못하고 중단한 판(`reset()`을 다시 부르거나
  `abort()`)은 세던 판이 아니라서 세대도 데이터도 남기지 않는다. 봇은 세대가 오르지 않는다.
- 환경은 **보상을 주지 않는다.** 학습 목표는 학습 프로그램이 정한다.

학습 프로그램(파이썬)이 쓰는 방법 — 환경을 직접 조종:

    store = ModelStore()
    me = store.create("내 모델")
    ground = TrainingGround(store, [me.id], bots=("stander", "lurcher"))
    for episode in range(100):
        obs = ground.reset()
        done = False
        while not done:
            obs, done, info = ground.step(policy(obs))      # 마지막 step 에서 세대가 오르고 훈련 데이터가 저장된다
        print(info["generations"])                          # {"m1": 구해진 세대}
    store.save_bundle(me.id, 학습한_번들)                    # sdk.bundle.pack_mlp(...)

모델이 번들로 이미 있으면 학습 프로그램 없이도 한 판을 돌릴 수 있다: `ground.play()` (번들의 정책이 샌드박스에서 유닛을 조종한다).
"""
import dataclasses
import os
import subprocess
import sys
import time

import numpy as np

from sdk import bundle as _bundle
from sdk import runner as _runner
from sim import ACT_DIM, CONTROL_HZ, INTERFACE_VERSION, OBS_DIM
from sim import rules as _rules
from sim.training import TrainingEnv

from . import records as _records
from .store import DEFAULT_KEEP_EPISODES, StoreError


class TrainingGround:
    def __init__(self, store, model_ids, *, options=None, bots=(), lanes=None, weather="clear", duration=None, track_length=None,
                 record=True, keep_episodes=DEFAULT_KEEP_EPISODES):
        """
        store: ModelStore.  model_ids: 이 방에 낼 내 모델들의 번호 (개인당 출전 모델 수만큼, 1~3개).
        options: 방 옵션(`sim.rules.RoomOptions`, kind="training"). 생략하면 아래 bots, lanes 로 만든다.
        bots, lanes: 방에 넣을 봇의 id 들과 라인 수(생략하면 8, 모자라면 늘린다). options 를 줬다면 쓰지 않는다.
        weather, duration, track_length: 경기 설정 (생략하면 경기와 같은 기본값).
        record: 판이 끝날 때 훈련 데이터를 저장한다 (끄면 세대만 오른다).
        keep_episodes: 모델마다 남기는 훈련 데이터 판 수. 넘으면 오래된 것부터 지운다.

        규칙(`sim.rules.RulesError`): 모델이 하나도 없음(empty_lineup), 같은 모델을 두 번 냄(duplicate_entry),
        내용이 같은 모델(duplicate_model), 개인당 출전 모델 수 초과(too_many_models), 라인 수 초과(too_many_units).
        없는 모델은 StoreError("no_such_model").
        """
        ids = list(model_ids)
        if options is None:
            n = len(ids)
            bots = tuple(bots)
            lane_count = lanes if lanes is not None else min(max(_rules.DEFAULT_LANES, n + len(bots)), _rules.LANES_MAX)
            options = _rules.RoomOptions(kind="training", models_per_player=min(max(n, 1), _rules.MODELS_PER_PLAYER_MAX),
                                         lanes=lane_count, bots=bots)
        elif bots or lanes is not None:
            raise TypeError("options 를 줄 때는 bots, lanes 를 따로 주지 않는다 (options 에 넣는다)")
        if not isinstance(options, _rules.RoomOptions):
            raise TypeError("options 는 RoomOptions 여야 한다")
        if options.kind != "training":
            raise _rules.RulesError("bad_room_kind", f"훈련장 방의 종류는 'training' 이어야 한다 (받은 것: {options.kind!r})")
        if not ids:
            raise _rules.RulesError("empty_lineup", "훈련장에 낼 모델이 하나도 없다")
        if len(set(ids)) != len(ids):
            dup = next(i for i in ids if ids.count(i) > 1)
            raise _rules.RulesError("duplicate_entry", f"같은 모델({dup})을 두 번 낼 수 없다")
        if len(ids) > options.models_per_player:
            raise _rules.RulesError("too_many_models", f"이 방({options.kind_label})에는 모델을 {options.models_per_player}개까지만 낼 수 있다")
        if len(ids) + len(options.bots) > options.lanes:
            raise _rules.RulesError("too_many_units", f"출전 유닛({len(ids) + len(options.bots)}개)이 라인 수({options.lanes})를 넘는다")
        for model_id in ids:
            store.get(model_id)                                     # 없으면 StoreError
        seen = {}
        for model_id in ids:                                        # 같은 모델은 한 번만: 번들이 있는 것끼리 내용으로 가린다
            try:
                fp = _rules.model_fingerprint(store.bundle(model_id))
            except StoreError as e:
                if e.code == "no_bundle":
                    continue
                raise
            if fp in seen:
                raise _rules.RulesError("duplicate_model", f"같은 모델은 한 번만 낼 수 있다 ({seen[fp]} 와 {model_id} 는 내용이 같은 모델이다)")
            seen[fp] = model_id
        if isinstance(keep_episodes, bool) or not isinstance(keep_episodes, int) or keep_episodes < 0:
            raise ValueError("keep_episodes 는 0 이상의 정수여야 한다")

        self.store = store
        self.options = options
        self.model_ids = tuple(ids)
        self.units = len(ids)
        self.record = bool(record)
        self.keep_episodes = keep_episodes
        self.env = TrainingEnv(weather=weather, duration=duration, track_length=track_length, bots=options.bots, units=self.units)
        self.completed = 0          # 이 객체로 끝까지 마친 판 수
        self.aborted = 0            # 중단한 판 수
        self.last_episode_paths = {}    # 마지막으로 끝난 판의 훈련 데이터 파일 {모델 번호: 경로}
        self.last_records = {}          # 마지막으로 끝난 판에서 **새로 세운 최고 기록** {모델 번호: 기록} (records.py). 새 기록이 없으면 비어 있다
        self._running = False
        self._last_obs = None
        self._feed = None               # show() 가 켜는 훈련 보기 (client/viewer/livefeed.py)
        self._viewer = None
        self._show_every = 1
        self._started = 0               # 시작한 판 수 (보여 줄 판을 고르는 데 쓴다)
        self._capture = False           # 이번 판의 자세를 모으는 중인가
        self._frames = None
        self._step_i = 0
        self._clear_recording()

    # ---------- 환경 ----------

    obs_dim = OBS_DIM
    act_dim = ACT_DIM

    @property
    def models(self):
        """이 방에 낸 모델들의 현재 상태 (세대 포함)."""
        return [self.store.get(i) for i in self.model_ids]

    @property
    def generations(self):
        """{모델 번호: 현재 세대}."""
        return {m.id: m.generation for m in self.models}

    @property
    def running(self):
        """끝나지 않은 판이 진행 중인가."""
        return self._running

    def _clear_recording(self):
        self._obs_log, self._act_log, self._dist_log = [], [], []

    def reset(self, seed=None):
        """새 판을 시작하고 첫 관측을 돌려준다. 진행 중이던 판이 있으면 중단한 것으로 친다(세대도 데이터도 남기지 않는다).

        관측의 모양: 모델이 하나면 (OBS_DIM,), 둘 이상이면 (모델 수, OBS_DIM) (`sim.training.TrainingEnv`와 같다).
        """
        if self._running:
            self.aborted += 1
        obs = self.env.reset(seed)
        self._last_obs = np.asarray(obs, dtype=np.float32).reshape(self.units, OBS_DIM).copy()
        self._clear_recording()
        self._started += 1
        self._capture = self._feed is not None and (self._started - 1) % self._show_every == 0       # 보는 중이면 첫 판부터 every 판마다
        self._frames = [np.array(self.env.poses(), dtype=np.float32)] if self._capture else None
        self._step_i = 0
        self._running = True
        return obs

    def abort(self):
        """진행 중인 판을 중단한다 (세대도 데이터도 남기지 않는다). 진행 중이 아니면 아무 일도 없다."""
        if self._running:
            self._running = False
            self.aborted += 1
            self._clear_recording()
            self._capture, self._frames = False, None

    def step(self, action):
        """(관측, 끝났는가, 정보). 행동의 모양은 모델이 하나면 (ACT_DIM,), 둘 이상이면 (모델 수, ACT_DIM). 보상은 없다.

        판이 끝나는 step(done=True)에서 출전한 모델마다 세대가 1 오르고 훈련 데이터가 저장된다. 그때 `info["generations"]`에
        {모델 번호: 새 세대}가 들어 있다.
        """
        if not self._running:
            raise RuntimeError("reset() 을 먼저 부른다 (판이 끝났으면 다시 reset())")
        before = self._last_obs
        obs, done, info = self.env.step(action)                     # 모양이 틀리면 여기서 ValueError (아무것도 기록하지 않는다)
        applied = np.clip(np.nan_to_num(np.asarray(action, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0), -1.0, 1.0)
        self._obs_log.append(before)
        self._act_log.append(applied.reshape(self.units, ACT_DIM).astype(np.float32))
        self._dist_log.append(np.asarray(info["distance"], dtype=np.float32).reshape(self.units))
        self._last_obs = np.asarray(obs, dtype=np.float32).reshape(self.units, OBS_DIM).copy()
        if self._capture:
            self._step_i += 1
            if self._step_i % 2 == 0 or done:                       # 25Hz 로 (제어 50Hz 의 두 스텝에 한 번), 끝나는 순간은 꼭
                self._frames.append(np.array(self.env.poses(), dtype=np.float32))
        if done:
            self._running = False
            info = dict(info, generations=self._finish(info))
        return obs, done, info

    def poses(self):
        """화면에 그리기 위한 몸체 자세 (유닛 수, 몸체 수, 7). 내 모델들이 먼저이고 봇이 뒤에 온다."""
        return self.env.poses()

    def _finish(self, info):
        """판이 끝났다: 모델마다 세대를 올리고, 훈련 데이터를 저장한다."""
        finished = info["finished"] if self.units > 1 else [info["finished"]]
        distance = info["distance"] if self.units > 1 else [info["distance"]]
        obs, act, dist = np.stack(self._obs_log), np.stack(self._act_log), np.stack(self._dist_log)    # (T, units, ...)
        generations, paths, improved = {}, {}, {}
        for u, model_id in enumerate(self.model_ids):
            model = self.store.bump_generation(model_id)
            generations[model_id] = model.generation
            self._update_record(u, model_id, model.generation, dist[:, u], float(distance[u]), bool(finished[u]), float(info["time"]), improved)
            if self.record:
                meta = {"model": model_id, "unit": u, "room_models": list(self.model_ids), "bots": list(self.options.bots), "seed": self.env.seed,
                        "weather": self.env.config.weather, "track_length": self.env.config.track_length, "duration": self.env.config.duration,
                        "finished": bool(finished[u]), "final_distance": float(distance[u]), "time": float(info["time"]), "recorded_at": time.time()}
                paths[model_id] = self.store.record_episode(model_id, model.generation, obs[:, u], act[:, u], dist[:, u], meta)
                self.store.prune_episodes(model_id, self.keep_episodes)
        self.completed += 1
        self.last_episode_paths = paths
        self.last_records = improved
        self._clear_recording()
        if self._capture:
            self._publish_live(info, generations)
            self._capture, self._frames = False, None
        return generations

    def _update_record(self, u, model_id, generation, dist_u, final_distance, finished_at_end, episode_time, improved):
        """유닛 u 의 이 판 결과가 모델의 최고 기록(훈련 랭킹, records.py)이면 저장한다. 공식 조건이 아니면 아무것도 하지 않는다.
        결승선을 넘었는지는 **한 번이라도 넘었으면** 넘은 것이고(경기와 같다), 넘은 시각은 처음 넘은 스텝이다.
        기록을 못 써도(디스크 오류) 훈련은 계속한다."""
        cfg = self.env.config
        if not _records.is_official(cfg.weather, cfg.track_length, cfg.duration):
            return
        crossed = np.nonzero(dist_u >= cfg.track_length)[0]
        if crossed.size:
            finished, at = True, (int(crossed[0]) + 1) / CONTROL_HZ
        else:
            finished, at = finished_at_end, episode_time          # 거리 기록의 반올림 때문에 판정이 어긋난 드문 경우에는 판이 끝난 시각을 쓴다
        try:
            rec = _records.make(cfg.weather, self.env.seed, finished, min(at, cfg.duration), final_distance, generation, time.time())
            if self.store.update_record(model_id, rec):
                improved[model_id] = rec
        except (StoreError, OSError, TypeError, ValueError):
            pass

    # ---------- 훈련 보기 ----------

    def show(self, every=1, launch=True):
        """훈련 중인 판을 별도 창(경기 화면)으로 본다. 학습은 화면을 기다리지 않는다: 판이 끝날 때마다 그 판의 리플레이를 폴더에 내놓고,
        창은 가장 최근 판을 처음부터 재생한다(재생 중에 끝난 판은 건너뛴다). 보지 않는 판은 자세를 모으지도 않아서 느려지지 않는다.

        every: 몇 판마다 보여 줄지 (1 이면 모든 판). launch=False 면 창을 띄우지 않고 폴더에만 내놓는다(다른 창에서 볼 때, 시험).
        내놓는 폴더를 돌려준다. 끝나면 `close()`(또는 with 문)로 창을 닫고 폴더를 지운다.
        """
        if self._feed is not None:
            raise RuntimeError("이미 훈련 보기를 켰다")
        if isinstance(every, bool) or not isinstance(every, int) or every < 1:
            raise ValueError("every 는 1 이상의 정수여야 한다")
        from client.viewer.livefeed import LiveFeed
        self._feed, self._show_every = LiveFeed(), every
        self._started = 0                                       # 켠 뒤의 첫 판부터 센다
        if launch:
            root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            # 런처가 클라이언트를 실행하는 것과 같은 플래그 (설치 폴더에 __pycache__ 를 만들지 않고 환경변수에 기대지 않는다)
            self._viewer = subprocess.Popen([sys.executable, "-E", "-s", "-B", "-m", "client.viewer", "--live", self._feed.folder], cwd=root,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))     # 윈도우에서 빈 명령 창이 생기지 않게
        return self._feed.folder

    @property
    def viewer_running(self):
        return self._viewer is not None and self._viewer.poll() is None

    def wait_viewer(self):
        """훈련 보기 창을 사용자가 닫을 때까지 기다린다 (학습이 끝난 뒤에도 마지막 판을 보고 싶을 때)."""
        if self._viewer is not None:
            self._viewer.wait()

    def close(self):
        """훈련 보기 창을 닫고 내놓던 폴더를 지운다. 켜지 않았으면 아무 일도 없다."""
        if self._viewer is not None and self._viewer.poll() is None:
            self._viewer.terminate()
            try:
                self._viewer.wait(10)
            except subprocess.TimeoutExpired:
                self._viewer.kill()
        self._viewer = None
        if self._feed is not None:
            self._feed.cleanup()
        self._feed, self._capture, self._frames = None, False, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _publish_live(self, info, generations):
        """방금 끝난 판을 훈련 보기 폴더에 내놓는다. 결과 정보는 경기(sim.race.RaceResult.to_dict())와 같은 모양이라 뷰어가 그대로 읽는다."""
        from sim import bots as bots_mod
        from sim.replay import Replay
        replay = Replay.from_poses(np.stack(self._frames), hz=CONTROL_HZ // 2).to_bytes()
        cfg = self.env.config
        names = [m.name for m in self.models] + [bots_mod.get(b).name for b in self.options.bots]
        bot_ids = [""] * self.units + list(self.options.bots)
        mine = info["distance"] if self.units > 1 else [info["distance"]]
        finished_mine = info["finished"] if self.units > 1 else [info["finished"]]
        distance = [float(d) for d in mine] + [float(d) for d in info.get("rivals", [])]
        finished = [bool(f) for f in finished_mine] + [float(d) >= cfg.track_length for d in info.get("rivals", [])]
        units = [{"lane": i, "name": names[i], "user": "", "slot": 0, "bot_id": bot_ids[i], "distance": distance[i], "finished": finished[i],
                  "finish_time": float(info["time"]) if finished[i] else -1.0, "dq": "", "dq_message": "", "dq_time": -1.0, "violations": 0,
                  "max_fuel": 0} for i in range(len(names))]
        ranking = sorted(range(len(units)), key=lambda i: (not units[i]["finished"], units[i]["finish_time"] if units[i]["finished"] else 0.0,
                                                           -units[i]["distance"], i))
        meta = {"seed": self.env.seed, "config": dataclasses.asdict(cfg), "units": units, "ranking": ranking, "options": self.options.to_dict(),
                "replay_bytes": len(replay)}
        label = f"{', '.join(m for m in names[:self.units])}  ·  세대 {', '.join(str(g) for g in generations.values())}  ·  {self.completed}번째 판"
        self._feed.publish(replay, meta, label)

    # ---------- 저장된 번들로 한 판 ----------

    def play(self, seed=None):
        """모델들의 **저장된 번들**이 직접 유닛을 조종해 한 판을 끝까지 달린다 (학습 프로그램 없이). 마지막 `info`를 돌려준다.

        번들의 정책은 경기와 같은 샌드박스에서 같은 한도로 실행된다. 이 판도 한 판이라서 세대가 오르고 훈련 데이터가 저장된다.
        정책이 오류를 내면(연산량 초과 등) 그 모델은 그 시점부터 토크 0 으로 서 있고, `info["policy_errors"]`에 {모델 번호: 오류 코드}가 남는다.
        번들이 없거나 이 게임의 모델이 아니면 StoreError.
        """
        if seed is None:
            seed = int(np.random.SeedSequence().entropy % (2 ** 31))
        policies = []
        for i, model_id in enumerate(self.model_ids):
            blob = self.store.bundle(model_id)                      # 없으면 StoreError("no_bundle")
            try:
                manifest = _bundle.read_bundle(blob).manifest
                if manifest["interface"] != INTERFACE_VERSION or manifest["obs_dim"] != OBS_DIM or manifest["act_dim"] != ACT_DIM:
                    raise StoreError("bad_interface", f"{model_id} 는 이 게임의 모델이 아니다 (interface {manifest['interface']}, "
                                                      f"관측 {manifest['obs_dim']}, 행동 {manifest['act_dim']})")
                # 정책의 난수 시드는 판의 시드로 정한다. 봇의 시드(시드*1000+1...)와 겹치지 않게 500 을 더한다
                policies.append(_runner.load(blob, seed=(seed * 1000 + 500 + i) & 0x7FFFFFFF))
            except (_bundle.BundleError, _runner.PolicyError) as e:
                raise StoreError(e.code, f"{model_id}: {e.message}") from None
        obs = self.reset(seed)
        errors = {}
        info = {}
        done = False
        while not done:
            current = np.asarray(obs, dtype=np.float32).reshape(self.units, OBS_DIM)
            actions = np.zeros((self.units, ACT_DIM), dtype=np.float64)
            for u, p in enumerate(policies):
                if self.model_ids[u] in errors:
                    continue
                try:
                    actions[u] = p.step(current[u])
                except _runner.PolicyError as e:
                    errors[self.model_ids[u]] = e.code
            obs, done, info = self.step(actions[0] if self.units == 1 else actions)
        return dict(info, policy_errors=errors)
