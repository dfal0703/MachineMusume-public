"""실제 경로로 경기 1판의 시간을 잰다: MLP -> 모델 번들(sdk) -> 샌드박스 러너 -> MuJoCo 경기 (유닛 10개, 30초, 50Hz).

    python tools/bench/core_race_bench.py

wasm_race_bench.py 는 손으로 쓴 WAT 정책이었고, 이 스크립트는 플랫폼의 신경망 코어(sdk/core.wasm)와 sdk.runner 를 그대로 쓴다.
서버 경기 워커가 하게 될 일과 같다. (정책은 무작위 가중치 MLP 라서 실제 모델의 움직임은 아니다)
"""
import os
import sys
import time

import mujoco
import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import mujoco_bench as bench  # noqa: E402  (같은 폴더)
from sdk import bundle, runner  # noqa: E402

N_UNITS = 10
RACE_SECONDS = 30.0
CONTROL_HZ = 50
SUBSTEPS = round(1 / CONTROL_HZ / bench.TIMESTEP)
OBS_DIM, ACT_DIM = 29, 8


def random_bundle(seed, hidden):
    rng = np.random.default_rng(seed)
    dims = [OBS_DIM] + list(hidden) + [ACT_DIM]
    layers = [(rng.standard_normal((dims[k + 1], dims[k])) / np.sqrt(dims[k]), rng.standard_normal(dims[k + 1]) * 0.1, "tanh")
              for k in range(len(dims) - 1)]
    return bundle.pack_mlp(layers, name=f"bench{seed}")


def race(hidden):
    runners = [runner.load(random_bundle(s, hidden), seed=s) for s in range(N_UNITS)]
    m = mujoco.MjModel.from_xml_string(bench.build_xml(N_UNITS))
    d = mujoco.MjData(m)
    nq_u, nv_u = 15, 14
    steps = int(RACE_SECONDS * CONTROL_HZ)
    t_pol = t_phys = 0.0
    max_fuel = 0
    t_all = time.perf_counter()
    for _ in range(steps):
        t = time.perf_counter()
        for i, r in enumerate(runners):
            q = d.qpos[i * nq_u:(i + 1) * nq_u]
            v = d.qvel[i * nv_u:(i + 1) * nv_u]
            d.ctrl[i * ACT_DIM:(i + 1) * ACT_DIM] = r.step(np.concatenate([q[:7], v[:6], q[7:], v[6:]]))
            max_fuel = max(max_fuel, r.last_fuel)
        t_pol += time.perf_counter() - t
        t = time.perf_counter()
        for _ in range(SUBSTEPS):
            mujoco.mj_step(m, d)
        t_phys += time.perf_counter() - t
    total = time.perf_counter() - t_all
    viol = sum(r.violations for r in runners)
    return total, t_pol, t_phys, max_fuel, viol, bool(np.isfinite(d.qpos).all())


if __name__ == "__main__":
    from importlib.metadata import version
    print("mujoco", mujoco.__version__, "| wasmtime", version("wasmtime"))
    for hidden in ((64,), (256, 256)):
        total, t_pol, t_phys, max_fuel, viol, ok = race(hidden)
        print(f"MLP {OBS_DIM}->{'->'.join(map(str, hidden))}->{ACT_DIM}: 경기 1판 {total:.2f}초 (실시간의 {RACE_SECONDS / total:.1f}배)"
              f" | 정책 {t_pol:.2f}초, 물리 {t_phys:.2f}초 | 스텝당 최대 연산량 {max_fuel:,} | NaN 위반 {viol} | 값 정상={ok}")
