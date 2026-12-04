"""WASM(wasmtime) 샌드박스에서 정책 10개로 30초 경기를 돌려 시간을 재고, 샌드박스 성질을 확인한다.

    python tools/bench/wasm_race_bench.py

확인하는 것: 정책 호출 속도, 경기 1판 시간, 재현성, 무한 루프 차단(연산량 한도), 메모리 폭탄 차단,
시스템 호출(WASI 가져오기) 거부. 설계는 docs/MODEL_INTERFACE.md.
정책은 손으로 쓴 WAT(약 2,400번 곱셈-덧셈의 2층 선형망)이라 실제 사용자 모델이 아니다.
"""
import time

import mujoco
import numpy as np
import wasmtime
from wasmtime import Config, Engine, Instance, Module, Store, wat2wasm

import mujoco_bench as bench  # 같은 폴더의 mujoco_bench.py (스크립트 폴더가 import 경로에 들어간다)

N_UNITS = 10
RACE_SECONDS = 30.0
CONTROL_HZ = 50
SUBSTEPS = round(1 / CONTROL_HZ / bench.TIMESTEP)
OBS_DIM, ACT_DIM, HIDDEN = 29, 8, 64
FUEL_PER_STEP = 5_000_000   # 정책 한 번 호출이 쓸 수 있는 연산량 상한

POLICY_WAT = """
(module
  (memory (export "memory") 2)
  (func (export "step") (param $obs i32) (param $act i32)
    (local $j i32) (local $i i32) (local $acc f32)
    (local.set $j (i32.const 0))
    (block $done1 (loop $l1
      (br_if $done1 (i32.ge_u (local.get $j) (i32.const 64)))
      (local.set $acc (f32.const 0))
      (local.set $i (i32.const 0))
      (block $done2 (loop $l2
        (br_if $done2 (i32.ge_u (local.get $i) (i32.const 29)))
        (local.set $acc (f32.add (local.get $acc) (f32.mul
          (f32.load (i32.add (local.get $obs) (i32.shl (local.get $i) (i32.const 2))))
          (f32.load (i32.add (i32.const 1024) (i32.shl (i32.add (i32.mul (local.get $j) (i32.const 29)) (local.get $i)) (i32.const 2)))))))
        (local.set $i (i32.add (local.get $i) (i32.const 1)))
        (br $l2)))
      (f32.store (i32.add (i32.const 12000) (i32.shl (local.get $j) (i32.const 2))) (local.get $acc))
      (local.set $j (i32.add (local.get $j) (i32.const 1)))
      (br $l1)))
    (local.set $j (i32.const 0))
    (block $done3 (loop $l3
      (br_if $done3 (i32.ge_u (local.get $j) (i32.const 8)))
      (local.set $acc (f32.const 0))
      (local.set $i (i32.const 0))
      (block $done4 (loop $l4
        (br_if $done4 (i32.ge_u (local.get $i) (i32.const 64)))
        (local.set $acc (f32.add (local.get $acc) (f32.mul
          (f32.load (i32.add (i32.const 12000) (i32.shl (local.get $i) (i32.const 2))))
          (f32.load (i32.add (i32.const 20000) (i32.shl (i32.add (i32.mul (local.get $j) (i32.const 64)) (local.get $i)) (i32.const 2)))))))
        (local.set $i (i32.add (local.get $i) (i32.const 1)))
        (br $l4)))
      (f32.store (i32.add (local.get $act) (i32.shl (local.get $j) (i32.const 2)))
        (f32.max (f32.const -1) (f32.min (f32.const 1) (local.get $acc))))
      (local.set $j (i32.add (local.get $j) (i32.const 1)))
      (br $l3))))
  (func (export "spin") (loop $l (br $l)))
  (func (export "grow") (param i32) (result i32) (memory.grow (local.get 0)))
)
"""

WASI_WAT = '(module (import "wasi_snapshot_preview1" "fd_write" (func (param i32 i32 i32 i32) (result i32))) (func (export "f")))'


def make_engine():
    cfg = Config()
    cfg.consume_fuel = True
    return Engine(cfg)


def short(e, n=110):
    s = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
    return s[:n]


def new_policy(engine, module, seed, mem_limit=8 * 1024 * 1024):
    store = Store(engine)
    store.set_limits(memory_size=mem_limit)
    store.set_fuel(FUEL_PER_STEP)
    inst = Instance(store, module, [])   # 가져오기(import)를 하나도 주지 않는다
    ex = inst.exports(store)
    mem = ex["memory"]
    rng = np.random.default_rng(seed)
    mem.write(store, (rng.standard_normal(HIDDEN * OBS_DIM) * 0.3).astype(np.float32).tobytes(), 1024)
    mem.write(store, (rng.standard_normal(ACT_DIM * HIDDEN) * 0.3).astype(np.float32).tobytes(), 20000)
    return store, mem, ex["step"], ex


