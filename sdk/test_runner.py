"""sdk/runner.py 단위 테스트: 샌드박스가 약속한 것을 직접 짠 WAT 모듈로 확인한다. 실행: python3 -m unittest discover -s sdk"""
import os
import sys
import time
import unittest

import numpy as np
from wasmtime import wat2wasm

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sdk import bundle, runner  # noqa: E402

OBS_PTR, ACT_PTR = 1024, 2048

DEFAULTS = {
    "abi_version": '(func (export "abi_version") (result i32) (i32.const 1))',
    "obs_dim": '(func (export "obs_dim") (result i32) (i32.const 4))',
    "act_dim": '(func (export "act_dim") (result i32) (i32.const 2))',
    "obs_ptr": f'(func (export "obs_ptr") (result i32) (i32.const {OBS_PTR}))',
    "act_ptr": f'(func (export "act_ptr") (result i32) (i32.const {ACT_PTR}))',
    "init": '(func (export "init") (param i32) (result i32) (i32.const 0))',
    "step": '(func (export "step"))',
}


def wat(overrides=None, drop=(), memory='(memory (export "memory") 2)', imports="", extra=""):
    parts = dict(DEFAULTS)
    parts.update(overrides or {})
    for name in drop:
        parts.pop(name)
    return f'(module {imports} {memory} {" ".join(parts.values())} {extra})'


def make(wat_text, data=b"", obs_dim=4, act_dim=2):
    manifest = {"kind": "wasm", "abi": 1, "interface": 1, "name": "t", "obs_dim": obs_dim, "act_dim": act_dim}
    return bundle.write_bundle(manifest, wat2wasm(wat_text), data)


def store_act(a0, a1):
    return {"step": f'(func (export "step") (f32.store (i32.const {ACT_PTR}) (f32.const {a0})) '
                    f'(f32.store (i32.const {ACT_PTR + 4}) (f32.const {a1})))'}


class WorkingModuleTests(unittest.TestCase):
    def test_관측이_들어가고_행동이_나온다(self):
        # act[0] = obs[0] * 2, act[1] = obs[3]
        step = (f'(func (export "step") '
                f'(f32.store (i32.const {ACT_PTR}) (f32.mul (f32.load (i32.const {OBS_PTR})) (f32.const 2))) '
                f'(f32.store (i32.const {ACT_PTR + 4}) (f32.load (i32.const {OBS_PTR + 12}))))')
        r = runner.load(make(wat({"step": step})))
        np.testing.assert_array_equal(r.step([0.25, 0, 0, -0.5]), np.array([0.5, -0.5], dtype=np.float32))
        np.testing.assert_array_equal(r.step([-0.125, 0, 0, 0.75]), np.array([-0.25, 0.75], dtype=np.float32))
        self.assertGreater(r.last_fuel, 0)

    def test_init에_시드가_전달된다(self):
        init = '(func (export "init") (param i32) (result i32) (i32.store (i32.const 4096) (local.get 0)) (i32.const 0))'
        step = (f'(func (export "step") (f32.store (i32.const {ACT_PTR}) '
                f'(f32.div (f32.convert_i32_s (i32.load (i32.const 4096))) (f32.const 100))))')
        r = runner.load(make(wat({"init": init, "step": step})), seed=50)
        self.assertAlmostEqual(float(r.step([0, 0, 0, 0])[0]), 0.5, places=6)

    def test_init이_없어도_된다(self):
        r = runner.load(make(wat(drop=("init",))))
        self.assertEqual(r.step([0, 0, 0, 0]).shape, (2,))

    def test_관측_모양이_틀리면_ValueError(self):
        r = runner.load(make(wat()))
        with self.assertRaises(ValueError):
            r.step([1, 2, 3])

    def test_인스턴스는_경기_동안_상태를_가진다(self):
        # 호출할 때마다 act[0] 에 0.1 씩 더한다
        step = (f'(func (export "step") (f32.store (i32.const {ACT_PTR}) '
                f'(f32.add (f32.load (i32.const {ACT_PTR})) (f32.const 0.1))))')
        r = runner.load(make(wat({"step": step})))
        vals = [float(r.step([0, 0, 0, 0])[0]) for _ in range(3)]
        np.testing.assert_allclose(vals, [0.1, 0.2, 0.3], atol=1e-6)


