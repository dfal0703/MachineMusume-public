"""client/viewer/viewmath.py 단위 테스트 (Qt 없이). 실행: python -m unittest discover -s client/viewer"""
import math
import os
import sys
import unittest

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from client.viewer import viewmath as vm  # noqa: E402
from sim import arena, replay, unit  # noqa: E402


def random_quats(rng, n):
    q = rng.standard_normal((n, 4))
    return q / np.linalg.norm(q, axis=1, keepdims=True)


class CoordinateTests(unittest.TestCase):
    def test_위치_변환(self):
        np.testing.assert_allclose(vm.mj_to_qt((1, 2, 3)), (1, 3, -2))       # 위가 Y, 왼쪽(+Y)이 -Z
        np.testing.assert_allclose(vm.mj_to_qt([[0, 0, 1], [1, 0, 0]]), [[0, 1, 0], [1, 0, 0]])

    def test_위쪽은_위쪽으로_앞쪽은_앞쪽으로(self):
        self.assertEqual(vm.mj_to_qt((0, 0, 1)).tolist(), [0, 1, 0])        # MuJoCo 위(Z) -> Qt 위(Y)
        self.assertEqual(vm.mj_to_qt((1, 0, 0)).tolist(), [1, 0, 0])        # 달리는 방향(+X)은 그대로

    def test_기저_변환은_오른손_좌표계를_보존한다(self):
        """(x, y, z) -> (x, z, -y) 의 행렬식이 +1 이어야 거울상이 되지 않는다."""
        m = np.stack([vm.mj_to_qt(e) for e in np.eye(3)])
        self.assertAlmostEqual(float(np.linalg.det(m)), 1.0)

    def test_회전을_변환한_뒤_돌린_것과_돌린_뒤_변환한_것이_같다(self):
        """뷰어에서 가장 틀리기 쉬운 부분: q_qt 로 Qt 벡터를 돌린 결과가 MuJoCo 에서 돌린 뒤 변환한 결과와 같아야 한다."""
        rng = np.random.default_rng(0)
        for q in random_quats(rng, 50):
            for v in rng.standard_normal((5, 3)):
                want = vm.mj_to_qt(vm.quat_rotate(q, v))
                got = vm.quat_rotate(vm.quat_to_qt(q), vm.mj_to_qt(v))
                np.testing.assert_allclose(got, want, atol=1e-9)

    def test_항등_회전은_항등이다(self):
        np.testing.assert_allclose(vm.quat_to_qt(np.array([1.0, 0, 0, 0])), [1, 0, 0, 0], atol=1e-12)

    def test_z축_회전은_y축_회전이_된다(self):
        """MuJoCo 에서 위(Z)축 둘레로 90도(왼쪽으로 돌기) = Qt 에서 위(Y)축 둘레로 90도."""
        q = np.array([math.cos(math.pi / 4), 0, 0, math.sin(math.pi / 4)])
        qt = vm.quat_to_qt(q)
        np.testing.assert_allclose(qt, [math.cos(math.pi / 4), 0, math.sin(math.pi / 4), 0], atol=1e-12)
        np.testing.assert_allclose(vm.quat_rotate(qt, (1, 0, 0)), (0, 0, -1), atol=1e-12)   # 앞(+X)이 왼쪽(MuJoCo +Y = Qt -Z)으로

    def test_쿼터니언_곱과_켤레(self):
        rng = np.random.default_rng(1)
        a, b = random_quats(rng, 10), random_quats(rng, 10)
        np.testing.assert_allclose(vm.quat_mul(a, vm.quat_conj(a)), np.tile([1, 0, 0, 0], (10, 1)), atol=1e-12)
        np.testing.assert_allclose(np.linalg.norm(vm.quat_mul(a, b), axis=1), 1.0, atol=1e-12)

    def test_원기둥_회전(self):
        for d in ((0, 1, 0), (0, -1, 0), (1, 0, 0), (0, 0, 1), (1, 1, 1), (0.3, -0.7, 0.2)):
            q = vm.rotation_from_y(d)
            np.testing.assert_allclose(np.linalg.norm(q), 1.0, atol=1e-12)
            np.testing.assert_allclose(vm.quat_rotate(q, (0, 1, 0)), np.array(d) / np.linalg.norm(d), atol=1e-9, err_msg=str(d))
        np.testing.assert_allclose(vm.rotation_from_y((0, 0, 0)), [1, 0, 0, 0])      # 길이 0 은 항등


