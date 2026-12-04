"""client/training/example_learner.py (문서의 예제)가 실제로 돌아가는지. 실행: python -m unittest discover -s client/training -t ."""
import importlib.util
import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = all(importlib.util.find_spec(m) is not None for m in ("numpy", "wasmtime", "mujoco"))

if HAVE:
    import numpy as np
    from sdk import bundle
    from client.training import ModelStore, example_learner


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class ExampleLearnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ModelStore(os.path.join(self.tmp.name, "models"))

    def test_학습기가_끝까지_돈다(self):
        m = example_learner.learn(self.store, iterations=4, duration=1.0, seed=1)
        self.assertEqual((m.generation, m.has_bundle), (4, True))                            # 판마다 세대가 1 올랐다
        self.assertEqual([e.generation for e in self.store.episodes(m.id)], [1, 2, 3, 4])   # 판마다 데이터가 저장됐다
        self.assertEqual(bundle.generation_of(bundle.read_bundle(self.store.bundle(m.id)).manifest), 4)

    def test_포장한_번들은_서버에_올릴_수_있다(self):
        m = example_learner.learn(self.store, iterations=2, duration=1.0, seed=1)
        self.store.assign_slot(1, m.id)
        plan = self.store.prepare_uploads()
        self.assertTrue(plan.ok, [p.message for p in plan.problems])
        self.assertEqual((plan.uploads[0].generation, plan.uploads[0].name), (2, m.name))

    def test_학습기의_정책이_번들로_포장한_정책과_같다(self):
        """학습 프로그램이 numpy 로 계산한 행동과, 포장한 번들을 샌드박스에서 돌린 행동이 같아야 한다 (그래야 훈련한 대로 경기에서 움직인다)."""
        from sdk import runner
        rng = np.random.default_rng(3)
        mine = example_learner.init_policy(rng)
        policy = runner.load(mine.pack("t"))
        for _ in range(20):
            obs = rng.standard_normal(example_learner.OBS_DIM).astype(np.float32)
            np.testing.assert_allclose(policy.step(obs), mine.act(obs.astype(np.float64)), atol=1e-4)

    def test_번들에서_꺼낸_정책은_원래_정책과_같다(self):
        """이어서 학습하려고 번들에서 가중치를 꺼내면 포장하기 전과 같은 행동을 낸다 (관측 정규화가 있어도)."""
        rng = np.random.default_rng(4)
        w0, w1 = rng.standard_normal((12, 38)) * 0.2, rng.standard_normal((10, 12)) * 0.2
        mean, std = rng.standard_normal(38), rng.uniform(0.5, 2.0, 38)
        blob = bundle.pack_mlp([(w0, np.zeros(12), "relu"), (w1, np.zeros(10), "tanh")], obs_mean=mean, obs_std=std, name="정규화 모델")
        loaded = example_learner.load_policy(blob)
        self.assertEqual([name for _, _, name in loaded.layers], ["relu", "tanh"])
        self.assertIsNotNone(loaded.mean)
        original = example_learner.Policy([(w0, np.zeros(12), "relu"), (w1, np.zeros(10), "tanh")], mean, std)
        for _ in range(10):
            obs = rng.standard_normal(38)
            np.testing.assert_allclose(loaded.act(obs), original.act(obs), atol=1e-5)
        self.assertEqual(bundle.read_bundle(loaded.pack("다시")).data, bundle.read_bundle(blob).data, "다시 포장해도 데이터가 같다")

    def test_이어서_학습하면_같은_모델의_세대가_이어진다(self):
        m = example_learner.learn(self.store, iterations=3, duration=1.0, seed=1)
        self.assertEqual(m.generation, 3)
        again = example_learner.learn(self.store, iterations=2, duration=1.0, seed=7, model_id=m.id)
        self.assertEqual((again.id, again.name, again.generation), (m.id, m.name, 5), "새 모델이 아니라 같은 모델이고 세대는 3 + 2")
        self.assertEqual(len(self.store.models()), 1)
        self.assertEqual([e.generation for e in self.store.episodes(m.id)], [1, 2, 3, 4, 5])
        self.assertEqual(bundle.generation_of(bundle.read_bundle(self.store.bundle(m.id)).manifest), 5, "번들에 적힌 세대도 이어진다")

    def test_이어서_학습은_저장된_가중치에서_시작한다(self):
        """시작 정책이 저장된 번들의 것이다: 잡음을 더하지 않으면(sigma=0) 번들의 가중치가 그대로 다시 저장된다."""
        m = example_learner.learn(self.store, iterations=2, duration=1.0, seed=1)
        before = bundle.read_bundle(self.store.bundle(m.id)).data
        example_learner.learn(self.store, iterations=2, duration=1.0, seed=9, sigma=0.0, model_id=m.id)
        self.assertEqual(bundle.read_bundle(self.store.bundle(m.id)).data, before)

    def test_이어서_학습할_수_없는_모델은_이유를_알린다(self):
        from client.training.store import StoreError
        empty = self.store.create("번들 없음")
        with self.assertRaises(StoreError):
            example_learner.learn(self.store, iterations=1, duration=1.0, model_id=empty.id)
        with self.assertRaises(StoreError):
            example_learner.learn(self.store, iterations=1, duration=1.0, model_id="m99")

    def test_명령줄로_이어서_학습한다(self):
        import contextlib
        import io
        root = os.path.join(self.tmp.name, "cli2")
        with contextlib.redirect_stdout(io.StringIO()):
            example_learner.main(["--iterations", "2", "--duration", "1", "--root", root])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = example_learner.main(["--iterations", "2", "--duration", "1", "--root", root, "--model", "m1"])
        self.assertEqual(code, 0)
        self.assertIn("세대 2 -> 4", out.getvalue())

    def test_명령줄(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = example_learner.main(["--iterations", "2", "--duration", "1", "--root", os.path.join(self.tmp.name, "cli")])
        self.assertEqual(code, 0)
        self.assertIn("세대 2", out.getvalue())
        self.assertIn("예", out.getvalue())


if __name__ == "__main__":
    unittest.main()
