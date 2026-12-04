"""client/app (AppController 와 Main.qml) 시험. PySide6 가 없으면 건너뛴다. 창을 띄우지 않는다(offscreen).
실행: python -m unittest discover -s client/app -t ."""
import importlib.util
import os
import queue
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = importlib.util.find_spec("PySide6") is not None
PW = "correct horse battery"


def walk_items(item):
    """화면 트리의 모든 항목. 반복기(Repeater)가 만든 항목은 findChild 로 찾을 수 없어서 트리를 걷는다."""
    for c in item.childItems():
        yield c
        yield from walk_items(c)


class FakeConnection:
    instances = []

    def __init__(self, settings):
        self.settings, self.events, self.started, self.stopped = settings, queue.Queue(), None, False
        self.sent, self.pending_outgoing = [], 0
        FakeConnection.instances.append(self)

    def send(self, msg):
        self.sent.append(msg)
        return True

    def start(self, user_id, password):
        self.started = (user_id, password)

    def stop(self, wait=0.0):
        self.stopped = True

    def push(self, kind, **data):
        from client.net.connection import Event
        self.events.put(Event(kind, data))


@unittest.skipUnless(HAVE, "PySide6 가 필요하다")
class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")     # 창을 띄우지 않는다 (글꼴이 없어 글자는 네모로 나오지만 구조는 시험할 수 있다)
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

    def setUp(self):
        from client.app.controller import AppController
        from client.net.session import Session
        FakeConnection.instances = []
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from client.training import ModelStore
        self.session = Session(path=os.path.join(self.tmp.name, "client.json"), connection_factory=FakeConnection)
        self.ctl = AppController(self.session, ModelStore(os.path.join(self.tmp.name, "models")))
        self.addCleanup(self.ctl.shutdown)

    def test_처음_상태(self):
        c = self.ctl
        self.assertEqual((c.state, c.busy, c.online, c.message, c.userId, c.latencyMs, c.retryRemaining), ("offline", False, False, "", "", -1, 0))
        self.assertEqual((c.serverAddress, c.lastId), ("", ""))
        self.assertEqual(len(c.fingerprint), 64)
        self.assertEqual(c.defaultFingerprint, c.fingerprint)
        self.assertEqual(c.problems, "")

    def test_저장된_서버의_지문은_화면으로_넘기지_않는다(self):
        """서버가 정해져 있으면(주소를 가리는 것과 같은 기준) 지문도 QML 로 넘기지 않는다. 비워서 로그인하면 저장된 지문을 쓴다."""
        from dataclasses import replace
        fp = "ab" * 32
        s = self.session
        s.config = replace(s.config, server=replace(s.config.server, host="game.example.com", fingerprint=fp))
        self.ctl.changed.emit()
        self.assertTrue(self.ctl.fingerprintHidden)
        self.assertEqual(self.ctl.fingerprint, "")
        self.assertNotIn(fp, repr([self.ctl.serverAddress, self.ctl.fingerprint, self.ctl.problems]))

    def test_서버가_정해지지_않았으면_지문을_보여_준다(self):
        self.assertFalse(self.ctl.fingerprintHidden)
        self.assertEqual(self.ctl.fingerprint, self.ctl.defaultFingerprint)

    def test_입력이_틀리면_False_와_이유(self):
        changes = []
        self.ctl.changed.connect(lambda: changes.append(1))
        self.assertFalse(self.ctl.login("", "alice_1", PW, ""))
        self.assertIn("주소", self.ctl.message)
        self.assertEqual(self.ctl.messageKind, "error")
        self.assertTrue(changes, "화면이 다시 그려지도록 changed 를 낸다")
        self.assertEqual(FakeConnection.instances, [])

    def test_로그인_흐름(self):
        c = self.ctl
        self.assertTrue(c.login("127.0.0.1:9", "Alice_1", PW, ""))
        self.assertEqual((c.state, c.busy, c.online), ("connecting", True, False))
        conn = FakeConnection.instances[0]
        conn.push("login_ok", id="alice_1", created=True, reconnected=False, ping_interval=15.0)
        conn.push("pong", latency=0.031)
        c._poll()
        self.assertEqual((c.state, c.busy, c.online, c.userId, c.latencyMs), ("online", False, True, "alice_1", 31))
        self.assertIn("새 계정", c.message)
        self.assertEqual((c.serverAddress, c.lastId), ("127.0.0.1:9", "alice_1"))
        c.logout()
        self.assertTrue(conn.stopped)
        self.assertEqual((c.state, c.online, c.userId), ("offline", False, ""))

    def test_끊김과_카운트다운(self):
        c = self.ctl
        c.login("127.0.0.1:9", "alice_1", PW, "")
        conn = FakeConnection.instances[0]
        conn.push("login_ok", id="alice_1", created=False, reconnected=False, ping_interval=15.0)
        conn.push("lost", code="connection_closed", message="", data={}, retry_in=30.0)
        c._poll()
        self.assertEqual((c.state, c.online, c.busy), ("reconnecting", True, True))
        self.assertTrue(1 <= c.retryRemaining <= 30)

    def test_poll_은_바뀐_게_있을_때만_changed_를_낸다(self):
        changes = []
        self.ctl.changed.connect(lambda: changes.append(1))
        self.ctl._poll()
        self.assertEqual(changes, [])
        self.ctl.login("127.0.0.1:9", "alice_1", PW, "")
        n = len(changes)
        FakeConnection.instances[0].push("failed", code="wrong_password", message="", data={}, phase="login")
        self.ctl._poll()
        self.assertEqual(len(changes), n + 1)

    def test_shutdown_은_연결을_끊는다(self):
        self.ctl.login("127.0.0.1:9", "alice_1", PW, "")
        self.ctl.shutdown()
        self.assertTrue(FakeConnection.instances[0].stopped)


