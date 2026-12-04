"""sim/unit.py, sim/arena.py 단위 테스트. 실행: python3 -m unittest discover -s sim"""
import os
import sys
import unittest

import mujoco
import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sim import ACT_DIM, CONTROL_HZ, OBS_DIM, PHYSICS_DT, SUBSTEPS, arena, unit  # noqa: E402

GEARS = np.array([unit.JOINTS[n].gear for n in unit.JOINT_ORDER])


def pd_stand(o, kp_leg=100.0, kd_leg=10.0, kp_arm=30.0, kd_arm=3.0):
    """모든 관절을 0 자세로 붙잡는 PD 제어. 서 있을 수 있는 설계인지 확인하는 데 쓴다."""
    leg = np.array([("hip" in n or "knee" in n) for n in unit.JOINT_ORDER])
    kp = np.where(leg, kp_leg, kp_arm)
    kd = np.where(leg, kd_leg, kd_arm)
    tau = kp * (0.0 - o[10:20]) - kd * o[20:30]
    return np.clip(tau / GEARS, -1, 1)


def run(a, controller, seconds):
    for _ in range(int(seconds * CONTROL_HZ)):
        o = a.observe()
        a.step(np.stack([controller(o[i]) for i in range(a.n)]))


class ConstantsTests(unittest.TestCase):
    def test_주기_상수가_맞다(self):
        self.assertAlmostEqual(PHYSICS_DT * SUBSTEPS * CONTROL_HZ, 1.0)
        self.assertEqual((OBS_DIM, ACT_DIM), (38, 10))

    def test_유닛_구성(self):
        self.assertEqual(unit.N_JOINTS, 10)
        self.assertEqual(unit.JOINT_ORDER, ("hip_pitch_l", "hip_roll_l", "knee_l", "hip_pitch_r", "hip_roll_r", "knee_r",
                                            "shoulder_l", "elbow_l", "shoulder_r", "elbow_r"))
        self.assertEqual(len(unit.BODY_NAMES), 9)
        self.assertEqual(unit.BODY_NAMES[0], "torso")
        self.assertAlmostEqual(unit.TOTAL_MASS, 36.4, places=1)

    def test_부모가_자식보다_앞에_온다(self):
        seen = set()
        for b in unit.BODIES:
            self.assertTrue(b.parent is None or b.parent in seen, b.name)
            seen.add(b.name)

    def test_관측_구성은_빈틈도_겹침도_없다(self):
        pos = 0
        for name, lo, hi in arena.OBS_LAYOUT:
            self.assertEqual(lo, pos, name)
            self.assertGreater(hi, lo, name)
            pos = hi
        self.assertEqual(pos, OBS_DIM)


class ModelTests(unittest.TestCase):
    def test_모델_구조와_질량(self):
        a = arena.Arena(2, seed=0)
        self.assertEqual(a.model.nu, 2 * ACT_DIM)
        self.assertEqual(a.model.njnt, 2 * (ACT_DIM + 1))   # 관절 10개 + 자유 관절
        self.assertAlmostEqual(float(sum(a.model.body_mass)), 2 * unit.TOTAL_MASS, places=1)

    def test_토크_한도는_gear_와_같다(self):
        a = arena.Arena(1, seed=0)
        np.testing.assert_allclose(a.model.actuator_gear[a._act[0], 0], GEARS)
        np.testing.assert_array_equal(a.model.actuator_ctrlrange[a._act[0]], np.tile([-1.0, 1.0], (ACT_DIM, 1)))

    def test_관절_범위가_정의대로다(self):
        a = arena.Arena(1, seed=0)
        for k, name in enumerate(unit.JOINT_ORDER):
            lo, hi = np.radians(unit.JOINTS[name].range_deg)
            j = mujoco.mj_name2id(a.model, mujoco.mjtObj.mjOBJ_JOINT, f"u0_{name}")
            np.testing.assert_allclose(a.model.jnt_range[j], [lo, hi], atol=1e-6, err_msg=name)

    def test_같은_입력은_같은_모델이다(self):
        x = arena.build_mjcf(3, arena.ArenaConfig(), arena.make_obstacles(5, arena.ArenaConfig()))
        y = arena.build_mjcf(3, arena.ArenaConfig(), arena.make_obstacles(5, arena.ArenaConfig()))
        self.assertEqual(x, y)

    def test_잘못된_인자(self):
        with self.assertRaises(ValueError):
            arena.Arena(0)
        with self.assertRaises(ValueError):
            arena.Arena(33)
        with self.assertRaises(ValueError):
            arena.Arena(1, arena.ArenaConfig(weather="snow"))


