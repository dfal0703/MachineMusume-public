"""MuJoCo 를 화면 없이 돌려 속도를 잰다 (유닛 1개와 10개, 매 스텝 무작위 관절 명령, 파이썬 단일 스레드).

    python tools/bench/mujoco_bench.py

설치: tools/bench/README.md. 이 PC(Ryzen 7 5800H, Windows)의 결과는 그 문서에 있다.
"""
import time

import mujoco
import numpy as np

TIMESTEP = 0.005


def unit_xml(i, y):
    """머리, 몸통, 팔 2, 다리 2 (관절은 어깨/팔꿈치/고관절/무릎). 이름은 접두사 u{i}_ 로 구분."""
    p = f"u{i}_"

    def limb(name, side, top_z, upper, lower, j1_range, j2_range, mass1, mass2):
        s = 0.1 * side
        return f"""
      <body name="{p}{name}_up" pos="0 {s} {top_z}">
        <joint name="{p}{name}_j1" type="hinge" axis="0 1 0" range="{j1_range}"/>
        <geom type="capsule" fromto="0 0 0 0 0 -{upper}" size="0.045" mass="{mass1}"/>
        <body name="{p}{name}_lo" pos="0 0 -{upper}">
          <joint name="{p}{name}_j2" type="hinge" axis="0 1 0" range="{j2_range}"/>
          <geom type="capsule" fromto="0 0 0 0 0 -{lower}" size="0.04" mass="{mass2}"/>
        </body>
      </body>"""

    return f"""
    <body name="{p}torso" pos="0 {y} 1.1">
      <freejoint name="{p}root"/>
      <geom type="capsule" fromto="0 0 -0.2 0 0 0.2" size="0.12" mass="10"/>
      <geom name="{p}head" type="sphere" pos="0 0 0.36" size="0.1" mass="3"/>
      {limb("legl", 1, -0.2, 0.4, 0.4, "-90 90", "0 120", 3, 2)}
      {limb("legr", -1, -0.2, 0.4, 0.4, "-90 90", "0 120", 3, 2)}
      {limb("arml", 1, 0.15, 0.3, 0.3, "-150 150", "0 140", 1.5, 1)}
      {limb("armr", -1, 0.15, 0.3, 0.3, "-150 150", "0 140", 1.5, 1)}
    </body>"""


def build_xml(n_units, lane=1.5):
    bodies = "".join(unit_xml(i, (i - (n_units - 1) / 2) * lane) for i in range(n_units))
    motors = "".join(
        f'<motor name="u{i}_{n}_{k}" joint="u{i}_{n}_{k}" gear="60" ctrlrange="-1 1"/>'
        for i in range(n_units) for n in ("legl", "legr", "arml", "armr") for k in ("j1", "j2")
    )
    return f"""
<mujoco model="race">
  <option timestep="{TIMESTEP}"/>
  <worldbody>
    <geom name="floor" type="plane" size="200 40 0.1"/>
    {bodies}
  </worldbody>
  <actuator>{motors}</actuator>
</mujoco>"""


def bench(n_units, steps):
    m = mujoco.MjModel.from_xml_string(build_xml(n_units))
    d = mujoco.MjData(m)
    rng = np.random.default_rng(0)
    t0 = time.perf_counter()
    for _ in range(steps):
        d.ctrl[:] = rng.uniform(-1, 1, m.nu)   # 모델이 하는 일을 흉내: 관절에만 명령
        mujoco.mj_step(m, d)
    dt = time.perf_counter() - t0
    sim_seconds = steps * TIMESTEP
    return m, d, steps / dt, sim_seconds / dt


if __name__ == "__main__":
    print("mujoco", mujoco.__version__)
    for n in (1, 10):
        m, d, sps, rt = bench(n, 20000)
        print(f"유닛 {n:>2}개: 관절 {m.njnt - n}개(+루트 {n}), 액추에이터 {m.nu}개 | {sps:,.0f} 스텝/초 = 실시간의 {rt:,.0f}배 (파이썬 루프, 단일 스레드)")
        h = d.xpos[mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "u0_torso")]
        print(f"           몸통 위치(무작위 입력 후): x={h[0]:.2f} y={h[1]:.2f} z={h[2]:.2f}  /  NaN 없음={bool(np.isfinite(d.qpos).all())}")