class ActionSanitizeTests(unittest.TestCase):
    def test_NaN은_0이_되고_위반으로_센다(self):
        step = (f'(func (export "step") (f32.store (i32.const {ACT_PTR}) (f32.div (f32.const 0) (f32.const 0))) '
                f'(f32.store (i32.const {ACT_PTR + 4}) (f32.const 0.5)))')
        r = runner.load(make(wat({"step": step})))
        np.testing.assert_array_equal(r.step([0, 0, 0, 0]), np.array([0.0, 0.5], dtype=np.float32))
        self.assertEqual(r.violations, 1)
        r.step([0, 0, 0, 0])
        self.assertEqual(r.violations, 2)

    def test_무한대는_0이_된다(self):
        step = (f'(func (export "step") (f32.store (i32.const {ACT_PTR}) (f32.div (f32.const 1) (f32.const 0))) '
                f'(f32.store (i32.const {ACT_PTR + 4}) (f32.div (f32.const -1) (f32.const 0))))')
        r = runner.load(make(wat({"step": step})))
        np.testing.assert_array_equal(r.step([0, 0, 0, 0]), np.zeros(2, dtype=np.float32))
        self.assertEqual(r.violations, 1)

    def test_범위를_넘으면_자른다(self):
        r = runner.load(make(wat(store_act(5.0, -7.5))))
        np.testing.assert_array_equal(r.step([0, 0, 0, 0]), np.array([1.0, -1.0], dtype=np.float32))
        self.assertEqual(r.violations, 0)  # 범위 초과는 위반이 아니라 그냥 자른다