class ObstacleTests(unittest.TestCase):
    def test_시드가_같으면_같고_다르면_다르다(self):
        c = arena.ArenaConfig()
        self.assertEqual(arena.make_obstacles(7, c), arena.make_obstacles(7, c))
        self.assertNotEqual(arena.make_obstacles(7, c), arena.make_obstacles(8, c))

    def test_배치_규칙(self):
        c = arena.ArenaConfig()
        for seed in range(20):
            obs = arena.make_obstacles(seed, c)
            self.assertGreater(len(obs), 3)
            self.assertGreaterEqual(obs[0].x, c.first_obstacle_x)          # 출발선 근처에는 없다
            self.assertLess(obs[-1].x, c.track_length - 5.0 + 1e-9)
            for o in obs:
                self.assertTrue(c.obstacle_height[0] <= o.height <= c.obstacle_height[1])
                self.assertTrue(c.obstacle_depth[0] <= o.depth <= c.obstacle_depth[1])
            gaps = np.diff([o.x for o in obs])
            self.assertTrue(((gaps >= c.obstacle_gap[0] - 0.01) & (gaps <= c.obstacle_gap[1] + 0.01)).all(), (seed, gaps))
            fronts = [o.front for o in obs]
            self.assertEqual(fronts, sorted(fronts))                       # 센서가 정렬을 전제한다

    def test_모든_라인에_똑같이_놓인다(self):
        a = arena.Arena(4, seed=3)
        m = a.model
        for k, o in enumerate(a.obstacles):
            geoms = [m.geom(f"obs_{i}_{k}") for i in range(4)]
            for g in geoms:
                self.assertAlmostEqual(g.pos[0], o.x, places=5)
                self.assertAlmostEqual(g.size[2] * 2, o.height, places=5)
                self.assertAlmostEqual(g.size[0] * 2, o.depth, places=5)
            ys = [g.pos[1] for g in geoms]
            np.testing.assert_allclose(np.diff(ys), a.config.lane_width, atol=1e-6)

    def test_라인은_가운데를_기준으로_늘어선다(self):
        a = arena.Arena(3, seed=0)
        np.testing.assert_allclose(a._lane_y, [-2.0, 0.0, 2.0])
        o = a.observe()
        np.testing.assert_allclose(o[:, 33], 0.0, atol=1e-3)   # 시작할 때 각자 자기 라인 중심에 있다


class ObservationTests(unittest.TestCase):
    def test_시작_관측(self):
        a = arena.Arena(1, seed=0)
        o = a.observe()
        self.assertEqual(o.shape, (1, OBS_DIM))
        self.assertEqual(o.dtype, np.float32)
        o = o[0]
        np.testing.assert_allclose(o[0:3], [0, 0, -1], atol=1e-5)          # 똑바로 서 있다
        self.assertAlmostEqual(float(o[9]), unit.STAND_HEIGHT + unit.START_CLEARANCE, places=2)
        np.testing.assert_allclose(o[10:20], 0.0, atol=1e-6)               # 관절은 0 자세
        np.testing.assert_allclose(o[32:34], 0.0, atol=1e-3)               # 출발선, 라인 중심
        first = a.obstacles[0]
        self.assertLess(first.front, arena.SENSOR_RANGE)                    # 첫 장애물(8m)은 센서 범위(10m) 안이라 보인다
        np.testing.assert_allclose(o[34:36], [first.front, first.height], atol=1e-3)
        self.assertGreater(o[36], first.front)                              # 둘째 장애물은 더 멀다

    def test_서_있으면_두_발이_닿는다(self):
        a = arena.Arena(1, seed=0)
        run(a, pd_stand, 1.0)
        np.testing.assert_array_equal(a.observe()[0, 30:32], [1.0, 1.0])

    def test_장애물_센서(self):
        a = arena.Arena(1, seed=3)
        o1, o2 = a.obstacles[0], a.obstacles[1]
        for x, want in ((o1.front - 3.0, (3.0, o1.height, o2.front - (o1.front - 3.0), o2.height)),
                        (o1.front + 0.5, (o2.front - (o1.front + 0.5), o2.height, a.obstacles[2].front - (o1.front + 0.5), a.obstacles[2].height))):
            a.data.qpos[a._root_q[0]] = x
            mujoco.mj_forward(a.model, a.data)
            got = a.observe()[0, 34:38]
            # 센서 범위(10m) 밖이면 거리는 10, 높이는 0 으로 나온다
            want = list(want)
            for k in (0, 2):
                if want[k] >= arena.SENSOR_RANGE:
                    want[k], want[k + 1] = arena.SENSOR_RANGE, 0.0
            np.testing.assert_allclose(got, want, atol=1e-4, err_msg=f"x={x}")

    def test_마지막_장애물_뒤에서는_없음으로_나온다(self):
        a = arena.Arena(1, seed=3)
        a.data.qpos[a._root_q[0]] = a.obstacles[-1].front + 1.0
        mujoco.mj_forward(a.model, a.data)
        np.testing.assert_allclose(a.observe()[0, 34:38], [arena.SENSOR_RANGE, 0, arena.SENSOR_RANGE, 0])

    def test_앞으로_가면_progress가_늘어난다(self):
        a = arena.Arena(1, seed=0)
        a.data.qpos[a._root_q[0]] = 42.0
        mujoco.mj_forward(a.model, a.data)
        self.assertAlmostEqual(float(a.observe()[0, 32]), 42.0, places=3)
        self.assertAlmostEqual(float(a.progress()[0]), 42.0, places=3)

    def test_몸통_기준_속도는_회전을_따른다(self):
        """몸통을 z 축으로 90도 돌려 놓고 +x(월드) 속도를 주면, 몸통 좌표계에서는 -y 로 보여야 한다."""
        a = arena.Arena(1, seed=0)
        q = a._root_q[0]
        a.data.qpos[q + 3:q + 7] = [np.cos(np.pi / 4), 0, 0, np.sin(np.pi / 4)]   # z 축 +90도
        a.data.qvel[a._root_v[0]:a._root_v[0] + 3] = [2.0, 0.0, 0.0]
        mujoco.mj_forward(a.model, a.data)
        np.testing.assert_allclose(a.observe()[0, 3:6], [0.0, -2.0, 0.0], atol=1e-5)

    def test_관측이_유한하다(self):
        a = arena.Arena(3, seed=1)
        rng = np.random.default_rng(0)
        for _ in range(200):
            a.step(rng.uniform(-1, 1, (3, ACT_DIM)))
            self.assertTrue(np.isfinite(a.observe()).all())


