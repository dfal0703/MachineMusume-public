"""sdk/core.wasm(신경망 코어) 단위 테스트: numpy 참조 구현과 대조한다. 실행: python3 -m unittest discover -s sdk"""
import os
import struct
import sys
import unittest

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sdk import bundle, runner  # noqa: E402

ACT = {
    "identity": lambda x: x,
    "tanh": np.tanh,
    "relu": lambda x: np.maximum(x, 0.0),
    "sigmoid": lambda x: 1.0 / (1.0 + np.exp(-x)),
}


def reference(layers, obs, mean=None, std=None):
    """float64 로 계산한 MLP. 러너와 같이 [-1, 1] 로 자른다."""
    x = np.asarray(obs, dtype=np.float64)
    if mean is not None:
        x = (x - mean) / std
    for w, b, act in layers:
        x = ACT[act](np.asarray(w) @ x + b)
    return np.clip(x, -1.0, 1.0)


def random_layers(rng, dims, acts):
    layers = []
    for k, act in enumerate(acts):
        w = rng.standard_normal((dims[k + 1], dims[k])) / np.sqrt(dims[k])
        b = rng.standard_normal(dims[k + 1]) * 0.1
        layers.append((w, b, act))
    return layers


class MlpMatchesNumpyTests(unittest.TestCase):
    def test_여러_구조와_활성화(self):
        rng = np.random.default_rng(0)
        cases = [
            ([29, 64, 8], ["tanh", "tanh"]),
            ([29, 64, 8], ["relu", "identity"]),
            ([29, 64, 8], ["tanh", "sigmoid"]),
            ([3, 1], ["tanh"]),
            ([10, 32, 32, 4], ["relu", "tanh", "tanh"]),
            ([6, 16, 16, 16, 2], ["sigmoid", "relu", "tanh", "identity"]),
            ([128, 256, 256, 8], ["tanh", "tanh", "tanh"]),
        ]
        for dims, acts in cases:
            layers = random_layers(rng, dims, acts)
            r = runner.load(bundle.pack_mlp(layers))
            for _ in range(20):
                obs = rng.standard_normal(dims[0]) * 2.0
                with self.subTest(dims=dims, acts=acts):
                    np.testing.assert_allclose(r.step(obs.astype(np.float32)), reference(layers, obs.astype(np.float32)),
                                               atol=2e-4, rtol=0)

    def test_관측_정규화(self):
        rng = np.random.default_rng(1)
        layers = random_layers(rng, [8, 16, 3], ["tanh", "tanh"])
        mean = rng.standard_normal(8) * 3
        std = rng.uniform(0.5, 4.0, 8)
        r = runner.load(bundle.pack_mlp(layers, obs_mean=mean, obs_std=std))
        for _ in range(20):
            obs = (rng.standard_normal(8) * std + mean).astype(np.float32)
            np.testing.assert_allclose(r.step(obs), reference(layers, obs, mean, std), atol=2e-4, rtol=0)

    def test_크기가_큰_네트워크(self):
        rng = np.random.default_rng(2)
        layers = random_layers(rng, [512, 512, 8], ["tanh", "identity"])
        r = runner.load(bundle.pack_mlp(layers))
        obs = rng.standard_normal(512).astype(np.float32)
        np.testing.assert_allclose(r.step(obs), reference(layers, obs), atol=5e-4, rtol=0)


