"""sim/training.py 단위 테스트. 실행: python3 -m unittest discover -s sim"""
import os
import sys
import unittest

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sim import ACT_DIM, CONTROL_HZ, OBS_DIM, arena, training  # noqa: E402


class TrainingEnvTests(unittest.TestCase):
    def test_reset은_관측을_돌려준다(self):
        env = training.TrainingEnv()
        obs = env.reset(seed=1)
        self.assertEqual(obs.shape, (OBS_DIM,))
        self.assertEqual(obs.dtype, np.float32)
        self.assertEqual((env.obs_dim, env.act_dim), (OBS_DIM, ACT_DIM))
        self.assertEqual(env.seed, 1)

    def test_경기와_같은_관측이다(self):
        env = training.TrainingEnv(weather="rain")
        obs = env.reset(seed=4)
        ref = arena.Arena(1, arena.ArenaConfig(weather="rain"), seed=4).observe()[0]
        np.testing.assert_array_equal(obs, ref)

    def test_step은_보상을_주지_않는다(self):
        env = training.TrainingEnv()
        env.reset(seed=1)
        obs, done, info = env.step(np.zeros(ACT_DIM))
        self.assertEqual(obs.shape, (OBS_DIM,))
        self.assertIs(done, False)
        self.assertEqual(set(info), {"time", "distance", "finished", "fallen"})   # reward 가 없다
        self.assertAlmostEqual(info["time"], 1.0 / CONTROL_HZ)

    def test_제한_시간에_끝난다(self):
        env = training.TrainingEnv(duration=1.0)
        env.reset(seed=1)
        for k in range(CONTROL_HZ):
            _, done, info = env.step(np.zeros(ACT_DIM))
            self.assertEqual(done, k == CONTROL_HZ - 1)
        self.assertFalse(info["finished"])

    def test_결승선에서_끝난다(self):
        env = training.TrainingEnv(track_length=-1.0, duration=10.0)   # 출발선 뒤에 두면 첫 스텝에 통과한다
        env.reset(seed=1)
        _, done, info = env.step(np.zeros(ACT_DIM))
        self.assertTrue(done and info["finished"])

    def test_끝난_뒤나_reset_전에는_step을_거부(self):
        env = training.TrainingEnv(duration=0.02)
        with self.assertRaises(RuntimeError):
            env.step(np.zeros(ACT_DIM))
        env.reset(seed=1)
        env.step(np.zeros(ACT_DIM))
        with self.assertRaises(RuntimeError):
            env.step(np.zeros(ACT_DIM))
        env.reset(seed=1)            # 다시 시작하면 된다
        env.step(np.zeros(ACT_DIM))

    def test_같은_시드와_행동은_같은_결과(self):
        rng = np.random.default_rng(5)
        actions = rng.uniform(-1, 1, (60, ACT_DIM))
        runs = []
        for _ in range(2):
            env = training.TrainingEnv(weather="dust")
            env.reset(seed=11)
            runs.append([env.step(a)[0].tobytes() for a in actions])
        self.assertEqual(runs[0], runs[1])

    def test_시드를_생략하면_정하고_기록한다(self):
        env = training.TrainingEnv()
        env.reset()
        self.assertIsInstance(env.seed, int)
        self.assertGreaterEqual(env.seed, 0)

    def test_에피소드마다_장애물이_달라진다(self):
        env = training.TrainingEnv()
        env.reset(seed=1)
        a = env.arena.obstacles
        env.reset(seed=2)
        self.assertNotEqual(a, env.arena.obstacles)

    def test_잘못된_인자(self):
        with self.assertRaises(ValueError):
            training.TrainingEnv(weather="snow")
        env = training.TrainingEnv()
        env.reset(seed=1)
        with self.assertRaises(ValueError):
            env.step(np.zeros(ACT_DIM + 1))

    def test_NaN_행동도_견딘다(self):
        env = training.TrainingEnv()
        env.reset(seed=1)
        obs, _, _ = env.step(np.full(ACT_DIM, np.nan))
        self.assertTrue(np.isfinite(obs).all())

    def test_화면용_자세(self):
        env = training.TrainingEnv()
        env.reset(seed=1)
        self.assertEqual(env.poses().shape[0], 1)