class SandboxTests(unittest.TestCase):
    def assertCode(self, code, fn, *args, **kw):
        with self.assertRaises(runner.PolicyError) as cm:
            fn(*args, **kw)
        self.assertEqual(cm.exception.code, code, cm.exception.message)

    def test_가져오기를_요구하면_실행하지_않는다(self):
        for imports in ('(import "env" "log" (func (param i32)))',
                        '(import "wasi_snapshot_preview1" "fd_write" (func (param i32 i32 i32 i32) (result i32)))'):
            with self.subTest(imports=imports):
                self.assertCode("imports_not_allowed", runner.load, make(wat(imports=imports)))

    def test_무한_루프는_연산량_한도로_끊긴다(self):
        step = '(func (export "step") (loop $l (br $l)))'
        r = runner.load(make(wat({"step": step})))
        t0 = time.perf_counter()
        self.assertCode("out_of_fuel", r.step, [0, 0, 0, 0])
        self.assertLess(time.perf_counter() - t0, 2.0)

    def test_연산량_한도는_스텝마다_새로_채워진다(self):
        # 한 스텝이 한도의 절반쯤 쓰는 모듈: 여러 번 호출해도 끊기면 안 된다
        step = ('(func (export "step") (local $i i32) (block $d (loop $l '
                '(br_if $d (i32.ge_u (local.get $i) (i32.const 200000))) '
                '(local.set $i (i32.add (local.get $i) (i32.const 1))) (br $l))))')
        r = runner.load(make(wat({"step": step})), limits=runner.Limits(step_fuel=5_000_000))
        for _ in range(5):
            r.step([0, 0, 0, 0])
            self.assertLess(r.last_fuel, 5_000_000)

    def test_연산량_한도를_낮추면_같은_모듈이_끊긴다(self):
        step = ('(func (export "step") (local $i i32) (block $d (loop $l '
                '(br_if $d (i32.ge_u (local.get $i) (i32.const 200000))) '
                '(local.set $i (i32.add (local.get $i) (i32.const 1))) (br $l))))')
        r = runner.load(make(wat({"step": step})), limits=runner.Limits(step_fuel=10_000))
        self.assertCode("out_of_fuel", r.step, [0, 0, 0, 0])

    def test_시작_함수의_무한_루프도_끊긴다(self):
        extra = '(func $boot (loop $l (br $l))) (start $boot)'
        t0 = time.perf_counter()
        self.assertCode("out_of_fuel", runner.load, make(wat(extra=extra)), limits=runner.Limits(init_fuel=1_000_000))
        self.assertLess(time.perf_counter() - t0, 2.0)

    def test_init의_무한_루프도_끊긴다(self):
        init = '(func (export "init") (param i32) (result i32) (loop $l (br $l)) (i32.const 0))'
        self.assertCode("out_of_fuel", runner.load, make(wat({"init": init})), limits=runner.Limits(init_fuel=1_000_000))

    def test_메모리가_한도보다_크게_선언되면_거부(self):
        # 2000쪽 = 약 125 MiB > 64 MiB
        with self.assertRaises(runner.PolicyError):
            runner.load(make(wat(memory='(memory (export "memory") 2000)')))

    def test_메모리_증가는_한도에서_거부된다(self):
        init = ('(func (export "init") (param i32) (result i32) '
                '(if (result i32) (i32.eq (memory.grow (i32.const 2000)) (i32.const -1)) '
                '(then (i32.const 0)) (else (i32.const 99))))')
        runner.load(make(wat({"init": init})))  # 증가가 거부되면 0, 허용되면 99 를 돌려줘서 init_failed

    def test_한도_안의_메모리_증가는_허용된다(self):
        init = ('(func (export "init") (param i32) (result i32) '
                '(if (result i32) (i32.eq (memory.grow (i32.const 10)) (i32.const -1)) '
                '(then (i32.const 99)) (else (i32.const 0))))')
        runner.load(make(wat({"init": init})))

    def test_스레드_기능을_쓰는_모듈은_거부(self):
        self.assertCode("bad_wasm", runner.load, make(wat(memory='(memory (export "memory") 1 1 shared)')))

    def test_relaxed_simd를_쓰는_모듈은_거부(self):
        extra = '(func (result v128) (i32x4.relaxed_trunc_f32x4_s (v128.const f32x4 1 2 3 4)))'
        self.assertCode("bad_wasm", runner.load, make(wat(extra=extra)))

    def test_일반_simd는_허용된다(self):
        # 위 시험의 대조군: 같은 모양에서 relaxed 가 아닌 SIMD 연산은 통과해야 한다.
        # (그래야 위 거부가 문법 오류가 아니라 relaxed-SIMD 를 꺼 둔 때문이라고 말할 수 있다)
        extra = '(func (result v128) (i32x4.trunc_sat_f32x4_s (v128.const f32x4 1 2 3 4)))'
        runner.load(make(wat(extra=extra)))

    def test_WASM이_아닌_바이트는_거부(self):
        manifest = {"kind": "wasm", "abi": 1, "interface": 1, "name": "t", "obs_dim": 4, "act_dim": 2}
        blob = bundle.write_bundle(manifest, b"\x00asm\x01\x00\x00\x00garbage")
        self.assertCode("bad_wasm", runner.load, blob)