class ActivationAccuracyTests(unittest.TestCase):
    """활성화 함수 하나만 있는 레이어(W = 단위행렬)로 코어의 exp/tanh 구현의 정확도를 본다."""

    def max_error(self, act, lo, hi, n=4000):
        dim = 100
        w = np.eye(dim)
        r = runner.load(bundle.pack_mlp([(w, np.zeros(dim), act)]))
        xs = np.linspace(lo, hi, n, dtype=np.float32)
        xs = xs[: (len(xs) // dim) * dim].reshape(-1, dim)
        worst = 0.0
        for row in xs:
            got = r.step(row).astype(np.float64)
            want = np.clip(ACT[act](row.astype(np.float64)), -1.0, 1.0)
            worst = max(worst, float(np.max(np.abs(got - want))))
        return worst

    def test_tanh_정확도(self):
        self.assertLess(self.max_error("tanh", -12, 12), 2e-6)

    def test_tanh_0_근처(self):
        self.assertLess(self.max_error("tanh", -0.4, 0.4), 2e-7)

    def test_sigmoid_정확도(self):
        self.assertLess(self.max_error("sigmoid", -20, 20), 2e-6)

    def test_relu와_identity는_정확하다(self):
        self.assertEqual(self.max_error("relu", -5, 5), 0.0)
        self.assertEqual(self.max_error("identity", -0.9, 0.9), 0.0)

    def test_극단값이_NaN이_되지_않는다(self):
        dim = 8
        for act in ("tanh", "sigmoid", "relu", "identity"):
            r = runner.load(bundle.pack_mlp([(np.eye(dim), np.zeros(dim), act)]))
            out = r.step(np.array([1e30, -1e30, 1e10, -1e10, 88.5, -88.5, 0.0, 1e-30], dtype=np.float32))
            self.assertTrue(np.isfinite(out).all(), act)
            self.assertEqual(r.violations, 0, act)


class DeterminismTests(unittest.TestCase):
    def test_같은_번들과_같은_입력은_같은_출력이다(self):
        rng = np.random.default_rng(3)
        blob = bundle.pack_mlp(random_layers(rng, [29, 64, 8], ["tanh", "tanh"]))
        obs = [rng.standard_normal(29).astype(np.float32) for _ in range(30)]
        a, b = runner.load(blob), runner.load(blob)
        for o in obs:
            self.assertEqual(a.step(o).tobytes(), b.step(o).tobytes())

    def test_같은_입력으로_만든_번들은_바이트까지_같다(self):
        rng = np.random.default_rng(4)
        layers = random_layers(rng, [5, 7, 2], ["relu", "tanh"])
        self.assertEqual(bundle.pack_mlp(layers, name="a"), bundle.pack_mlp(layers, name="a"))


class BadDataTests(unittest.TestCase):
    def good_data(self):
        rng = np.random.default_rng(5)
        data, obs_dim, act_dim = bundle.mlp_data(random_layers(rng, [4, 8, 2], ["tanh", "tanh"]))
        return bytearray(data), obs_dim, act_dim

    def run_with(self, data, obs_dim=4, act_dim=2):
        manifest = {"kind": "wasm", "abi": 1, "interface": 1, "name": "bad", "obs_dim": obs_dim, "act_dim": act_dim}
        return runner.load(bundle.write_bundle(manifest, bundle.core_wasm(), bytes(data)))

    def expect_init_failed(self, data, rc, **kw):
        with self.assertRaises(runner.PolicyError) as cm:
            self.run_with(data, **kw)
        self.assertEqual(cm.exception.code, "init_failed")
        self.assertIn(f"코드 {rc} ", cm.exception.message)

    def test_정상(self):
        data, _, _ = self.good_data()
        self.assertEqual(self.run_with(data).step([0, 0, 0, 0]).shape, (2,))

    def test_magic이_다르면_1(self):
        data, _, _ = self.good_data()
        data[0] ^= 0xFF
        self.expect_init_failed(data, 1)

    def test_data가_없으면_거부(self):
        # data.bin 이 없으면 코어는 초기화되지 못한다 (obs_dim 이 0 이라 manifest 와도 다르다)
        manifest = {"kind": "wasm", "abi": 1, "interface": 1, "name": "nodata", "obs_dim": 4, "act_dim": 2}
        with self.assertRaises(runner.PolicyError):
            runner.load(bundle.write_bundle(manifest, bundle.core_wasm()))

    def test_version이_다르면_2(self):
        data, _, _ = self.good_data()
        data[4:8] = struct.pack("<I", 2)
        self.expect_init_failed(data, 2)

    def test_길이가_이상하면_3(self):
        data, _, _ = self.good_data()
        for bad in (0, 31, 9 * 1024 * 1024, len(data) + 1):
            d = bytearray(data)
            d[8:12] = struct.pack("<I", bad)
            with self.subTest(total=bad):
                self.expect_init_failed(d, 3)

    def test_차원과_개수가_범위를_벗어나면_4(self):
        for offset, value in ((12, 0), (12, 1025), (16, 0), (16, 1025), (20, 0), (20, 17), (24, 2), (28, 1)):
            d, _, _ = self.good_data()
            d[offset:offset + 4] = struct.pack("<I", value)
            with self.subTest(offset=offset, value=value):
                self.expect_init_failed(d, 4)

    def test_레이어_연결이_맞지_않으면_5(self):
        d, _, _ = self.good_data()
        d[32 + 4:32 + 8] = struct.pack("<I", 5)  # 첫 레이어의 입력 차원
        self.expect_init_failed(d, 5)

    def test_마지막_출력이_act_dim과_다르면_5(self):
        d, _, _ = self.good_data()
        d[16:20] = struct.pack("<I", 3)
        self.expect_init_failed(d, 5, act_dim=3)

    def test_지원하지_않는_레이어_종류와_활성화는_6(self):
        d, _, _ = self.good_data()
        d[32:36] = struct.pack("<I", 1)  # type
        self.expect_init_failed(d, 6)
        d, _, _ = self.good_data()
        d[32 + 12:32 + 16] = struct.pack("<I", 9)  # activation
        self.expect_init_failed(d, 6)

    def test_잘린_데이터는_7(self):
        d, _, _ = self.good_data()
        d[8:12] = struct.pack("<I", len(d) - 4)  # 총 길이를 줄이면 마지막 편향이 잘린다
        self.expect_init_failed(d, 7)

    def test_남는_바이트는_8(self):
        d, _, _ = self.good_data()
        d += b"\0" * 4
        d[8:12] = struct.pack("<I", len(d))
        self.expect_init_failed(d, 8)


class BudgetTests(unittest.TestCase):
    def test_연산량_예산을_보여_준다(self):
        """코어가 제어 스텝 한 번에 쓰는 연산량(fuel)을 MAC(곱셈-덧셈) 수와 함께 잰다. 기본 한도 5,000,000 과 비교용."""
        rng = np.random.default_rng(6)
        rows = []
        for dims in ([29, 64, 8], [29, 256, 256, 8], [64, 512, 512, 12]):
            layers = random_layers(rng, dims, ["tanh"] * (len(dims) - 1))
            r = runner.load(bundle.pack_mlp(layers))
            r.step(rng.standard_normal(dims[0]).astype(np.float32))
            macs = sum(a * b for a, b in zip(dims[:-1], dims[1:]))
            rows.append((dims, macs, r.last_fuel))
            self.assertLess(r.last_fuel, runner.Limits().step_fuel, dims)
        for dims, macs, fuel in rows:
            print(f"\n    {dims}: MAC {macs:,}, 연산량(fuel) {fuel:,} (MAC 당 약 {fuel / macs:.1f})", end="")

    def test_한도를_넘는_큰_네트워크는_거부된다(self):
        rng = np.random.default_rng(7)
        layers = random_layers(rng, [1024, 1024, 8], ["tanh", "tanh"])  # MAC 약 105만
        r = runner.load(bundle.pack_mlp(layers))
        with self.assertRaises(runner.PolicyError) as cm:
            r.step(rng.standard_normal(1024).astype(np.float32))
        self.assertEqual(cm.exception.code, "out_of_fuel")


if __name__ == "__main__":
    unittest.main()