def main():
    from importlib.metadata import version
    print("mujoco", mujoco.__version__, "| wasmtime", version("wasmtime"))
    engine = make_engine()
    module = Module(engine, wat2wasm(POLICY_WAT))

    # 1) 한 번 호출 지연 + 사용한 연산량
    store, mem, step, _ = new_policy(engine, module, 0)
    obs = np.zeros(OBS_DIM, np.float32)
    for _ in range(200):
        store.set_fuel(FUEL_PER_STEP)
        mem.write(store, obs.tobytes(), 0)
        step(store, 0, 256)
    n = 5000
    t0 = time.perf_counter()
    for _ in range(n):
        store.set_fuel(FUEL_PER_STEP)
        mem.write(store, obs.tobytes(), 0)
        step(store, 0, 256)
        np.frombuffer(mem.read(store, 256, 256 + 4 * ACT_DIM), dtype=np.float32)
    per = (time.perf_counter() - t0) / n
    store.set_fuel(FUEL_PER_STEP)
    step(store, 0, 256)
    used = FUEL_PER_STEP - store.get_fuel()
    print(f"WASM 정책 1회: {per * 1e6:.0f} us (쓰기+호출+읽기 포함), 연산량(fuel) {used:,}")

    # 2) 경기 전체
    m = mujoco.MjModel.from_xml_string(bench.build_xml(N_UNITS))
    d = mujoco.MjData(m)
    pols = [new_policy(engine, module, s) for s in range(N_UNITS)]
    nq_u, nv_u = 15, 14
    steps = int(RACE_SECONDS * CONTROL_HZ)
    t_inf = t_phys = 0.0
    o = np.zeros(OBS_DIM, np.float32)
    t_all = time.perf_counter()
    for _ in range(steps):
        t = time.perf_counter()
        for i, (st, me, fn, _) in enumerate(pols):
            q = d.qpos[i * nq_u:(i + 1) * nq_u]
            v = d.qvel[i * nv_u:(i + 1) * nv_u]
            o[:] = np.concatenate([q[:7], v[:6], q[7:], v[6:]])
            st.set_fuel(FUEL_PER_STEP)
            me.write(st, o.tobytes(), 0)
            fn(st, 0, 256)
            d.ctrl[i * ACT_DIM:(i + 1) * ACT_DIM] = np.frombuffer(me.read(st, 256, 256 + 4 * ACT_DIM), dtype=np.float32)
        t_inf += time.perf_counter() - t
        t = time.perf_counter()
        for _ in range(SUBSTEPS):
            mujoco.mj_step(m, d)
        t_phys += time.perf_counter() - t
    total = time.perf_counter() - t_all
    print(f"\n경기 1판 (유닛 {N_UNITS}, {RACE_SECONDS:.0f}초, {steps * N_UNITS:,}번 호출): 전체 {total:.2f}초 (실시간의 {RACE_SECONDS / total:.0f}배)"
          f" | 정책 {t_inf:.2f}초, 물리 {t_phys:.2f}초 | NaN 없음={bool(np.isfinite(d.qpos).all())}")

    # 3) 같은 입력 -> 같은 출력 (재현성)
    outs = []
    for _ in range(2):
        st, me, fn, _ = new_policy(engine, module, 123)
        o2 = np.linspace(-1, 1, OBS_DIM, dtype=np.float32)
        me.write(st, o2.tobytes(), 0)
        fn(st, 0, 256)
        outs.append(bytes(me.read(st, 256, 256 + 4 * ACT_DIM)))
    print(f"\n[재현성] 같은 모델·같은 입력 두 번 -> 출력 바이트 동일: {outs[0] == outs[1]}")

    # 4) 무한 루프: 연산량 제한이 끊는다
    st, me, fn, ex = new_policy(engine, module, 0)
    st.set_fuel(FUEL_PER_STEP)
    t0 = time.perf_counter()
    try:
        ex["spin"](st)
        print("[무한 루프] 끝나 버림 (잘못됨!)")
    except Exception as e:
        print(f"[무한 루프] {(time.perf_counter() - t0) * 1000:.1f} ms 만에 차단됨 -> {short(e)}")
    # 차단된 뒤에도 같은 인스턴스를 계속 쓸 수 있는가 (서버가 살아 있어야 한다)
    st.set_fuel(FUEL_PER_STEP)
    try:
        ex["step"](st, 0, 256)
        print("           차단 후 같은 인스턴스 재호출: 가능")
    except Exception as e:
        print(f"           차단 후 같은 인스턴스 재호출: 불가 -> {short(e)}")

    # 5) 메모리 폭탄: 한도(8MB, 이미 128KB 사용) 밖으로는 늘어나지 않는다
    st, me, fn, ex = new_policy(engine, module, 0, mem_limit=8 * 1024 * 1024)
    grow = ex["grow"]
    res = []
    for pages in (10, 100000, 200):   # 640KB(허용), 6.5GB(거부), 12.8MB(한도 초과 거부)
        try:
            res.append(f"{pages}쪽->{grow(st, pages)}")
        except Exception as e:
            res.append(f"{pages}쪽->예외({short(e, 50)})")
    print(f"[메모리 폭탄] memory.grow 결과 (이전 쪽수, 거부면 -1): {', '.join(res)}")

    # 6) 시스템 호출(파일/네트워크): 가져오기를 주지 않으면 만들어지지도 않는다
    try:
        Instance(Store(engine), Module(engine, wat2wasm(WASI_WAT)), [])
        print("[시스템 호출] WASI 가져오기를 요구하는 모듈이 실행됨 (잘못됨!)")
    except Exception as e:
        print(f"[시스템 호출] 파일/네트워크를 요구하는 모듈은 인스턴스화 거부 -> {short(e)}")


if __name__ == "__main__":
    main()