class AbiCheckTests(unittest.TestCase):
    def assertCode(self, code, blob, **kw):
        with self.assertRaises(runner.PolicyError) as cm:
            runner.load(blob, **kw)
        self.assertEqual(cm.exception.code, code, cm.exception.message)

    def test_필수_내보내기가_없으면_거부(self):
        for name in ("abi_version", "obs_dim", "act_dim", "obs_ptr", "act_ptr", "step"):
            with self.subTest(name=name):
                self.assertCode("missing_export", make(wat(drop=(name,))))
        self.assertCode("missing_export", make(wat(memory="")))

    def test_시그니처가_다르면_거부(self):
        self.assertCode("bad_signature", make(wat({"obs_dim": '(func (export "obs_dim") (result i64) (i64.const 4))'})))
        self.assertCode("bad_signature", make(wat({"step": '(func (export "step") (param i32))'})))
        self.assertCode("bad_signature", make(wat({"init": '(func (export "init") (result i32) (i32.const 0))'})))

    def test_abi_버전이_다르면_거부(self):
        self.assertCode("abi_mismatch", make(wat({"abi_version": '(func (export "abi_version") (result i32) (i32.const 2))'})))

    def test_차원이_manifest와_다르면_거부(self):
        self.assertCode("dim_mismatch", make(wat({"obs_dim": '(func (export "obs_dim") (result i32) (i32.const 5))'})))
        self.assertCode("dim_mismatch", make(wat(), act_dim=3))

    def test_포인터가_메모리_밖이거나_정렬이_아니면_거부(self):
        for ptr in (10_000_000, -4, 1026):
            with self.subTest(ptr=ptr):
                self.assertCode("bad_pointer", make(wat({"obs_ptr": f'(func (export "obs_ptr") (result i32) (i32.const {ptr}))'})))
        # 128 KiB 메모리의 끝에 걸치는 경우
        self.assertCode("bad_pointer", make(wat({"act_ptr": '(func (export "act_ptr") (result i32) (i32.const 131068))'})))

    def test_init_오류_코드(self):
        self.assertCode("init_failed", make(wat({"init": '(func (export "init") (param i32) (result i32) (i32.const 7))'})))

    def test_init의_트랩은_PolicyError(self):
        self.assertCode("unreachable", make(wat({"init": '(func (export "init") (param i32) (result i32) (unreachable))'})))

    def test_step의_트랩도_PolicyError(self):
        r = runner.load(make(wat({"step": '(func (export "step") (unreachable))'})))
        with self.assertRaises(runner.PolicyError) as cm:
            r.step([0, 0, 0, 0])
        self.assertEqual(cm.exception.code, "unreachable")

    def test_범위를_벗어난_메모리_접근은_트랩(self):
        step = '(func (export "step") (i32.store (i32.const 100000000) (i32.const 1)))'
        r = runner.load(make(wat({"step": step})))
        with self.assertRaises(runner.PolicyError) as cm:
            r.step([0, 0, 0, 0])
        self.assertEqual(cm.exception.code, "memory_out_of_bounds")


class DataTests(unittest.TestCase):
    DATA_EXPORTS = {
        "data_ptr": '(func (export "data_ptr") (result i32) (i32.const 8192))',
        "data_len": '(func (export "data_len") (result i32) (i32.const 16))',
    }

    def test_data_bin이_모듈_메모리에_복사된다(self):
        step = f'(func (export "step") (f32.store (i32.const {ACT_PTR}) (f32.load (i32.const 8192))))'
        data = np.array([0.75, 0, 0, 0], dtype="<f4").tobytes()
        r = runner.load(make(wat({**self.DATA_EXPORTS, "step": step}), data=data))
        self.assertEqual(float(r.step([0, 0, 0, 0])[0]), 0.75)

    def test_모듈이_받을_수_있는_크기를_넘으면_거부(self):
        with self.assertRaises(runner.PolicyError) as cm:
            runner.load(make(wat(self.DATA_EXPORTS), data=b"x" * 17))
        self.assertEqual(cm.exception.code, "data_too_large")

    def test_data가_있는데_data_ptr이_없으면_거부(self):
        with self.assertRaises(runner.PolicyError) as cm:
            runner.load(make(wat(), data=b"x"))
        self.assertEqual(cm.exception.code, "no_data_support")