class DynamicsTests(unittest.TestCase):
    def test_PD로_서_있을_수_있다(self):
        """이 유닛이 관절 토크 명령만으로 서 있을 수 있다는 근거. 학습 가능성의 최소 조건이다."""
        a = arena.Arena(1, seed=0)
        run(a, pd_stand, 5.0)
        o = a.observe()[0]
        self.assertGreater(o[9], 0.80)
        self.assertGreater(float(a.data.xmat[a._torso[0]].reshape(3, 3)[2, 2]), 0.99)
        self.assertFalse(bool(a.fallen()[0]))
        self.assertLess(abs(float(a.progress()[0])), 0.05)

    def test_힘을_안_주면_쓰러진다(self):
        a = arena.Arena(1, seed=0)
        run(a, lambda o: np.zeros(ACT_DIM), 3.0)
        self.assertTrue(bool(a.fallen()[0]))
        self.assertLess(a.observe()[0, 9], 0.45)

    def test_행동은_자르고_NaN은_0으로_쓴다(self):
        a = arena.Arena(1, seed=0)
        a.step(np.array([[np.nan, np.inf, -np.inf, 5.0, -5.0, 0.5, 0, 0, 0, 0]]))
        np.testing.assert_allclose(a.data.ctrl[a._act[0]], [0, 0, 0, 1, -1, 0.5, 0, 0, 0, 0])

    def test_행동_모양이_틀리면_거부(self):
        a = arena.Arena(2, seed=0)
        with self.assertRaises(ValueError):
            a.step(np.zeros((2, ACT_DIM - 1)))
        with self.assertRaises(ValueError):
            a.step(np.zeros(ACT_DIM))

    def test_시간이_흐른다(self):
        a = arena.Arena(1, arena.ArenaConfig(duration=1.0), seed=0)
        self.assertFalse(a.time_up)
        for _ in range(CONTROL_HZ):
            a.step(np.zeros((1, ACT_DIM)))
        self.assertAlmostEqual(a.time, 1.0)
        self.assertTrue(a.time_up)

    def test_같은_시드와_입력은_같은_결과(self):
        rng = np.random.default_rng(4)
        actions = rng.uniform(-1, 1, (100, 2, ACT_DIM))
        out = []
        for _ in range(2):
            a = arena.Arena(2, arena.ArenaConfig(weather="dust"), seed=9)
            for act in actions:
                a.step(act)
            out.append((a.data.qpos.tobytes(), a.observe().tobytes()))
        self.assertEqual(out[0], out[1])

    def test_관절은_범위를_크게_벗어나지_않는다(self):
        a = arena.Arena(1, seed=0)
        rng = np.random.default_rng(2)
        lo = np.array([np.radians(unit.JOINTS[n].range_deg[0]) for n in unit.JOINT_ORDER])
        hi = np.array([np.radians(unit.JOINTS[n].range_deg[1]) for n in unit.JOINT_ORDER])
        worst = 0.0
        for _ in range(400):
            a.step(rng.uniform(-1, 1, (1, ACT_DIM)))
            q = a.observe()[0, 10:20]
            worst = max(worst, float(np.max(np.maximum(lo - q, q - hi))))
        # 한계는 부드러운 제약이라 임의의 최대 토크에는 조금 넘는다. 이 설정에서 측정한 최악은 0.117 rad(6.7도)다.
        # (제약을 기본값으로 두면 0.261 rad(15도)였다)
        self.assertLess(worst, 0.15)

    def test_무작위_최대_토크에도_값이_터지지_않는다(self):
        a = arena.Arena(4, seed=0)
        rng = np.random.default_rng(3)
        for _ in range(500):
            a.step(rng.choice([-1.0, 1.0], (4, ACT_DIM)))
        self.assertTrue(np.isfinite(a.data.qpos).all() and np.isfinite(a.data.qvel).all())

    def test_자세_배열(self):
        a = arena.Arena(3, seed=0)
        p = a.poses()
        self.assertEqual(p.shape, (3, len(unit.BODY_NAMES), 7))
        np.testing.assert_allclose(np.linalg.norm(p[..., 3:], axis=-1), 1.0, atol=1e-5)   # 쿼터니언은 단위 길이


