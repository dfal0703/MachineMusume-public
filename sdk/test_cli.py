"""sdk/cli.py 단위 테스트. 실행: python3 -m unittest discover -s sdk"""
import contextlib
import io
import os
import sys
import tempfile
import unittest

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sdk import bundle, cli, runner  # noqa: E402


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def path(self, name):
        return os.path.join(self.dir, name)

    def save_npz(self, name="weights.npz", **arrays):
        np.savez(self.path(name), **arrays)
        return self.path(name)

    def good_arrays(self):
        rng = np.random.default_rng(0)
        return dict(W0=rng.standard_normal((8, 4)), b0=np.zeros(8), W1=rng.standard_normal((2, 8)), b1=np.zeros(2),
                    activations=np.array(["tanh", "identity"]))

    def test_npz를_번들로_만들고_시험까지_통과한다(self):
        npz = self.save_npz(**self.good_arrays())
        out = self.path("model.mmb")
        code, stdout, stderr = run_cli("pack-npz", npz, out, "--name", "내모델")
        self.assertEqual((code, stderr), (0, ""), stdout)
        with open(out, "rb") as f:
            b = bundle.read_bundle(f.read())
        self.assertEqual((b.manifest["name"], b.manifest["obs_dim"], b.manifest["act_dim"]), ("내모델", 4, 2))
        code, stdout, stderr = run_cli("check", out)
        self.assertEqual((code, stderr), (0, ""), stdout)
        self.assertIn("통과", stdout)

    def test_이름을_생략하면_파일_이름을_쓴다(self):
        npz = self.save_npz("walker.npz", **self.good_arrays())
        out = self.path("m.mmb")
        self.assertEqual(run_cli("pack-npz", npz, out)[0], 0)
        with open(out, "rb") as f:
            self.assertEqual(bundle.read_bundle(f.read()).manifest["name"], "walker")

    def test_정규화를_넣을_수_있다(self):
        arrays = self.good_arrays()
        arrays.update(obs_mean=np.zeros(4), obs_std=np.ones(4))
        out = self.path("m.mmb")
        self.assertEqual(run_cli("pack-npz", self.save_npz(**arrays), out)[0], 0)

    def test_activations가_없으면_이유를_알려_준다(self):
        arrays = self.good_arrays()
        del arrays["activations"]
        code, _, stderr = run_cli("pack-npz", self.save_npz(**arrays), self.path("m.mmb"))
        self.assertEqual(code, 1)
        self.assertIn("activations", stderr)
        self.assertFalse(os.path.exists(self.path("m.mmb")))

    def test_가중치가_빠지면_이유를_알려_준다(self):
        arrays = self.good_arrays()
        del arrays["W1"]
        code, _, stderr = run_cli("pack-npz", self.save_npz(**arrays), self.path("m.mmb"))
        self.assertEqual(code, 1)
        self.assertIn("W1", stderr)

    def test_모양이_틀리면_이유를_알려_준다(self):
        arrays = self.good_arrays()
        arrays["b0"] = np.zeros(3)
        code, _, stderr = run_cli("pack-npz", self.save_npz(**arrays), self.path("m.mmb"))
        self.assertEqual(code, 1)
        self.assertIn("모양", stderr)

    def test_NaN_가중치는_거부(self):
        arrays = self.good_arrays()
        arrays["W0"][0, 0] = np.nan
        code, _, stderr = run_cli("pack-npz", self.save_npz(**arrays), self.path("m.mmb"))
        self.assertEqual(code, 1)
        self.assertIn("NaN", stderr)

    def test_npz가_아닌_파일과_없는_파일(self):
        bad = self.path("bad.npz")
        with open(bad, "wb") as f:
            f.write(b"not an npz")
        self.assertEqual(run_cli("pack-npz", bad, self.path("m.mmb"))[0], 1)
        self.assertEqual(run_cli("pack-npz", self.path("missing.npz"), self.path("m.mmb"))[0], 1)

    def test_pickle이_든_npz는_읽지_않는다(self):
        p = self.path("pickled.npz")
        np.savez(p, activations=np.array([{"a": 1}], dtype=object))  # 객체 배열은 pickle 로 저장된다
        code, _, stderr = run_cli("pack-npz", p, self.path("m.mmb"))
        self.assertEqual(code, 1)
        self.assertIn("pickle", stderr.lower())

    def test_check는_번들이_아닌_파일을_거부(self):
        bad = self.path("x.mmb")
        with open(bad, "wb") as f:
            f.write(b"nope")
        code, _, stderr = run_cli("check", bad)
        self.assertEqual(code, 1)
        self.assertIn("bad_bundle", stderr)

    def test_check는_없는_파일을_거부(self):
        self.assertEqual(run_cli("check", self.path("missing.mmb"))[0], 1)

    def mlp_arrays(self, hidden):
        """38 → hidden → hidden → 10 (경기가 쓰는 관측·행동 차원)."""
        rng = np.random.default_rng(1)
        return dict(W0=rng.standard_normal((hidden, 38)) * 0.1, b0=np.zeros(hidden),
                    W1=rng.standard_normal((hidden, hidden)) * 0.1, b1=np.zeros(hidden),
                    W2=rng.standard_normal((10, hidden)) * 0.1, b2=np.zeros(10),
                    activations=np.array(["tanh", "tanh", "tanh"]))

    def test_check는_등록_기준_안의_큰_모델을_통과시킨다(self):
        # 256×256 은 스텝당 약 86만이라 기준(1,000,000) 안이다
        out = self.path("m256.mmb")
        self.assertEqual(run_cli("pack-npz", self.save_npz(**self.mlp_arrays(256)), out)[0], 0)
        code, stdout, stderr = run_cli("check", out)
        self.assertEqual((code, stderr), (0, ""), stdout)
        self.assertIn("등록 기준", stdout)
        self.assertIn("통과", stdout)

    def test_check는_등록_기준을_넘는_모델을_거부한다(self):
        # 300×300 은 스텝당 약 115만이라 기준(1,000,000)을 넘는다. 경기 중 한도(5,000,000)에는 한참 못 미친다
        out = self.path("m300.mmb")
        self.assertEqual(run_cli("pack-npz", self.save_npz(**self.mlp_arrays(300)), out)[0], 0)
        code, stdout, stderr = run_cli("check", out)
        self.assertEqual(code, 1)
        self.assertIn("too_heavy", stderr)
        self.assertIn("1,000,000", stderr)
        self.assertNotIn("통과", stdout)

    def test_사용법_오류는_종료한다(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main([])


if __name__ == "__main__":
    unittest.main()