class PartsTests(unittest.TestCase):
    def test_몸체마다_도형이_있다(self):
        parts = vm.all_body_parts()
        self.assertEqual(len(parts), len(unit.BODIES))
        for b, ps in zip(unit.BODIES, parts):
            self.assertGreaterEqual(len(ps), len(b.geoms), b.name)

    def test_캡슐은_원기둥과_구_둘이다(self):
        thigh = vm.body_parts(unit.BODIES[1])           # thigh_l: 캡슐 하나
        self.assertEqual([p["src"] for p in thigh], ["#Cylinder", "#Sphere", "#Sphere"])

    def test_허벅지는_아래로_향하는_세로_원기둥이다(self):
        thigh = vm.body_parts(unit.BODIES[1])
        cyl = thigh[0]
        # MuJoCo 에서 (0,0,0) -> (0,0,-0.34): Qt 에서는 Y 축 위의 선분. 길이 0.34m = 34cm = 스케일 0.34
        self.assertAlmostEqual(cyl["sy"], 0.34, places=5)
        self.assertAlmostEqual(cyl["px"], 0.0, places=5)
        self.assertAlmostEqual(cyl["py"], -17.0, places=4)       # 중간점은 -17cm
        self.assertAlmostEqual(cyl["sx"], 2 * 0.06, places=5)    # 반지름 6cm -> 지름 12cm -> 스케일 0.12
        rot = np.array([cyl[k] for k in ("rw", "rx", "ry", "rz")])
        np.testing.assert_allclose(vm.quat_rotate(rot, (0, 1, 0)), (0, -1, 0), atol=1e-9)   # 축이 아래(-Y)

    def test_머리는_구이고_몸통_위에_있다(self):
        torso = vm.body_parts(unit.BODIES[0])
        heads = [p for p in torso if p["role"] == "head"]
        self.assertEqual(len(heads), 1)
        self.assertEqual(heads[0]["src"], "#Sphere")
        self.assertAlmostEqual(heads[0]["py"], 56.0, places=4)    # 몸통 원점에서 0.56m 위
        self.assertAlmostEqual(heads[0]["sx"], 2 * 0.09, places=5)

    def test_발은_상자이고_축이_바뀐다(self):
        shin = vm.body_parts(unit.BODIES[2])
        foot = [p for p in shin if p["role"] == "foot"]
        self.assertEqual(len(foot), 1)
        f = foot[0]
        hx, hy, hz = 0.14, 0.08, 0.02
        self.assertEqual(f["src"], "#Cube")
        self.assertAlmostEqual(f["sx"], 2 * hx, places=5)          # 앞뒤 길이(X)
        self.assertAlmostEqual(f["sy"], 2 * hz, places=5)          # 높이(Qt Y) = MuJoCo Z
        self.assertAlmostEqual(f["sz"], 2 * hy, places=5)          # 폭(Qt Z) = MuJoCo Y
        self.assertAlmostEqual(f["py"], -42.0, places=4)

    def test_모든_도형의_크기는_양수(self):
        for ps in vm.all_body_parts():
            for p in ps:
                self.assertGreater(min(p["sx"], p["sy"], p["sz"]), 0)
                self.assertTrue(p["src"] in ("#Cylinder", "#Sphere", "#Cube"))
                self.assertAlmostEqual(sum(p[k] ** 2 for k in ("rw", "rx", "ry", "rz")), 1.0, places=6)