class TrainingBotsTests(unittest.TestCase):
    """훈련장 방의 '봇 추가' 옵션."""

    def test_봇이_함께_달린다(self):
        env = training.TrainingEnv(bots=("stander", "lurcher"))
        obs = env.reset(seed=1)
        self.assertEqual(obs.shape, (OBS_DIM,))
        self.assertEqual(env.poses().shape[0], 3)                       # 학습하는 유닛 + 봇 2
        for _ in range(100):
            obs, done, info = env.step(np.zeros(ACT_DIM))
        self.assertEqual(len(info["rivals"]), 2)
        self.assertLess(abs(info["rivals"][0]), 0.1)                    # 꼿꼿이는 제자리
        self.assertGreater(info["rivals"][1], 0.5)                      # 쏠림이는 2초 동안 앞으로 쏠린다

    def test_봇이_없으면_info에_rivals가_없다(self):
        env = training.TrainingEnv()
        env.reset(seed=1)
        self.assertNotIn("rivals", env.step(np.zeros(ACT_DIM))[2])

    def test_봇은_학습하는_유닛의_관측과_결과를_바꾸지_않는다(self):
        """라인이 떨어져 있으므로 봇이 있어도 학습하는 유닛은 똑같이 움직여야 한다."""
        rng = np.random.default_rng(3)
        actions = rng.uniform(-1, 1, (100, ACT_DIM))
        solo, with_bots = training.TrainingEnv(), training.TrainingEnv(bots=("stander", "lurcher", "flailer"))
        solo.reset(seed=4)
        with_bots.reset(seed=4)
        for a in actions:
            o1, _, i1 = solo.step(a)
            o2, _, i2 = with_bots.step(a)
        np.testing.assert_allclose(o1, o2, atol=1e-4)
        self.assertAlmostEqual(i1["distance"], i2["distance"], places=3)

    def test_같은_시드와_행동은_봇이_있어도_같은_결과(self):
        rng = np.random.default_rng(5)
        actions = rng.uniform(-1, 1, (60, ACT_DIM))
        runs = []
        for _ in range(2):
            env = training.TrainingEnv(bots=("lurcher", "folder"))
            env.reset(seed=7)
            out = [env.step(a) for a in actions]
            runs.append(([o.tobytes() for o, _, _ in out], out[-1][2]["rivals"]))
        self.assertEqual(runs[0], runs[1])

    def test_다시_시작하면_봇도_처음부터(self):
        env = training.TrainingEnv(bots=("lurcher",))
        env.reset(seed=1)
        for _ in range(100):
            env.step(np.zeros(ACT_DIM))
        env.reset(seed=1)
        self.assertLess(abs(env.step(np.zeros(ACT_DIM))[2]["rivals"][0]), 0.1)

    def test_잘못된_봇은_거부(self):
        with self.assertRaises(ValueError):
            training.TrainingEnv(bots=("nope",))
        with self.assertRaises(ValueError):
            training.TrainingEnv(bots=("limp",) * 32)
        training.TrainingEnv(bots=("limp",) * 31)                       # 학습하는 유닛 포함 32개까지


