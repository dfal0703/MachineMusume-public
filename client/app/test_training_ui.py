"""모델 만들기 안내 탭, 모델 가져오기(끌어다 놓기 포함), 훈련장 탭(실행기 관리)의 시험. 실행: python -m unittest discover -s client/app -t .
(설치된 runtime 의 파이썬이 아니라 numpy, wasmtime, mujoco, PySide6 가 있는 파이썬으로 돌린다. 없으면 해당 시험을 건너뛴다.)"""
import importlib.util
import os
import queue
import sys
import tempfile
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE_QT = importlib.util.find_spec("PySide6") is not None
HAVE_SIM = all(importlib.util.find_spec(m) is not None for m in ("numpy", "wasmtime", "mujoco"))


def mmb(name, seed=1):
    import numpy as np
    from sdk import bundle
    rng = np.random.default_rng(seed)
    w0, w1 = rng.standard_normal((8, 38)) * 0.1, rng.standard_normal((10, 8)) * 0.1
    return bundle.pack_mlp([(w0, np.zeros(8), "tanh"), (w1, np.zeros(10), "tanh")], name=name)


class FakeConnection:
    def __init__(self, settings):
        self.events, self.pending_outgoing = queue.Queue(), 0

    def send(self, msg):
        return True

    def start(self, user_id, password):
        pass

    def stop(self, wait=0.0):
        pass