class WallTests(unittest.TestCase):
    """유닛은 경기장 밖으로 나갈 수 없다."""

    def shoot(self, a, pos, vel, seconds=3.0):
        """유닛을 pos 에 두고 vel(m/s)로 쏜 뒤 토크 0 으로 둔다. 모든 몸체 위치의 (최소, 최대)를 돌려준다."""
        d = a.data
        q, v = a._root_q[0], a._root_v[0]
        d.qpos[q:q + 3] = pos
        d.qvel[v:v + 3] = vel
        mujoco.mj_forward(a.model, d)
        lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
        for _ in range(int(seconds * CONTROL_HZ)):
            a.step(np.zeros((1, ACT_DIM)))
            xp = d.xpos[a._bodies[0]]
            lo, hi = np.minimum(lo, xp.min(0)), np.maximum(hi, xp.max(0))
        return lo, hi

    def test_벽의_위치와_크기가_정의와_같다(self):
        cfg = arena.ArenaConfig()
        a = arena.Arena(3, cfg, seed=0)
        x0, x1, y0, y1 = a.bounds
        self.assertEqual((x0, x1), (-cfg.start_margin, cfg.track_length + cfg.end_margin))
        self.assertEqual((y0, y1), (-3.0, 3.0))                     # 라인 3개 x 폭 2m = 6m
        for name, pos, half in arena.wall_boxes(3, cfg):
            g = a.model.geom(name)
            np.testing.assert_allclose(g.pos, pos, atol=1e-5, err_msg=name)
            np.testing.assert_allclose(g.size, half, atol=1e-5, err_msg=name)

    def test_벽은_바닥과_장애물과_같은_월드_충돌_그룹이다(self):
        a = arena.Arena(2, seed=0)
        for name in ("wall_left", "wall_right", "wall_back", "wall_front"):
            g = a.model.geom(name)
            self.assertEqual((int(g.contype[0]), int(g.conaffinity[0])), (unit.CONTYPE_WORLD, unit.CONAFFINITY_WORLD))

    def test_벽은_서_있는_유닛의_머리보다_높다(self):
        head_top = unit.STAND_HEIGHT + 0.56 + 0.09
        self.assertGreater(arena.ArenaConfig().wall_height, head_top + 0.3)

    def test_완주한_유닛이_달려_나갈_여유가_있다(self):
        cfg = arena.ArenaConfig()
        self.assertGreater(arena.arena_bounds(1, cfg)[1], cfg.track_length)
        self.assertLess(arena.arena_bounds(1, cfg)[0], 0.0)

    # 허용 침투 깊이(m). 접촉이 부드러워서 고속에서는 벽 안으로 조금 파고든다. 현실적인 속도(유닛은 1~3m/s)보다 훨씬 빠른 8m/s 에서
    # 2cm 안쪽, 극단인 15m/s 에서도 벽 두께(50cm)에 비해 훨씬 작은 10cm 안쪽이어야 한다 (측정: 15m/s 에서 약 2cm).
    PENETRATION = {8.0: 0.02, 15.0: 0.10}

    def test_옆벽을_향해_달려도_나가지_못한다(self):
        for speed, tol in self.PENETRATION.items():
            for sign in (+1, -1):
                with self.subTest(speed=speed, side=sign):
                    a = arena.Arena(1, seed=0)
                    _, _, y0, y1 = a.bounds
                    lo, hi = self.shoot(a, (10.0, 0.5 * sign, 0.85), (0.0, sign * speed, 0.0))
                    self.assertLessEqual(hi[1], y1 + tol)
                    self.assertGreaterEqual(lo[1], y0 - tol)

    def test_출발선_뒤로도_결승선_앞으로도_나가지_못한다(self):
        for speed, tol in self.PENETRATION.items():
            a = arena.Arena(1, seed=0)
            x0, x1, _, _ = a.bounds
            with self.subTest(speed=speed, wall="back"):
                lo, _ = self.shoot(a, (0.5, 0.0, 0.85), (-speed, 0.0, 0.0))
                self.assertGreaterEqual(lo[0], x0 - tol)
            a = arena.Arena(1, seed=0)
            with self.subTest(speed=speed, wall="front"):
                _, hi = self.shoot(a, (x1 - 0.5, 0.0, 0.85), (speed, 0.0, 0.0))
                self.assertLessEqual(hi[0], x1 + tol)

    def test_모서리로_달려도_나가지_못한다(self):
        a = arena.Arena(1, seed=0)
        x0, x1, y0, y1 = a.bounds
        lo, hi = self.shoot(a, (x1 - 0.6, y1 - 0.4, 0.85), (10.0, 10.0, 0.0))
        self.assertLessEqual(hi[0], x1 + 0.02)
        self.assertLessEqual(hi[1], y1 + 0.02)

    def test_여러_라인의_가장자리_유닛도_막힌다(self):
        a = arena.Arena(4, seed=0)
        d = a.data
        _, _, y0, y1 = a.bounds
        for i in range(4):                                  # 모든 유닛을 옆으로 세게 민다
            d.qvel[a._root_v[i] + 1] = 10.0
        mujoco.mj_forward(a.model, d)
        for _ in range(3 * CONTROL_HZ):
            a.step(np.zeros((4, ACT_DIM)))
        ys = d.xpos[a._bodies, 1]
        self.assertLessEqual(float(ys.max()), y1 + 0.02)