class TrainingUnitsTests(unittest.TestCase):
    """조종하는 유닛이 둘 이상인 훈련장 (훈련장 방의 개인당 출전 모델 수 2~3)."""

    def test_유닛이_하나면_기존과_같다(self):
        """units=1 (기본값)은 관측·행동·정보의 모양이 units 가 생기기 전과 똑같다."""
        explicit, default = training.TrainingEnv(units=1), training.TrainingEnv()
        o1, o2 = explicit.reset(seed=3), default.reset(seed=3)
        self.assertEqual((o1.shape, o2.shape), ((OBS_DIM,), (OBS_DIM,)))
        a = np.full(ACT_DIM, 0.3)
        r1, r2 = explicit.step(a), default.step(a)
        np.testing.assert_array_equal(r1[0], r2[0])
        self.assertEqual(r1[2], r2[2])
        self.assertEqual(set(r1[2]), {"time", "distance", "finished", "fallen"})
        self.assertIsInstance(r1[2]["distance"], float)
        with self.assertRaises(ValueError):
            explicit.step(np.zeros((1, ACT_DIM)))                       # 유닛이 하나면 (ACT_DIM,) 만 받는다

    def test_관측과_행동에_유닛_차원이_붙는다(self):
        env = training.TrainingEnv(units=3)
        obs = env.reset(seed=1)
        self.assertEqual((obs.shape, obs.dtype), ((3, OBS_DIM), np.float32))
        obs, done, info = env.step(np.zeros((3, ACT_DIM)))
        self.assertEqual(obs.shape, (3, OBS_DIM))
        self.assertEqual({k: len(v) for k, v in info.items() if k != "time"}, {"distance": 3, "finished": 3, "fallen": 3})
        self.assertEqual(env.poses().shape[0], 3)
        for bad in (np.zeros(ACT_DIM), np.zeros((2, ACT_DIM)), np.zeros((3, ACT_DIM + 1)), np.zeros(3 * ACT_DIM)):
            with self.subTest(shape=bad.shape), self.assertRaises(ValueError):
                env.step(bad)

    def test_조종하는_유닛들은_서로의_움직임에_영향을_주지_않는다(self):
        """라인이 떨어져 있어서, 0번 유닛에 같은 행동을 주면 1번에 무엇을 주든 혼자 달릴 때와 같아야 한다."""
        rng = np.random.default_rng(3)
        a0 = rng.uniform(-1, 1, (100, ACT_DIM))
        a1 = rng.uniform(-1, 1, (100, ACT_DIM))
        solo, duo = training.TrainingEnv(), training.TrainingEnv(units=2)
        solo.reset(seed=4)
        duo.reset(seed=4)
        for x, y in zip(a0, a1):
            o_solo, _, i_solo = solo.step(x)
            o_duo, _, i_duo = duo.step(np.stack([x, y]))
        np.testing.assert_allclose(o_solo, o_duo[0], atol=1e-4)
        self.assertAlmostEqual(i_solo["distance"], i_duo["distance"][0], places=3)
        self.assertGreater(float(np.abs(o_duo[0] - o_duo[1]).max()), 0.01)   # 다른 행동을 줬으니 1번은 다르다

    def test_모든_유닛이_결승선을_지나야_끝난다(self):
        env = training.TrainingEnv(units=2, track_length=-1.0, duration=10.0)   # 출발선 뒤에 두면 첫 스텝에 모두 통과한다
        env.reset(seed=1)
        _, done, info = env.step(np.zeros((2, ACT_DIM)))
        self.assertTrue(done)
        self.assertEqual(info["finished"], [True, True])

    def test_제한_시간에도_끝난다(self):
        env = training.TrainingEnv(units=2, duration=0.5)
        env.reset(seed=1)
        for k in range(CONTROL_HZ // 2):
            _, done, info = env.step(np.zeros((2, ACT_DIM)))
            self.assertEqual(done, k == CONTROL_HZ // 2 - 1)
        self.assertEqual(info["finished"], [False, False])

    def test_봇과_함께_달린다(self):
        env = training.TrainingEnv(units=2, bots=("stander", "lurcher"))
        self.assertEqual(env.reset(seed=1).shape, (2, OBS_DIM))
        self.assertEqual(env.poses().shape[0], 4)                       # 조종하는 유닛 2 + 봇 2
        for _ in range(100):
            _, _, info = env.step(np.zeros((2, ACT_DIM)))
        self.assertEqual(len(info["rivals"]), 2)
        self.assertLess(abs(info["rivals"][0]), 0.1)                    # 꼿꼿이는 제자리 (봇 번호가 조종 유닛 수만큼 밀리지 않았다)
        self.assertGreater(info["rivals"][1], 0.5)                      # 쏠림이는 앞으로 쏠린다

    def test_유닛이_있어도_봇의_행동은_같다(self):
        """봇의 시드는 봇 번호로 정해지므로 조종하는 유닛 수가 달라도 같은 봇은 같은 경기를 한다."""
        one, two = training.TrainingEnv(bots=("flailer",)), training.TrainingEnv(units=2, bots=("flailer",))
        one.reset(seed=5)
        two.reset(seed=5)
        for _ in range(80):
            _, _, i1 = one.step(np.zeros(ACT_DIM))
            _, _, i2 = two.step(np.zeros((2, ACT_DIM)))
        self.assertAlmostEqual(i1["rivals"][0], i2["rivals"][0], places=3)

    def test_같은_시드와_행동은_같은_결과(self):
        rng = np.random.default_rng(9)
        actions = rng.uniform(-1, 1, (50, 2, ACT_DIM))
        runs = []
        for _ in range(2):
            env = training.TrainingEnv(units=2)
            env.reset(seed=2)
            runs.append([env.step(a)[0].tobytes() for a in actions])
        self.assertEqual(runs[0], runs[1])

    def test_NaN_행동도_견딘다(self):
        env = training.TrainingEnv(units=2)
        env.reset(seed=1)
        a = np.zeros((2, ACT_DIM))
        a[1, 0] = np.nan
        obs, _, _ = env.step(a)
        self.assertTrue(np.isfinite(obs).all())

    def test_잘못된_유닛_수(self):
        for bad in (0, -1, 1.0, "2", None, True):
            with self.subTest(units=bad), self.assertRaises(ValueError):
                training.TrainingEnv(units=bad)
        training.TrainingEnv(units=32)
        with self.assertRaises(ValueError):
            training.TrainingEnv(units=2, bots=("limp",) * 31)         # 합쳐서 33개
        training.TrainingEnv(units=2, bots=("limp",) * 30)             # 합쳐서 32개


if __name__ == "__main__":
    unittest.main()