@unittest.skipUnless(HAVE_QT and HAVE_SIM, "PySide6, numpy, wasmtime, mujoco 가 필요하다")
class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

    def setUp(self):
        from client.app.controller import AppController
        from client.net.session import Session
        from client.training import ModelStore
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ModelStore(os.path.join(self.tmp.name, "models"))
        session = Session(path=os.path.join(self.tmp.name, "client.json"), connection_factory=FakeConnection)
        self.ctl = AppController(session, self.store, training_args=("--no-show", "--no-pace"))
        self.addCleanup(self.ctl.shutdown)

    def write(self, name, data):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def notice(self):
        return self.ctl.lobby["notice"]

    def test_화면_머리글의_로고_파일이_있다(self):
        url = self.ctl.logoUrl
        self.assertTrue(url.startswith("file:") and url.endswith("app_run.png"), url)
        from PySide6.QtCore import QUrl
        self.assertTrue(os.path.isfile(QUrl(url).toLocalFile()))

    # ---------- 안내 ----------

    def test_안내의_명령어는_프로그램_폴더_기준으로_짧게_적힌다(self):
        from client.app.controller import guide_info
        app_dir = os.path.join(self.tmp.name, "app")
        g = guide_info(app_dir, os.path.join(app_dir, "runtime", "python.exe"), os.path.join(self.tmp.name, "models"))
        self.assertTrue(g["commands"]["pack"].startswith(os.path.join("runtime", "python.exe") + " -E -s -B -m sdk pack-npz"), g["commands"]["pack"])
        self.assertIn("client.training import model.mmb", g["commands"]["import"])
        outside = guide_info(app_dir, os.path.join(self.tmp.name, "other", "python.exe"), self.tmp.name)
        self.assertTrue(outside["commands"]["check"].startswith('"'), "폴더 밖의 파이썬은 전체 경로를 따옴표로")

    # ---------- 모델 가져오기 ----------

    def test_모델_파일을_가져오면_목록에_나타나고_알린다(self):
        path = self.write("a.mmb", mmb("내모델"))
        self.ctl.importModelFiles([path])
        self.assertEqual([m["name"] for m in self.ctl.lobby["localModels"]], ["내모델"])
        self.assertEqual(self.notice()["kind"], "info")
        self.assertIn("1개를 가져왔습니다", self.notice()["text"])

    def test_끌어다_놓은_file_주소도_받는다(self):
        from PySide6.QtCore import QUrl
        path = self.write("b.mmb", mmb("끌어온모델"))
        self.ctl.importModelFiles([QUrl.fromLocalFile(path).toString()])
        self.assertEqual([m["name"] for m in self.ctl.lobby["localModels"]], ["끌어온모델"])

    def test_여러_개를_놓으면_되는_것은_가져오고_안_되는_것은_이유를_알린다(self):
        good = self.write("good.mmb", mmb("좋은모델"))
        broken = self.write("broken.mmb", b"not a bundle")
        text = self.write("memo.txt", b"hello")
        os.makedirs(os.path.join(self.tmp.name, "folder.mmb"))
        self.ctl.importModelFiles([good, broken, text, os.path.join(self.tmp.name, "folder.mmb")])
        self.assertEqual([m["name"] for m in self.ctl.lobby["localModels"]], ["좋은모델"])
        n = self.notice()
        self.assertEqual(n["kind"], "error")
        for part in ("1개를 가져왔습니다", "broken.mmb", "memo.txt: 모델 파일(.mmb)이 아닙니다", "folder.mmb: 폴더입니다"):
            self.assertIn(part, n["text"])

    # ---------- 훈련장 인자 ----------

    def test_훈련장_선택을_실행기_인자로_바꾼다(self):
        from client.training.store import StoreError
        flow = self.ctl.flow
        m = self.store.create("달릴모델", bundle=mmb("달릴모델"))
        empty = self.store.create("빈모델")
        limits, bots, weathers = {"duration": [5, 60]}, ["stander", "lurcher"], ["clear", "rain"]
        argv = flow.training_argv({"mode": "play", "models": [m.id], "bots": ["stander"], "weather": "rain", "duration": 20, "episodes": 3}, bots, weathers, limits, ("--no-show",))
        self.assertEqual(argv[argv.index("play"):], ["play", "--models", m.id, "--bots", "stander", "--weather", "rain", "--duration", "20", "--episodes", "3"])
        self.assertEqual(argv[:3], ["--root", self.store.root, "--no-show"])
        ex = flow.training_argv({"mode": "example", "iterations": 10, "duration": 8}, bots, weathers, limits)
        self.assertEqual(ex[-5:], ["example", "--iterations", "10", "--duration", "8"])
        for bad, text in (({"mode": "play", "models": [], "duration": 20}, "하나 이상"),
                          ({"mode": "play", "models": [empty.id], "duration": 20}, "모델 파일이 없어서"),
                          ({"mode": "play", "models": [m.id, "m2", "m3", "m4"], "duration": 20}, "3개까지"),
                          ({"mode": "play", "models": [m.id], "duration": 99}, "제한 시간"),
                          ({"mode": "play", "models": [m.id], "duration": 20, "bots": ["nope"]}, "알 수 없는 봇"),
                          ({"mode": "play", "models": [m.id], "duration": 20, "weather": "hail"}, "알 수 없는 날씨"),
                          ({"mode": "play", "models": ["m99"], "duration": 20}, None),
                          ({"mode": "example", "iterations": 0, "duration": 8}, "학습 횟수")):
            with self.subTest(bad=bad):
                with self.assertRaises(StoreError) as cm:
                    flow.training_argv(bad, bots, weathers, limits)
                if text:
                    self.assertIn(text, cm.exception.message)

    # ---------- 훈련장 실행 ----------

    def wait_state(self, states, seconds=90):
        end = time.time() + seconds
        while time.time() < end:
            self.ctl._poll()
            if self.ctl.training["state"] in states:
                return self.ctl.training
            time.sleep(0.05)
        self.fail(f"상태가 {states} 가 되지 않았다: {self.ctl.training}")

    def test_훈련장을_시작하면_판마다_상황이_오고_끝나면_세대가_올라_있다(self):
        m = self.store.create("달릴모델", bundle=mmb("달릴모델"))
        self.ctl.startTraining({"mode": "play", "models": [m.id], "bots": ["stander"], "weather": "clear", "duration": 5, "episodes": 2})
        view = self.wait_state(("ended", "failed"))
        self.assertEqual(view["state"], "ended", view)
        self.assertEqual((view["count"], len(view["episodes"])), (2, 2))
        self.assertEqual(view["episodes"][0]["n"], 2, "최근 판이 먼저")
        self.assertEqual(self.store.get(m.id).generation, 2)
        self.assertEqual(self.ctl.lobby["localModels"][0]["generation"], 2, "목록도 다시 읽는다")

    def test_이유가_있는_시작은_알림으로_막는다(self):
        empty = self.store.create("빈모델")
        self.ctl.startTraining({"mode": "play", "models": [empty.id], "bots": [], "weather": "clear", "duration": 5, "episodes": 1})
        self.assertEqual(self.ctl.training["state"], "idle")
        self.assertEqual(self.notice()["kind"], "error")

    def test_돌고_있을_때_멈춘다(self):
        m = self.store.create("달릴모델", bundle=mmb("달릴모델"))
        self.ctl.startTraining({"mode": "play", "models": [m.id], "bots": [], "weather": "clear", "duration": 5, "episodes": 0})
        self.wait_state(("running",))
        self.ctl.startTraining({"mode": "play", "models": [m.id], "bots": [], "weather": "clear", "duration": 5, "episodes": 1})
        self.assertIn("이미 훈련장이 돌고 있습니다", self.notice()["text"])          # 동시에 둘은 안 된다
        self.ctl.stopTraining()
        view = self.wait_state(("ended", "failed"))
        self.assertEqual(view["state"], "ended", view)

    def test_예제_학습기는_새_모델을_만든다(self):
        self.ctl.startTraining({"mode": "example", "iterations": 5, "duration": 5})
        view = self.wait_state(("ended", "failed"))
        self.assertEqual(view["state"], "ended", view)
        self.assertEqual(view["learn"]["total"], 5)
        self.assertEqual(view["result"]["generation"], 5)
        self.assertEqual([m["id"] for m in self.ctl.lobby["localModels"]], [view["result"]["id"]])

    def test_이어서_학습을_시작하면_같은_모델의_세대가_이어진다(self):
        m = self.store.create("이어갈모델", bundle=mmb("이어갈모델"))          # 세대 0 에서 시작
        self.ctl.startTraining({"mode": "example", "model": m.id, "iterations": 3, "duration": 5})
        view = self.wait_state(("ended", "failed"))
        self.assertEqual(view["state"], "ended", view)
        self.assertEqual((view["resume"]["id"], view["resume"]["generation"]), (m.id, 0))
        self.assertEqual((view["result"]["id"], view["result"]["generation"]), (m.id, 3), "새 모델이 아니라 같은 모델이고 세대는 0 + 3")
        self.assertEqual([x["id"] for x in self.ctl.lobby["localModels"]], [m.id])
        self.assertEqual(self.ctl.lobby["localModels"][0]["generation"], 3)

    def test_이어서_학습_인자의_검사(self):
        from client.training.store import StoreError
        from sdk import bundle
        flow = self.ctl.flow
        limits, bots, weathers = {"duration": [5, 60]}, [], ["clear"]
        ok = self.store.create("됨", bundle=mmb("됨"))
        argv = flow.training_argv({"mode": "example", "model": ok.id, "iterations": 5, "duration": 10}, bots, weathers, limits)
        self.assertEqual(argv[-2:], ["--model", ok.id])
        self.assertNotIn("--model", flow.training_argv({"mode": "example", "model": "", "iterations": 5, "duration": 10}, bots, weathers, limits), "빈 값은 새 모델")
        empty = self.store.create("번들 없음")
        direct = self.store.create("직접 컴파일", bundle=bundle.write_bundle({"kind": "wasm", "abi": 1, "interface": 1, "name": "직접", "obs_dim": 38, "act_dim": 10},
                                                                       bundle.core_wasm() + b"\0", b""))
        for bad, text in ((empty.id, "모델 파일이 없어서"), (direct.id, "이어서 학습할 수 없습니다"), ("m99", None)):
            with self.subTest(model=bad):
                with self.assertRaises(StoreError) as cm:
                    flow.training_argv({"mode": "example", "model": bad, "iterations": 5, "duration": 10}, bots, weathers, limits)
                if text:
                    self.assertIn(text, cm.exception.message)

    def test_예제_학습기_코드의_경로_정보와_내용을_볼_수_있다(self):
        info = self.ctl.exampleInfo
        self.assertTrue(os.path.isfile(info["path"]) and info["path"].endswith(os.path.join("client", "training", "example_learner.py")), info)
        self.assertEqual(info["folder"], os.path.dirname(info["path"]))
        self.assertIsInstance(info["managed"], bool)
        source = self.ctl.exampleSource()
        self.assertIn("def learn(", source)
        self.assertIn("model_id", source, "이어서 학습하는 코드가 들어 있다")
        from unittest import mock
        with mock.patch("client.app.controller.QDesktopServices") as ds:
            ds.openUrl.return_value = True
            self.ctl.openExampleFolder()
        self.assertTrue(ds.openUrl.call_args[0][0].toLocalFile().replace("/", os.sep).endswith(os.path.join("client", "training")))

    # ---------- 실행기 관리 (가짜 실행기) ----------

    def run_fake(self, script, grace=20.0):
        from client.app.trainrun import TrainingRun
        run = TrainingRun([], command=[sys.executable, "-c", script], grace=grace)
        self.addCleanup(run.close)
        end = time.time() + 30
        while time.time() < end and run.state in ("starting", "running", "finished", "stopping"):
            run.poll()
            time.sleep(0.05)
        return run

    def test_실행기가_알리지_않고_죽으면_실패로_보인다(self):
        run = self.run_fake("import sys; sys.stderr.write('boom'); sys.exit(3)")
        self.assertEqual(run.state, "failed")
        self.assertIn("boom", run.message)

    def test_실행기의_오류_사건은_이유와_함께_실패다(self):
        run = self.run_fake("import json; print(json.dumps({'type': 'error', 'message': '이유'})); import sys; sys.exit(1)")
        self.assertEqual((run.state, run.message), ("failed", "이유"))

    def test_멈추라고_해도_안_끝나면_강제로_끝낸다(self):
        from client.app.trainrun import TrainingRun
        run = TrainingRun([], command=[sys.executable, "-c", "import json,time; print(json.dumps({'type':'start','mode':'play','models':[],'bots':[]}), flush=True); time.sleep(60)"], grace=0.5)
        self.addCleanup(run.close)
        end = time.time() + 20
        while run.state == "starting" and time.time() < end:
            run.poll()
            time.sleep(0.05)
        self.assertEqual(run.state, "running")
        run.stop()
        self.assertEqual(run.state, "stopping")
        while run.active and time.time() < end:
            run.poll()
            time.sleep(0.05)
        self.assertEqual(run.state, "ended")

    # ---------- 끌어다 놓기 (QML 의 DropArea) ----------

    def test_창에_모델_파일을_끌어다_놓으면_가져온다(self):
        from PySide6.QtCore import QCoreApplication, QMimeData, QPoint, QPointF, Qt, QUrl
        from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
        from PySide6.QtQuick import QQuickView
        from PySide6.QtTest import QTest
        app_dir = os.path.join(_ROOT, "client", "app")
        wrapper = self.write("Drop.qml", f'import QtQuick\nimport "{QUrl.fromLocalFile(app_dir).toString()}"\nLobbyPage {{ width: 900; height: 700 }}\n'.encode("utf-8"))
        view = QQuickView()
        view.engine().rootContext().setContextProperty("app", self.ctl)
        view.setSource(QUrl.fromLocalFile(wrapper))
        self.assertEqual(view.status(), QQuickView.Ready, [e.toString() for e in view.errors()])
        view.resize(900, 700)
        view.show()
        self.addCleanup(view.close)
        QTest.qWait(100)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(self.write("drop.mmb", mmb("놓은모델")))])
        pos = QPoint(450, 350)
        QCoreApplication.sendEvent(view, QDragEnterEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier))
        QCoreApplication.sendEvent(view, QDragMoveEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier))
        QCoreApplication.sendEvent(view, QDropEvent(QPointF(pos), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier))
        QTest.qWait(100)
        self.assertEqual([m["name"] for m in self.ctl.lobby["localModels"]], ["놓은모델"])
        self.assertIn("1개를 가져왔습니다", self.notice()["text"])


if __name__ == "__main__":
    unittest.main()