@unittest.skipUnless(HAVE, "PySide6 가 필요하다")
class LobbyControllerTests(unittest.TestCase):
    """로비 쪽 동작: 화면이 읽는 값, 신호, QML 에서 온 값의 정리, 리플레이 열기."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

    def setUp(self):
        from client.app.controller import AppController
        from client.net.session import Session
        from client.training import ModelStore
        FakeConnection.instances = []
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.session = Session(path=os.path.join(self.tmp.name, "client.json"), connection_factory=FakeConnection)
        self.ctl = AppController(self.session, ModelStore(os.path.join(self.tmp.name, "models")))
        self.addCleanup(self.ctl.shutdown)
        self.assertTrue(self.ctl.login("127.0.0.1:9", "alice_1", PW, ""))
        self.conn = FakeConnection.instances[0]
        self.conn.push("login_ok", id="alice_1", created=False, reconnected=False, ping_interval=15.0)
        self.ctl._poll()
        self.signals = {"changed": 0, "lobbyChanged": 0}
        self.ctl.changed.connect(lambda: self.signals.__setitem__("changed", self.signals["changed"] + 1))
        self.ctl.lobbyChanged.connect(lambda: self.signals.__setitem__("lobbyChanged", self.signals["lobbyChanged"] + 1))

    def last(self, mtype):
        return next(m for m in reversed(self.conn.sent) if m["type"] == mtype)

    def push_lobby(self, msg):
        self.conn.push("message", msg=msg)
        self.ctl._poll()

    def result(self, match_id="1f3a9c2e"):
        return {"type": "match_result", "match_id": match_id, "room": "R", "users": ["alice_1"], "seed": 1, "ranking": [0], "replay_bytes": 10,
                "config": {"track_length": 40.0, "duration": 5.0, "weather": "clear"}, "units": [{"lane": 0, "name": "alice_1", "distance": 1.0}]}

    def test_화면이_읽는_로비_값(self):
        v = self.ctl.lobby
        for key in ("slotsView", "localModels", "registeredSlots", "limits", "defaults", "bots", "weathers", "me", "uploading", "downloading", "matchFiles",
                    "models", "room", "rooms", "match", "matches", "replay", "notice", "batch", "upload", "fetch", "fetching",
                    "ranking", "rankingSupported", "submit", "submitting", "records", "recordRules"):
            self.assertIn(key, v)
        self.assertEqual(v["me"], "alice_1")
        self.assertEqual(v["limits"]["lanes"], [1, 16])
        self.assertEqual([s["slot"] for s in v["slotsView"]], [1, 2, 3])
        self.assertIn("stander", [b["id"] for b in v["bots"]])
        self.assertEqual({w["id"] for w in v["weathers"]}, {"clear", "rain", "dust"})
        self.assertEqual([w["name"] for w in v["weathers"] if w["id"] == "rain"], ["비"])

    def test_서버의_모델_불러오기를_QML_에서_부를_수_있다(self):
        import base64
        import hashlib
        from client.training.test_store import mlp
        blob = mlp(1, name="서버 모델")
        self.push_lobby({"type": "model_info", "slots": [1], "models": [{"slot": 1, "name": "서버 모델", "sha256": hashlib.sha256(blob).hexdigest(), "size": len(blob), "generation": 0,
                                                  "fingerprint": __import__("sim.rules", fromlist=["x"]).model_fingerprint(blob).hex()}],
                         "rid": self.last("model_info")["rid"]})
        self.assertEqual(self.ctl.lobby["registeredSlots"], [1])
        self.ctl.fetchFromServer(1)
        self.assertTrue(self.ctl.lobby["fetching"])
        req = self.last("model_get")
        self.assertEqual((req["slot"], req["offset"]), (1, 0))
        self.push_lobby({"type": "model_chunk", "rid": req["rid"], "slot": 1, "offset": 0, "total": len(blob), "eof": True,
                         "data": base64.b64encode(blob).decode("ascii"), "sha256": hashlib.sha256(blob).hexdigest()})
        v = self.ctl.lobby
        self.assertFalse(v["fetching"])
        self.assertEqual(v["fetch"]["state"], "done")
        self.assertEqual([m["name"] for m in v["localModels"]], ["서버 모델"])
        self.assertEqual(v["slotsView"][0]["status"], "synced")

    def ranking_gets(self):
        return [m for m in self.conn.sent if m["type"] == "ranking_get"]

    def test_랭킹_탭을_열면_순위표를_한_번_받고_새로고침은_다시_받는다(self):
        self.ctl.loadRanking("clear")
        self.assertEqual([(m["weather"]) for m in self.ranking_gets()], ["clear"])
        self.assertEqual(self.ctl.lobby["ranking"]["clear"]["state"], "loading")
        self.ctl.loadRanking("clear")
        self.assertEqual(len(self.ranking_gets()), 1, "받는 중이거나 받은 순위표는 다시 받지 않는다")
        self.push_lobby({"type": "ranking", "rid": self.ranking_gets()[0]["rid"], "weather": "clear", "total": 1, "me": None,
                         "entries": [{"rank": 1, "user": "bob_2", "model_name": "빠름", "generation": 4, "finished": True, "time": 20.5, "distance": 51.0}]})
        v = self.ctl.lobby["ranking"]["clear"]
        self.assertEqual((v["state"], [e["user"] for e in v["entries"]]), ("ready", ["bob_2"]))
        self.ctl.loadRanking("clear")
        self.assertEqual(len(self.ranking_gets()), 1)
        self.ctl.refreshRanking("clear")
        self.assertEqual(len(self.ranking_gets()), 2)
        self.ctl.loadRanking("rain")
        self.assertEqual([m["weather"] for m in self.ranking_gets()], ["clear", "clear", "rain"])

    def test_서버가_랭킹을_모르면_탭을_열어도_알림은_띄우지_않고_자리에만_알린다(self):
        self.ctl.loadRanking("clear")
        self.push_lobby({"type": "error", "rid": self.ranking_gets()[0]["rid"], "code": "unknown_type", "message": ""})
        v = self.ctl.lobby
        self.assertFalse(v["rankingSupported"])
        self.assertIn("지원하지 않", v["ranking"]["clear"]["message"])
        self.assertIsNone(v["notice"])
        self.ctl.loadRanking("rain")
        self.assertEqual(len(self.ranking_gets()), 1)
        self.ctl.refreshRanking("rain")
        self.assertIn("지원하지 않", self.ctl.lobby["notice"]["text"], "사용자가 직접 누르면 알린다")

    def test_내_기록을_화면이_읽고_올릴_수_있다(self):
        from client.training import records
        from client.training.test_store import mlp
        store = self.ctl.flow.store
        m = store.create("달리미", bundle=mlp(1))
        self.assertEqual(self.ctl.lobby["records"], {})
        self.ctl.submitRecords()
        self.assertIn("올릴 기록이 없습니다", self.ctl.lobby["notice"]["text"])
        store.update_record(m.id, records.make("clear", 5, True, 22.5, 55.0, 8, 1700000000.0))
        self.ctl._changed()
        self.assertEqual(self.ctl.lobby["records"]["clear"][0]["label"], "완주 22.5초")
        self.assertEqual(self.ctl.lobby["recordRules"], {"trackLength": 50.0, "duration": 30.0})
        self.ctl.submitRecords()
        req = self.last("record_submit")
        self.assertEqual((req["weather"], req["time"], req["model_name"]), ("clear", 22.5, "달리미"))
        self.assertTrue(self.ctl.lobby["submitting"])
        self.push_lobby({"type": "record_stored", "rid": req["rid"], "weather": "clear", "improved": True, "rank": 1, "total": 1})
        self.assertFalse(self.ctl.lobby["submitting"])
        self.assertIn("맑음: 1위", self.ctl.lobby["notice"]["text"])
        self.assertEqual(self.last("ranking_get")["weather"], "clear", "올린 뒤 순위표를 새로 받는다")

    def test_서버의_모델_모두_불러오기는_서버에_있는_칸이_없으면_알린다(self):
        self.ctl.fetchAllFromServer()
        self.assertFalse(self.ctl.lobby["fetching"])
        self.assertIn("불러올 칸이 없습니다", self.ctl.lobby["notice"]["text"])

    def test_모델_코드_작성_규칙을_절별로_읽을_수_있다(self):
        info = self.ctl.rulesInfo
        self.assertTrue(info["path"].endswith(os.path.join("client", "training", "model_code_rules.txt")))
        self.assertTrue(os.path.isfile(info["path"]))
        sections = self.ctl.rulesSections
        self.assertEqual(len(sections), 13)
        self.assertEqual(sections[0]["title"], "개요")
        self.assertIn("모델 파이썬 코드 작성 규칙", sections[0]["body"])
        self.assertTrue(all("<!--" not in x["body"] for x in sections), "시험용 표식은 화면에 보이지 않는다")
        self.assertIn("```python", "\n".join(x["body"] for x in sections))

    def test_완성된_예를_복사할_수_있다(self):
        code = self.ctl.rulesExample()
        self.assertIn("TrainingGround", code)
        self.assertIn("bundle.pack_mlp", code)
        compile(code, "예", "exec")
        self.ctl.copyText(code)
        from PySide6.QtGui import QGuiApplication
        self.assertEqual(QGuiApplication.clipboard().text(), code)

    def test_규칙_파일이_없으면_이유를_알려_준다(self):
        from unittest import mock
        with mock.patch.object(type(self.ctl), "rulesInfo", new_callable=mock.PropertyMock, return_value={"path": os.path.join(self.tmp.name, "none.txt"), "folder": self.tmp.name}):
            sections = self.ctl.rulesSections
            self.assertEqual(len(sections), 1)
            self.assertIn("읽을 수 없습니다", sections[0]["title"] + sections[0]["body"])
            self.assertEqual(self.ctl.rulesExample(), "")

    def test_값은_바뀔_때만_다시_계산한다(self):
        a = self.ctl.lobby
        self.assertIs(self.ctl.lobby, a, "QML 이 한 번의 바인딩에서 여러 번 읽어도 다시 계산하지 않는다")
        self.ctl.refreshModels()
        self.assertIsNot(self.ctl.lobby, a)

    def test_ping_지연이_바뀌어도_로비_값은_다시_만들지_않는다(self):
        a = self.ctl.lobby
        self.conn.push("pong", latency=0.02)
        self.ctl._poll()
        self.assertGreaterEqual(self.signals["changed"], 1)
        self.assertEqual(self.signals["lobbyChanged"], 0, "열려 있던 선택 상자가 닫히지 않게")
        self.assertIs(self.ctl.lobby, a)

    def test_서버_메시지는_로비_신호를_낸다(self):
        self.push_lobby({"type": "room_state", "code": "ABC234", "host": "alice_1", "state": "open", "members": [], "config": {}, "options": {}})
        self.assertEqual(self.signals["lobbyChanged"], 1)
        self.assertEqual(self.ctl.lobby["room"]["code"], "ABC234")

    def test_QML_의_실수는_정수로_바꿔서_서버에_보낸다(self):
        self.ctl.createRoom({"models_per_player": 2.0, "lanes": 6.0, "bots": ["stander", "stander"], "open": True},
                            {"duration": 10.0, "weather": "rain", "track_length": 40.0})
        m = self.last("room_create")
        self.assertEqual(m["options"], {"models_per_player": 2, "lanes": 6, "bots": ["stander", "stander"], "open": True})
        self.assertEqual(m["config"], {"duration": 10, "weather": "rain", "track_length": 40})
        self.assertTrue(all(type(v) is int for v in (m["options"]["lanes"], m["config"]["duration"])), "5.0 이 아니라 5 여야 서버가 받는다")
        self.ctl.setEntry([3.0, 1.0])
        self.assertEqual(self.last("room_entry")["slots"], [3, 1])
        self.ctl.setRoomConfig({"duration": 20.0})
        self.assertEqual(self.last("room_set")["config"], {"duration": 20})

    def test_방_동작이_요청으로_간다(self):
        self.ctl.joinRoom("k7qx2m")
        self.assertEqual(self.last("room_join")["code"], "K7QX2M")
        self.ctl.listRooms()
        self.ctl.leaveRoom()
        self.ctl.startMatch()
        self.ctl.listMatches()
        self.assertEqual([m["type"] for m in self.conn.sent[-4:]], ["room_list", "room_leave", "room_start", "match_list"])

    def test_안내를_지운다(self):
        self.push_lobby({"type": "error", "code": "room_full", "message": ""})
        self.assertIsNotNone(self.ctl.lobby["notice"])
        self.ctl.clearNotice()
        self.assertIsNone(self.ctl.lobby["notice"])
        self.session.message, self.session.message_kind = "안내", "info"
        self.ctl.clearMessage()
        self.assertEqual((self.ctl.message, self.ctl.messageKind), ("", ""))

    def test_결과_정보가_없는_경기는_서버에서_먼저_받는다(self):
        from unittest import mock
        with mock.patch("client.app.controller.subprocess.Popen") as popen:
            self.ctl.watchReplay("deadbeef")
        popen.assert_not_called()
        self.assertEqual(self.conn.sent[-1]["type"], "match_info", "결과 정보가 없으면 match_info 부터")
        self.assertEqual(self.ctl.lobby["replay"]["state"], "downloading")

    def test_받아_둔_리플레이는_바로_연다(self):
        from unittest import mock
        self.push_lobby(self.result())
        rp, mp = self.session.lobby.replay_paths("1f3a9c2e")
        with open(rp, "wb") as f:
            f.write(b"MMRP")
        with mock.patch("client.app.controller.subprocess.Popen") as popen:
            self.assertTrue(self.ctl.openReplay("1f3a9c2e"))
        argv = popen.call_args[0][0]
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[1:4], ["-E", "-s", "-B"], "런처와 같은 격리 플래그로 띄운다 (설치 폴더에 __pycache__ 를 만들지 않게)")
        self.assertEqual(argv[4:], ["-m", "client.viewer", "--meta", mp, "--replay", rp])

    def test_받아야_하는_리플레이는_다_받은_뒤_한_번만_연다(self):
        import base64
        import hashlib
        from unittest import mock
        self.push_lobby(self.result())
        data = bytes(range(200)) * 10
        with mock.patch("client.app.controller.subprocess.Popen") as popen:
            self.ctl.watchReplay("1f3a9c2e")
            req = self.last("replay_get")
            self.push_lobby({"type": "replay_chunk", "match_id": "1f3a9c2e", "offset": 0, "total": len(data), "eof": True,
                             "data": base64.b64encode(data).decode(), "sha256": hashlib.sha256(data).hexdigest(), "rid": req["rid"]})
            self.ctl._poll()
            self.ctl._poll()
        self.assertEqual(popen.call_count, 1)
        self.assertTrue(self.session.lobby.has_replay("1f3a9c2e"))

    def test_뷰어를_열_수_없으면_알린다(self):
        from unittest import mock
        self.push_lobby(self.result())
        rp, _ = self.session.lobby.replay_paths("1f3a9c2e")
        with open(rp, "wb") as f:
            f.write(b"x")
        with mock.patch("client.app.controller.subprocess.Popen", side_effect=OSError("없다")):
            self.assertFalse(self.ctl.openReplay("1f3a9c2e"))
        self.assertIn("경기 화면을 열 수 없습니다", self.ctl.lobby["notice"]["text"])

    def test_모델_저장소_조작은_로비_알림으로_오류를_보인다(self):
        self.ctl.assignSlot(2, "m9")                     # 없는 모델
        self.assertIn("그런 모델이 없다", self.ctl.lobby["notice"]["text"])
        self.ctl.assignSlot(7, "m1")                     # 없는 칸
        self.assertIn("1~3", self.ctl.lobby["notice"]["text"])


@unittest.skipUnless(HAVE, "PySide6 가 필요하다")
class QmlTests(unittest.TestCase):
    """Main.qml 이 오류 없이 읽히고, 컨트롤러와 맞물려 움직인다."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

    def build(self):
        from client.app.main import build
        from client.net.session import Session
        FakeConnection.instances = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        from client.training import ModelStore
        engine, ctl = build(Session(path=os.path.join(tmp.name, "client.json"), connection_factory=FakeConnection),
                            ModelStore(os.path.join(tmp.name, "models")))
        self.addCleanup(ctl.shutdown)
        return engine, ctl

    def test_QML_이_오류와_경고_없이_읽힌다(self):
        from PySide6.QtCore import QObject, qInstallMessageHandler
        from PySide6.QtTest import QTest
        messages = []
        old = qInstallMessageHandler(lambda mode, ctx, msg: messages.append(msg))
        try:
            engine, ctl = self.build()
            QTest.qWait(300)            # 첫 그리기와 바인딩 계산이 끝나도록
            self.assertEqual(len(engine.rootObjects()), 1, "QML 을 읽지 못했다")
            win = engine.rootObjects()[0]
            self.assertEqual(win.property("title"), "머신무스메")
            for name in ("addressField", "idField", "passwordField"):
                self.assertIsNotNone(win.findChild(QObject, name), name)
        finally:
            qInstallMessageHandler(old)
        qml = [m for m in messages if "qml" in m.lower() or "binding" in m.lower()]
        self.assertEqual(qml, [], f"QML 경고: {qml}")

    def test_코드_규칙_탭의_모든_절이_그려진다(self):
        from PySide6.QtCore import QObject
        from PySide6.QtTest import QTest
        engine, ctl = self.build()
        win = engine.rootObjects()[0]
        QTest.qWait(100)
        tab = win.findChild(QObject, "rulesTab")
        self.assertIsNotNone(tab, "코드 규칙 탭이 있다")
        body = win.findChild(QObject, "rulesBody")
        self.assertIsNotNone(win.findChild(QObject, "rulesList"))
        self.assertIsNotNone(win.findChild(QObject, "copyExampleButton"))
        n = len(ctl.rulesSections)
        self.assertEqual(n, 13)
        heights = []
        for i in range(n):
            tab.setProperty("current", i)
            QTest.qWait(20)
            heights.append(body.property("contentHeight"))
            self.assertGreater(len(body.property("text")), 60, f"{i}번 절의 글이 비었다")         # TextEdit 의 text 는 마크다운을 다시 쓴 글이라 원문과 글자까지 같지는 않다
        self.assertTrue(all(h > 30 for h in heights), f"그려지지 않은 절이 있다: {heights}")
        self.assertGreater(max(heights), 1000, "표와 코드가 많은 절은 길게 그려진다")

    def online_window(self):
        """로그인한 상태의 창과 컨트롤러, 가짜 연결."""
        from PySide6.QtTest import QTest
        engine, ctl = self.build()
        self._engine = engine
        win = engine.rootObjects()[0]
        self.assertTrue(ctl.login("127.0.0.1:9", "alice_1", PW, ""))
        conn = FakeConnection.instances[-1]
        conn.push("login_ok", id="alice_1", created=False, reconnected=False, ping_interval=15.0)
        ctl._poll()
        QTest.qWait(100)
        return win, ctl, conn

    def test_탭_일곱의_글자가_탭_너비에_들어간다(self):
        from PySide6.QtCore import QObject
        win, ctl, conn = self.online_window()
        names = ["내 모델", "사설방", "경기 기록", "훈련장", "랭킹", "모델 만들기", "코드 규칙"]
        labels = {c.objectName(): c for c in walk_items(win.contentItem()) if c.objectName().startswith("tabLabel")}
        self.assertEqual(sorted(labels), [f"tabLabel{i}" for i in range(7)])
        for i, name in enumerate(names):
            label = labels[f"tabLabel{i}"]
            self.assertEqual(label.property("text"), name)
            self.assertLess(label.property("implicitWidth"), 98 - 12, f"{name} 이 탭에 들어가지 않는다")
        self.assertLessEqual(7 * 98 + 6 * 6 + 40, 780, "일곱 탭이 최소 창 너비(780)에 들어간다")

    def test_랭킹_탭을_열면_순위표를_받아서_그린다(self):
        from PySide6.QtCore import QObject
        from PySide6.QtTest import QTest
        win, ctl, conn = self.online_window()
        page = win.findChild(QObject, "lobbyPage")
        self.assertEqual([m for m in conn.sent if m["type"] == "ranking_get"], [], "탭을 열기 전에는 묻지 않는다")
        page.setProperty("tab", 4)
        QTest.qWait(100)
        gets = [m for m in conn.sent if m["type"] == "ranking_get"]
        self.assertEqual([m["weather"] for m in gets], ["clear"])
        state = win.findChild(QObject, "rankingState")
        self.assertEqual(state.property("text"), "불러오는 중…")
        entries = [{"rank": i + 1, "user": f"user{i}", "model_name": "모델", "generation": i, "finished": i % 2 == 0, "time": 20.0 + i, "distance": 30.0 + i} for i in range(5)]
        conn.push("message", msg={"type": "ranking", "rid": gets[0]["rid"], "weather": "clear", "entries": entries, "total": 120,
                                  "me": {"rank": 77, "user": "alice_1", "model_name": "내 모델", "generation": 3, "finished": True, "time": 29.1, "distance": 50.0}})
        ctl._poll()
        QTest.qWait(100)
        self.assertEqual(win.findChild(QObject, "rankingEntries").property("count"), 5)
        self.assertEqual(state.property("text"), "")
        self.assertTrue(win.findChild(QObject, "rankingMe").property("visible"), "상위 목록 밖의 내 순위는 따로 보인다")

    def test_랭킹_탭에서_내_기록을_올린다(self):
        from PySide6.QtCore import QMetaObject, QObject, Qt
        from PySide6.QtTest import QTest
        from client.training import records
        from client.training.test_store import mlp
        win, ctl, conn = self.online_window()
        page = win.findChild(QObject, "lobbyPage")
        page.setProperty("tab", 4)
        QTest.qWait(50)
        button = win.findChild(QObject, "submitRecordsButton")
        self.assertFalse(button.property("enabled"), "기록이 없으면 올릴 수 없다")
        self.assertTrue(win.findChild(QObject, "rankingMineEmpty").property("visible"))
        m = ctl.flow.store.create("달리미", bundle=mlp(1))
        ctl.flow.store.update_record(m.id, records.make("clear", 5, True, 22.5, 55.0, 8, 1700000000.0))
        ctl._changed()
        QTest.qWait(50)
        self.assertEqual(win.findChild(QObject, "rankingMine").property("count"), 1)
        self.assertFalse(win.findChild(QObject, "rankingMineEmpty").property("visible"))
        self.assertTrue(button.property("enabled"))
        QMetaObject.invokeMethod(button, "click", Qt.DirectConnection)
        sent = [x for x in conn.sent if x["type"] == "record_submit"]
        self.assertEqual([(x["weather"], x["time"]) for x in sent], [("clear", 22.5)])
        QTest.qWait(50)
        self.assertFalse(button.property("enabled"), "올리는 중에는 다시 누를 수 없다")

    def test_다른_사람이_정한_모델_이름은_꾸밈_없는_글로만_그린다(self):
        """순위표의 모델 이름은 남이 정한 글이다. 'Text' 는 기본으로 HTML 처럼 보이는 글을 꾸며서 그리므로(이미지 주소를 열 수도 있다) 꾸밈 없는 글로 못 박아 둔다."""
        from PySide6.QtCore import QObject
        from PySide6.QtQml import QQmlEngine, QQmlExpression
        from PySide6.QtTest import QTest
        win, ctl, conn = self.online_window()
        win.findChild(QObject, "lobbyPage").setProperty("tab", 4)
        QTest.qWait(50)
        rid = [m for m in conn.sent if m["type"] == "ranking_get"][0]["rid"]
        evil = "<b>굵게</b><img src='http://203.0.113.9/x.png'>"
        conn.push("message", msg={"type": "ranking", "rid": rid, "weather": "clear", "total": 1, "me": None,
                                  "entries": [{"rank": 1, "user": "mallory", "model_name": evil, "generation": 1, "finished": True, "time": 20.0, "distance": 50.0}]})
        ctl._poll()
        QTest.qWait(100)
        texts = [c for c in walk_items(win.contentItem()) if "굵게" in str(c.property("text") or "")]
        self.assertTrue(texts, "순위표의 모델 이름이 그려지지 않았다")
        for t in texts:
            plain = QQmlExpression(QQmlEngine.contextForObject(t), t, "textFormat === Text.PlainText")      # 열거형을 파이썬으로 옮기지 못해서 QML 식으로 묻는다
            self.assertIs(plain.evaluate()[0], True, "PlainText 여야 한다")
            self.assertIn("<b>", t.property("text"), "꾸미지 않고 글 그대로 보인다")

    def test_서버가_랭킹을_모르면_탭에_이유가_보인다(self):
        from PySide6.QtCore import QObject
        from PySide6.QtTest import QTest
        win, ctl, conn = self.online_window()
        win.findChild(QObject, "lobbyPage").setProperty("tab", 4)
        QTest.qWait(50)
        rid = [m for m in conn.sent if m["type"] == "ranking_get"][0]["rid"]
        conn.push("message", msg={"type": "error", "rid": rid, "code": "unknown_type", "message": ""})
        ctl._poll()
        QTest.qWait(50)
        self.assertIn("지원하지 않", win.findChild(QObject, "rankingState").property("text"))
        self.assertEqual(win.findChild(QObject, "rankingEntries").property("count"), 0)

    def test_모델_만들기_탭에서_코드_규칙_탭으로_갈_수_있다(self):
        from PySide6.QtCore import QObject
        from PySide6.QtTest import QTest
        engine, ctl = self.build()
        win = engine.rootObjects()[0]
        QTest.qWait(100)
        self.assertIsNotNone(win.findChild(QObject, "goRulesButton"))
        self.assertIsNotNone(win.findChild(QObject, "rulesSummary"))

    def test_입력란이_컨트롤러의_값으로_채워진다(self):
        from PySide6.QtCore import QObject
        from PySide6.QtTest import QTest
        from client.app.main import build
        from client.net.session import Session
        from client.net.settings import ClientConfig, ServerSettings
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = ClientConfig(server=ServerSettings(host="203.0.113.5", port=7000), last_id="bob_2")
        from client.training import ModelStore
        engine, ctl = build(Session(config=cfg, path=os.path.join(tmp.name, "c.json"), connection_factory=FakeConnection),
                            ModelStore(os.path.join(tmp.name, "models")))
        self.addCleanup(ctl.shutdown)
        win = engine.rootObjects()[0]
        QTest.qWait(100)
        self.assertEqual(win.findChild(QObject, "addressField").property("text"), "", "저장된 서버 주소는 입력란에도 넣지 않는다")
        self.assertEqual(win.findChild(QObject, "idField").property("text"), "bob_2")
        self.assertEqual(win.findChild(QObject, "passwordField").property("text"), "")

    def login_window(self, host="203.0.113.5"):
        from client.app.main import build
        from client.net.session import Session
        from client.net.settings import ClientConfig, ServerSettings
        from client.training import ModelStore
        from PySide6.QtTest import QTest
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = ClientConfig(server=ServerSettings(host=host, port=7000), last_id="bob_2")
        engine, ctl = build(Session(config=cfg, path=os.path.join(tmp.name, "c.json"), connection_factory=FakeConnection),
                            ModelStore(os.path.join(tmp.name, "models")))
        self.addCleanup(ctl.shutdown)
        self._engine = engine                           # 창이 사라지지 않게 시험이 끝날 때까지 들고 있는다
        win = engine.rootObjects()[0]
        QTest.qWait(100)
        return win, ctl

    def test_저장된_서버_주소는_화면에_드러나지_않는다(self):
        from PySide6.QtCore import QObject
        win, ctl = self.login_window()
        self.assertTrue(ctl.serverHidden)
        self.assertEqual(ctl.serverAddress, "", "QML 로 주소를 넘기지 않는다")
        self.assertFalse(win.findChild(QObject, "addressField").property("visible"))
        self.assertTrue(win.findChild(QObject, "serverHiddenBox").property("visible"))
        self.assertTrue(win.property("serverShown") is False)

    def test_저장된_서버로_주소를_입력하지_않고_로그인한다(self):
        from PySide6.QtCore import QMetaObject, QObject, Qt
        win, ctl = self.login_window()
        win.findChild(QObject, "idField").setProperty("text", "bob_2")
        win.findChild(QObject, "passwordField").setProperty("text", PW)
        QMetaObject.invokeMethod(win, "doLogin", Qt.DirectConnection)
        conn = FakeConnection.instances[-1]
        self.assertEqual((conn.settings.host, conn.settings.port, conn.started), ("203.0.113.5", 7000, ("bob_2", PW)))

    def test_다른_서버_주소_입력을_누르면_빈_입력란이_열린다(self):
        from PySide6.QtCore import QObject
        win, ctl = self.login_window()
        win.setProperty("serverEditing", True)
        self.assertTrue(win.findChild(QObject, "addressField").property("visible"))
        self.assertEqual(win.findChild(QObject, "addressField").property("text"), "")
        self.assertFalse(win.findChild(QObject, "serverHiddenBox").property("visible"))

    def test_같은_PC의_개발용_서버는_입력란에_그대로_보인다(self):
        from PySide6.QtCore import QObject
        win, ctl = self.login_window(host="127.0.0.1")
        self.assertFalse(ctl.serverHidden)
        self.assertEqual(win.findChild(QObject, "addressField").property("text"), "127.0.0.1:7000")
        self.assertTrue(win.findChild(QObject, "addressField").property("visible"))

    def test_로그인하면_비밀번호_입력란이_비워진다(self):
        from PySide6.QtCore import QObject
        from PySide6.QtTest import QTest
        engine, ctl = self.build()
        win = engine.rootObjects()[0]
        QTest.qWait(100)
        win.findChild(QObject, "addressField").setProperty("text", "127.0.0.1:9")
        win.findChild(QObject, "idField").setProperty("text", "alice_1")
        pw = win.findChild(QObject, "passwordField")
        pw.setProperty("text", PW)
        from PySide6.QtCore import QMetaObject, Qt
        QMetaObject.invokeMethod(win, "doLogin", Qt.DirectConnection)
        self.assertEqual(FakeConnection.instances[0].started, ("alice_1", PW))
        self.assertEqual(pw.property("text"), "", "접속을 시작하면 화면에서 비밀번호를 지운다")

    def test_검사에서_막히면_비밀번호를_그대로_둔다(self):
        from PySide6.QtCore import QMetaObject, QObject, Qt
        from PySide6.QtTest import QTest
        engine, ctl = self.build()
        win = engine.rootObjects()[0]
        QTest.qWait(100)
        pw = win.findChild(QObject, "passwordField")
        pw.setProperty("text", PW)
        QMetaObject.invokeMethod(win, "doLogin", Qt.DirectConnection)        # 주소와 아이디가 비어 있다
        self.assertEqual(FakeConnection.instances, [])
        self.assertEqual(pw.property("text"), PW)


if __name__ == "__main__":
    unittest.main()