class WeatherTests(unittest.TestCase):
    def floor_friction(self, w):
        return float(arena.Arena(1, arena.ArenaConfig(weather=w), seed=0).model.geom("floor").friction[0])

    def test_비는_마찰이_낮다(self):
        self.assertEqual(self.floor_friction("clear"), 1.0)
        self.assertLess(self.floor_friction("rain"), self.floor_friction("clear"))

    def test_마찰은_바닥과_장애물에_같이_적용된다(self):
        a = arena.Arena(1, arena.ArenaConfig(weather="rain"), seed=0)
        self.assertEqual(float(a.model.geom("obs_0_0").friction[0]), arena.WEATHERS["rain"].friction)

    def test_유닛의_마찰은_바닥보다_작아서_날씨가_마찰을_정한다(self):
        a = arena.Arena(1, seed=0)
        foot = a.model.geom("u0_shin_l_g1")
        self.assertLess(float(foot.friction[0]), arena.WEATHERS["rain"].friction)

    def test_황사는_센서에_잡음을_넣고_맑음은_넣지_않는다(self):
        def sensor(w, seed=3):
            a = arena.Arena(1, arena.ArenaConfig(weather=w), seed=seed)
            a.data.qpos[a._root_q[0]] = a.obstacles[0].front - 5.0
            mujoco.mj_forward(a.model, a.data)
            return a.observe()[0, 34]
        self.assertAlmostEqual(float(sensor("clear")), 5.0, places=4)
        self.assertNotAlmostEqual(float(sensor("dust")), 5.0, places=2)
        self.assertEqual(sensor("dust"), sensor("dust"))          # 같은 시드는 같은 잡음

    def test_황사는_맞바람을_준다(self):
        a = arena.Arena(1, arena.ArenaConfig(weather="dust"), seed=0)
        a.step(np.zeros((1, ACT_DIM)))
        self.assertEqual(float(a.data.xfrc_applied[a._torso[0], 0]), arena.WEATHERS["dust"].wind_x)
        b = arena.Arena(1, arena.ArenaConfig(weather="clear"), seed=0)
        b.step(np.zeros((1, ACT_DIM)))
        self.assertEqual(float(b.data.xfrc_applied[b._torso[0], 0]), 0.0)


if __name__ == "__main__":
    unittest.main()
