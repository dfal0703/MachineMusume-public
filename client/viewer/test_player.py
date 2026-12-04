"""client/viewer/player.py 단위 테스트 (Qt 창 없이 Player 의 동작만). PySide6, wasmtime 이 없으면 건너뛴다.
실행: python -m unittest discover -s client/viewer"""
import importlib.util
import json
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = all(importlib.util.find_spec(m) is not None for m in ("PySide6", "wasmtime", "mujoco"))


@unittest.skipUnless(HAVE, "PySide6, wasmtime, mujoco 가 필요하다")
class PlayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from client.viewer.demo import demo_race
        from client.viewer.player import Player
        from sim.replay import Replay
        res, blob = demo_race(4, 2, "rain", duration=4.0)
        cls.meta = json.loads(json.dumps(res.to_dict()))     # JSON 을 거쳐도(리스트로 바뀌어도) 읽혀야 한다
        cls.replay = Replay.from_bytes(blob)
        cls.Player = Player

    def make(self):
        return self.Player(self.replay, self.meta)

    def test_처음_상태(self):
        p = self.make()
        self.assertEqual(p.time, 0.0)
        self.assertFalse(p.playing)
        self.assertAlmostEqual(p.duration, 4.0, places=2)
        self.assertEqual((p.bodiesPerUnit, p.bodyCount), (9, 4 * 9))
        self.assertEqual(len(p.positions), 36)
        self.assertEqual(len(p.rotations), 36)
        self.assertEqual(len(p.parts), 9)
        self.assertEqual(len(p.unitColors), 4)
        self.assertEqual(len(p.hud), 4)

    def test_날씨에_맞는_화면_값(self):
        p = self.make()
        self.assertEqual(p.weatherLabel, "비")
        from client.viewer import viewmath as vm
        self.assertEqual(p.skyColor, vm.LOOKS["rain"]["sky"])
        self.assertEqual(p.trackLength, 50.0 * vm.SCALE)

    def test_고정_장면에_벽이_있다(self):
        p = self.make()
        walls = [b for b in p.statics if b["opacity"] < 1.0]
        self.assertEqual(len(walls), 4)

    def test_Qt_값의_형식(self):
        from PySide6.QtGui import QQuaternion, QVector3D
        p = self.make()
        self.assertIsInstance(p.positions[0], QVector3D)
        self.assertIsInstance(p.rotations[0], QQuaternion)
        self.assertIsInstance(p.camPos, QVector3D)
        self.assertLess(p.camPitch, 0.0)                 # 내려다본다
        for r in p.hud:
            self.assertEqual(set(r), {"rank", "name", "text", "color", "dim"})

    def test_재생하면_시간이_흐르고_배속이_곱해진다(self):
        p = self.make()
        p.toggle()
        self.assertTrue(p.playing)
        p.tick(0.5)
        self.assertAlmostEqual(p.time, 0.5)
        p.setSpeed(2.0)
        p.tick(0.5)
        self.assertAlmostEqual(p.time, 1.5)
        self.assertEqual(p.speed, 2.0)

    def test_일시정지하면_흐르지_않는다(self):
        p = self.make()
        p.tick(1.0)
        self.assertEqual(p.time, 0.0)

    def test_끝에서_멈추고_다시_누르면_처음부터(self):
        p = self.make()
        p.toggle()
        p.tick(100.0)
        self.assertAlmostEqual(p.time, p.duration)
        self.assertFalse(p.playing)
        p.toggle()
        self.assertTrue(p.playing)
        self.assertEqual(p.time, 0.0)

    def test_탐색은_범위를_넘지_않는다(self):
        p = self.make()
        p.seek(2.0)
        self.assertAlmostEqual(p.time, 2.0)
        p.seek(-5.0)
        self.assertEqual(p.time, 0.0)
        p.seek(999.0)
        self.assertAlmostEqual(p.time, p.duration)

    def test_프레임_단위_이동은_멈추고_한_프레임씩(self):
        p = self.make()
        p.toggle()
        p.step(1)
        self.assertFalse(p.playing)
        self.assertAlmostEqual(p.time, 1.0 / self.replay.hz)
        p.step(-1)
        self.assertAlmostEqual(p.time, 0.0)
        p.step(-1)
        self.assertEqual(p.time, 0.0)                    # 처음 아래로 내려가지 않는다

    def test_순위판은_시간에_따라_갱신된다(self):
        p = self.make()
        before = [r["text"] for r in p.hud]
        p.seek(3.0)
        after = [r["text"] for r in p.hud]
        self.assertNotEqual(before, after)
        self.assertEqual([r["rank"] for r in p.hud], [1, 2, 3, 4])

    def test_카메라는_선두를_따라간다(self):
        p = self.make()
        x0 = p.camPos.x()
        p.seek(4.0)
        self.assertGreater(p.camPos.x(), x0)             # 선두가 앞으로 갔으므로 카메라도 앞으로

    def test_몸체_수가_다른_리플레이는_거부(self):
        import numpy as np
        from sim.replay import Replay
        frames = np.zeros((2, 1, 3, 7), dtype=np.float32)
        frames[..., 3] = 1.0
        with self.assertRaises(ValueError):
            self.Player(Replay.from_poses(frames, 25), self.meta)


if __name__ == "__main__":
    unittest.main()