class PlaybackTests(unittest.TestCase):
    def make_replay(self, frames=11, hz=10, n=2, b=3):
        f = np.zeros((frames, n, b, 7), dtype=np.float32)
        f[..., 3] = 1.0                                                   # 항등 쿼터니언
        f[:, 0, 0, 0] = np.arange(frames) * 1.0                           # 유닛 0, 몸체 0 이 프레임마다 1m 씩 앞으로
        return replay.Replay.from_poses(f, hz)

    def test_프레임_위치는_그대로(self):
        r = self.make_replay()
        p, q = vm.interpolate(r, 0.3)                                      # hz=10 이므로 3번째 프레임
        self.assertAlmostEqual(float(p[0, 0, 0]), 3.0, places=5)

    def test_프레임_사이는_선형_보간(self):
        r = self.make_replay()
        p, _ = vm.interpolate(r, 0.35)
        self.assertAlmostEqual(float(p[0, 0, 0]), 3.5, places=4)

    def test_범위_밖은_양끝에_붙는다(self):
        r = self.make_replay()
        self.assertAlmostEqual(float(vm.interpolate(r, -5.0)[0][0, 0, 0]), 0.0, places=5)
        self.assertAlmostEqual(float(vm.interpolate(r, 99.0)[0][0, 0, 0]), 10.0, places=5)
        self.assertAlmostEqual(vm.duration(r), 1.0)

    def test_반대_부호_쿼터니언도_짧은_쪽으로_보간한다(self):
        f = np.zeros((2, 1, 1, 7), dtype=np.float32)
        f[0, 0, 0, 3:] = [1, 0, 0, 0]
        f[1, 0, 0, 3:] = [-1, 0, 0, 0]          # 같은 회전의 반대 부호
        r = replay.Replay.from_poses(f, 1)
        _, q = vm.interpolate(r, 0.5)
        np.testing.assert_allclose(np.abs(q[0, 0]), [1, 0, 0, 0], atol=1e-3)   # 0 쿼터니언으로 뭉개지면 안 된다
        self.assertAlmostEqual(float(np.linalg.norm(q[0, 0])), 1.0, places=5)

    def test_화면용_자세의_모양과_단위(self):
        r = self.make_replay()
        p, q = vm.to_qt_poses(*vm.interpolate(r, 0.3))
        self.assertEqual((p.shape, q.shape), ((6, 3), (6, 4)))
        self.assertAlmostEqual(float(p[0, 0]), 300.0, places=3)             # 3m -> 300cm, 달리는 방향은 +X 그대로


class CameraTests(unittest.TestCase):
    def test_선두_뒤에서_앞을_본다(self):
        pos, pitch, yaw = vm.camera_for(20.0, 10, 2.0)
        self.assertLess(pos[0], 20.0 * vm.SCALE)            # 선두보다 뒤
        self.assertGreater(pos[1], 0.0)                       # 위에 있다
        self.assertEqual(pos[2], 0.0)
        self.assertLess(pitch, 0.0)                           # 아래로 내려다본다
        self.assertEqual(yaw, -90.0)                          # +X 방향

    def test_유닛이_많으면_더_멀고_높다(self):
        a, _, _ = vm.camera_for(0.0, 1, 2.0)
        b, _, _ = vm.camera_for(0.0, 10, 2.0)
        self.assertLess(b[0], a[0])
        self.assertGreater(b[1], a[1])


class RankingTests(unittest.TestCase):
    def unit_dict(self, name, finished=False, finish_time=-1.0, dq="", dq_time=-1.0):
        return {"name": name, "finished": finished, "finish_time": finish_time, "dq": dq, "dq_time": dq_time}

    def test_멀리_간_순(self):
        rows = vm.ranking([10.0, 30.0, 20.0], [self.unit_dict(n) for n in "abc"], 5.0, 50.0)
        self.assertEqual([r["name"] for r in rows], ["b", "c", "a"])
        self.assertEqual([r["rank"] for r in rows], [1, 2, 3])

    def test_완주는_시각이_지나야_완주로_보인다(self):
        units = [self.unit_dict("a", True, 12.0), self.unit_dict("b")]
        before = vm.ranking([40.0, 45.0], units, 11.0, 50.0)
        after = vm.ranking([50.0, 45.0], units, 13.0, 50.0)
        self.assertFalse(before[0]["finished"])
        self.assertTrue(after[0]["finished"])
        self.assertEqual(after[0]["name"], "a")

    def test_실격은_시각이_지나야_맨_뒤로_간다(self):
        units = [self.unit_dict("a", dq="out_of_fuel", dq_time=3.0), self.unit_dict("b")]
        early = vm.ranking([99.0, 1.0], units, 2.0, 50.0)
        late = vm.ranking([99.0, 1.0], units, 4.0, 50.0)
        self.assertEqual(early[0]["name"], "a")
        self.assertFalse(early[0]["dq"])
        self.assertEqual(late[-1]["name"], "a")
        self.assertTrue(late[-1]["dq"])

    def test_이름이_없으면_라인_번호로_부른다(self):
        rows = vm.ranking([1.0], [self.unit_dict("")], 1.0, 50.0)
        self.assertEqual(rows[0]["name"], "라인 1")