class LimitsTests(unittest.TestCase):
    def test_한도_기본값은_문서와_같다(self):
        lim = runner.Limits()
        self.assertEqual((lim.step_fuel, lim.init_fuel, lim.memory_bytes), (5_000_000, 100_000_000, 64 * 1024 * 1024))

    def test_잘못된_인자(self):
        with self.assertRaises(TypeError):
            runner.PolicyRunner(b"not a bundle")


class UploadLimitTests(unittest.TestCase):
    """업로드 시험의 등록 기준: 스텝당 연산량이 1,000,000 을 넘으면 대표 모델로 등록할 수 없다 (사용자 결정)."""

    def test_기준값은_문서와_같다(self):
        self.assertEqual(runner.UPLOAD_MAX_FUEL_PER_STEP, 1_000_000)
        self.assertLess(runner.UPLOAD_MAX_FUEL_PER_STEP, runner.Limits().step_fuel)   # 경기 중 한도보다 엄격하다

    def test_기준과_같으면_통과하고_넘으면_거부(self):
        for ok in (0, 1, 999_999, 1_000_000):
            with self.subTest(fuel=ok):
                runner.check_upload(runner.TrialReport(steps=10, max_fuel_per_step=ok, violations=0))
        for bad in (1_000_001, 5_000_000):
            with self.subTest(fuel=bad), self.assertRaises(runner.PolicyError) as cm:
                runner.check_upload(runner.TrialReport(steps=10, max_fuel_per_step=bad, violations=0))
            self.assertEqual(cm.exception.code, "too_heavy")
            self.assertIn(f"{bad:,}", cm.exception.message)
            self.assertIn("1,000,000", cm.exception.message)

    @staticmethod
    def mlp_report(hidden):
        rng = np.random.default_rng(0)
        layers = [(rng.standard_normal((hidden, 38)) * 0.1, np.zeros(hidden), "tanh"),
                  (rng.standard_normal((hidden, hidden)) * 0.1, np.zeros(hidden), "tanh"),
                  (rng.standard_normal((10, hidden)) * 0.1, np.zeros(10), "tanh")]
        return runner.trial_run(runner.load(bundle.pack_mlp(layers)), steps=20)

    def test_실제_MLP로_확인한다(self):
        """측정값(이 PC, wasmtime 50.0.1): 64×64 약 9만, 256×256 약 86만(통과), 280×280 약 101만, 300×300 약 115만(거부)."""
        small, mid, big = self.mlp_report(64), self.mlp_report(256), self.mlp_report(300)
        runner.check_upload(small)
        runner.check_upload(mid)                                        # 256×256 은 통과해야 한다 (서버 PC 제안의 근거)
        with self.assertRaises(runner.PolicyError) as cm:
            runner.check_upload(big)
        self.assertEqual(cm.exception.code, "too_heavy")
        self.assertLess(mid.max_fuel_per_step, runner.UPLOAD_MAX_FUEL_PER_STEP)
        self.assertGreater(big.max_fuel_per_step, runner.UPLOAD_MAX_FUEL_PER_STEP)
        self.assertLess(big.max_fuel_per_step, runner.Limits().step_fuel)   # 거부돼도 경기 한도 안이다: 등록 기준이 따로 막는 것


class TrialRunTests(unittest.TestCase):
    def test_보고서(self):
        r = runner.load(make(wat(store_act(0.5, 5.0))))
        rep = runner.trial_run(r, steps=50)
        self.assertEqual(rep.steps, 50)
        self.assertEqual(rep.violations, 0)
        self.assertGreater(rep.max_fuel_per_step, 0)

    def test_NaN을_내는_모델은_위반으로_보고된다(self):
        step = f'(func (export "step") (f32.store (i32.const {ACT_PTR}) (f32.div (f32.const 0) (f32.const 0))))'
        rep = runner.trial_run(runner.load(make(wat({"step": step}))), steps=10)
        self.assertEqual(rep.violations, 10)


if __name__ == "__main__":
    unittest.main()
