"""실제 경기 함수 sim.race.run_race 로 경기 1판의 시간과 리플레이 크기를 잰다 (서버 경기 워커가 하게 될 일 그대로).

    python tools/bench/sim_race_bench.py

유닛 10개, 30초, 25Hz 리플레이. 정책은 무작위 가중치의 MLP(관측 38 -> 은닉 -> 행동 10)라서 실제 모델의 움직임은 아니다.
무작위 모델은 대부분 쓰러지므로 리플레이가 실제보다 더 잘 압축될 수 있다. (실제 달리는 모델의 크기는 아직 모른다)
"""
import os
import sys
import time

import mujoco
import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sdk import bundle  # noqa: E402
from sim import ACT_DIM, OBS_DIM, race  # noqa: E402
from sim.arena import ArenaConfig  # noqa: E402

N_UNITS = 10


def random_bundle(seed, hidden):
    rng = np.random.default_rng(seed)
    dims = [OBS_DIM] + list(hidden) + [ACT_DIM]
    layers = [(rng.standard_normal((dims[k + 1], dims[k])) / np.sqrt(dims[k]), np.zeros(dims[k + 1]), "tanh")
              for k in range(len(dims) - 1)]
    return bundle.pack_mlp(layers, name=f"bench{seed}")


if __name__ == "__main__":
    from importlib.metadata import version
    print("mujoco", mujoco.__version__, "| wasmtime", version("wasmtime"))
    cfg = ArenaConfig(duration=30.0)
    for hidden in ((64,), (256, 256)):
        bundles = [random_bundle(s, hidden) for s in range(N_UNITS)]
        t0 = time.perf_counter()
        res = race.run_race(bundles, seed=1, config=cfg)
        dt = time.perf_counter() - t0
        fuel = max(u.max_fuel for u in res.units)
        dq = [u.dq for u in res.units if u.dq]
        print(f"MLP {OBS_DIM}->{'->'.join(map(str, hidden))}->{ACT_DIM}: 경기 1판 {dt:.2f}초 (실시간의 {res.time_used / dt:.1f}배)"
              f" | 스텝당 최대 연산량 {fuel:,} | 실격 {len(dq)} | 리플레이 {len(res.replay):,}바이트")