class StaticSceneTests(unittest.TestCase):
    def test_고정_장면(self):
        cfg = arena.ArenaConfig()
        obstacles = arena.make_obstacles(1, cfg)
        n = 4
        boxes = vm.static_boxes(cfg, n, obstacles, lambda i: arena.lane_center(i, n, cfg))
        obs_boxes = [b for b in boxes if b["color"] == "#e8742a"]
        self.assertEqual(len(obs_boxes), n * len(obstacles))             # 모든 라인에 같은 장애물
        for b in boxes:
            self.assertGreater(min(b["sx"], b["sy"], b["sz"]), 0)
        # 첫 장애물의 중심 x(cm)
        self.assertAlmostEqual(obs_boxes[0]["x"], obstacles[0].x * 100, places=3)
        # 장애물의 높이(Qt Y 크기)와 놓인 높이
        self.assertAlmostEqual(obs_boxes[0]["sy"] * 100, obstacles[0].height * 100, places=3)
        self.assertAlmostEqual(obs_boxes[0]["y"], obstacles[0].height * 100 / 2, places=3)

    def test_경기장_벽이_들어_있고_물리_모델과_같은_크기다(self):
        cfg = arena.ArenaConfig()
        n = 3
        boxes = vm.static_boxes(cfg, n, (), lambda i: arena.lane_center(i, n, cfg))
        walls = [b for b in boxes if b["color"] == vm.WALL_COLOR]
        self.assertEqual(len(walls), 4)
        for b in walls:
            self.assertEqual(b["opacity"], vm.WALL_OPACITY)                  # 반투명
        for b in boxes:
            if b["color"] != vm.WALL_COLOR:
                self.assertEqual(b["opacity"], 1.0)                          # 나머지는 불투명
        # 물리 모델의 벽(sim.arena.wall_boxes)과 중심과 크기가 같다. 화면은 cm, Qt 축이 (x, z, y)다.
        for (_name, c, half), b in zip(arena.wall_boxes(n, cfg), walls):
            self.assertAlmostEqual(b["x"], c[0] * 100, places=3)
            self.assertAlmostEqual(b["y"], c[2] * 100, places=3)             # 높이
            self.assertAlmostEqual(b["z"], -c[1] * 100, places=3)            # MuJoCo +Y 는 Qt -Z
            self.assertAlmostEqual(b["sx"] * 100, 2 * half[0] * 100, places=3)
            self.assertAlmostEqual(b["sy"] * 100, 2 * half[2] * 100, places=3)
            self.assertAlmostEqual(b["sz"] * 100, 2 * half[1] * 100, places=3)

    def test_라인_경계선은_유닛_수_더하기_하나(self):
        cfg = arena.ArenaConfig()
        n = 3
        boxes = vm.static_boxes(cfg, n, (), lambda i: arena.lane_center(i, n, cfg))
        lines = [b for b in boxes if b["color"] == "#f2f2f2"]
        self.assertEqual(len(lines), n + 1)
        zs = sorted(b["z"] for b in lines)
        np.testing.assert_allclose(np.diff(zs), cfg.lane_width * 100, atol=1e-3)


class LooksTests(unittest.TestCase):
    def test_모든_날씨에_화면_값이_있다(self):
        for w in arena.WEATHERS:
            self.assertIn(w, vm.LOOKS)
            self.assertLess(vm.LOOKS[w]["fog_near"], vm.LOOKS[w]["fog_far"])

    def test_유닛_색은_구분되고_되풀이된다(self):
        self.assertEqual(len({vm.unit_color(i) for i in range(10)}), 10)
        self.assertEqual(vm.unit_color(0), vm.unit_color(10))


if __name__ == "__main__":
    unittest.main()
