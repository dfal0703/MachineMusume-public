"""훈련 보기(뷰어의 --live)가 훈련장이 내놓은 판을 읽어 그리는지. PySide6, wasmtime, mujoco 가 없으면 건너뛴다.
실행: python -m unittest discover -s client/viewer"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = all(importlib.util.find_spec(m) is not None for m in ("PySide6", "wasmtime", "mujoco", "numpy"))


@unittest.skipUnless(HAVE, "PySide6, wasmtime, mujoco 가 필요하다")
class LiveViewTests(unittest.TestCase):
    def setUp(self):
        from client.training import ModelStore, TrainingGround
        from client.training.test_store import mlp
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ModelStore(os.path.join(self.tmp.name, "models"))
        self.model = self.store.create("훈련 중인 모델", bundle=mlp(1))
        self.ground = TrainingGround(self.store, [self.model.id], bots=("stander", "lurcher"), duration=3.0)
        self.folder = self.ground.show(launch=False)
        self.addCleanup(self.ground.close)

    def test_Player_가_내놓은_판을_읽는다(self):
        from client.viewer import livefeed
        from client.viewer.player import Player
        from sim.replay import Replay
        self.ground.play(seed=2)
        _, blob, meta, _ = livefeed.latest(self.folder)
        player = Player(Replay.from_bytes(blob), meta)
        self.assertEqual((player.bodiesPerUnit, player.bodyCount), (9, 3 * 9))
        self.assertAlmostEqual(player.duration, 3.0, places=1)
        self.assertEqual({r["name"] for r in player.hud}, {"훈련 중인 모델", "꼿꼿이", "쏠림이"})
        player.seek(1.5)
        self.assertEqual(len(player.positions), 27)

    def run_viewer(self, *extra):
        """뷰어를 --live 와 --screenshot 으로 띄운다 (첫 판이 오면 장면을 저장하고 끝난다)."""
        out = os.path.join(self.tmp.name, "live.png")
        proc = subprocess.Popen([sys.executable, "-E", "-s", "-B", "-m", "client.viewer", "--live", self.folder, "--screenshot", out, "--at", "1.5",
                                 "--size", "640x360", "--live-timeout", "40", *extra], cwd=_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace")
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return proc, out

    def test_뷰어가_훈련장이_내놓은_판을_그린다(self):
        """실제 뷰어 프로세스: 폴더를 살피다가 판이 오면 그 장면을 그린다 (처음에는 기다리는 화면)."""
        proc, out = self.run_viewer()
        time.sleep(2.0)
        self.assertIsNone(proc.poll(), "판이 오기 전에는 기다린다")
        self.ground.play(seed=3)                                       # 판을 내놓는다
        stdout, stderr = proc.communicate(timeout=90)
        self.assertEqual(proc.returncode, 0, stderr[-400:])                 # (자식의 출력 인코딩은 -E 때문에 환경마다 달라서 글은 비교하지 않는다)
        self.assertTrue(os.path.getsize(out) > 5000)
        from PySide6.QtGui import QImage
        img = QImage(out)
        self.assertEqual((img.width(), img.height()), (640, 360))
        # 하늘과 땅이 그려졌다: 위쪽은 하늘색 계열(파랑이 빨강보다 큼), 아래쪽은 초록 계열
        top, bottom = img.pixelColor(320, 20), img.pixelColor(320, 250)
        self.assertGreater(top.blue(), top.red(), "하늘")
        self.assertGreater(bottom.green(), bottom.blue(), "땅")

    def test_판이_오지_않으면_시간_초과로_끝난다(self):
        proc, out = self.run_viewer()
        proc.kill()
        proc.wait()
        # 짧은 시간 초과로 다시 띄운다
        proc = subprocess.Popen([sys.executable, "-E", "-s", "-B", "-m", "client.viewer", "--live", self.folder, "--screenshot", out,
                                 "--live-timeout", "3", "--size", "320x180"], cwd=_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace")
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(os.path.exists(out))

    def test_이미_내놓은_판이_있으면_바로_그린다(self):
        self.ground.play(seed=4)
        proc, out = self.run_viewer()
        stdout, stderr = proc.communicate(timeout=90)
        self.assertEqual(proc.returncode, 0, stderr[-400:])
        self.assertTrue(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
