"""client/net/session.py 단위 테스트 (가짜 연결 + 가짜 시계). 실행: python3 -m unittest discover -s client/net -t ."""
import json
import os
import queue
import tempfile
import unittest

from client.net import session as sess
from client.net.connection import Event
from client.net.session import CONNECTING, OFFLINE, ONLINE, RECONNECTING, Session
from client.net.settings import ClientConfig, DEFAULT_FINGERPRINT, ServerSettings, load_config

PW = "correct horse battery"


class FakeConnection:
    """Session 이 쓰는 만큼만 흉내 낸 연결: 이벤트 큐, start, stop, send."""
    instances = []

    def __init__(self, settings):
        self.settings = settings
        self.events = queue.Queue()
        self.started = None
        self.stopped = False
        self.sent = []                  # 로비가 보낸 메시지들 (로그인하면 model_info 를 묻는다)
        self.pending_outgoing = 0
        FakeConnection.instances.append(self)

    def send(self, msg):
        self.sent.append(msg)
        return True

    def start(self, user_id, password):
        self.started = (user_id, password)

    def stop(self, wait=0.0):
        self.stopped = True

    def push(self, kind, **data):
        self.events.put(Event(kind, data))


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class SessionTests(unittest.TestCase):
    def setUp(self):
        FakeConnection.instances = []
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "client.json")
        self.clock = Clock()

    def make(self, config=None):
        return Session(config=config or ClientConfig(), path=self.path, connection_factory=FakeConnection, clock=self.clock)

    def logged_in(self, created=False, **kw):
        s = self.make(**kw)
        self.assertTrue(s.login("203.0.113.5:7000", "Alice_1", PW))
        c = FakeConnection.instances[-1]
        c.push("connecting", attempt=1, reconnect=False)
        c.push("login_ok", id="alice_1", created=created, reconnected=False, ping_interval=15.0)
        self.assertTrue(s.poll())
        return s, c

    # ----- 로그인 시작과 입력 검사 -----

    def test_처음에는_로그인_화면이다(self):
        s = self.make()
        self.assertEqual((s.state, s.message, s.user_id, s.busy), (OFFLINE, "", "", False))

    def test_입력이_틀리면_연결하지_않고_이유를_알린다(self):
        s = self.make()
        for address, uid, pw, text in (("", "alice_1", PW, "주소"), ("h", "", PW, "아이디"), ("h", "ab", PW, "아이디"),
                                       ("h", "한글아이디", PW, "아이디"), ("h", "alice_1", "", "비밀번호"), ("h", "alice_1", "short", "비밀번호"),
                                       ("h:99999", "alice_1", PW, "포트"), ("h", "alice_1", PW + "\n", "제어 문자")):
            with self.subTest(address=address, uid=uid, pw=pw):
                self.assertFalse(s.login(address, uid, pw))
                self.assertEqual((s.state, s.message_kind), (OFFLINE, "error"))
                self.assertIn(text, s.message)
        self.assertEqual(FakeConnection.instances, [], "검사에 실패하면 연결 객체도 만들지 않는다")

    def test_로그인을_시작한다(self):
        s = self.make()
        self.assertTrue(s.login(" 203.0.113.5 ", " Alice_1 ", PW))
        c = FakeConnection.instances[0]
        self.assertEqual((c.settings.host, c.settings.port, c.settings.fingerprint, c.settings.tls),
                         ("203.0.113.5", 7979, DEFAULT_FINGERPRINT, True))
        self.assertEqual(c.started, ("alice_1", PW))        # 아이디는 소문자로, 비밀번호는 그대로 (공백도 비밀번호의 일부)
        self.assertEqual((s.state, s.busy), (CONNECTING, True))

    def test_비밀번호의_앞뒤_공백은_지우지_않는다(self):
        s = self.make()
        s.login("h", "alice_1", "  spaced pass  ")
        self.assertEqual(FakeConnection.instances[0].started[1], "  spaced pass  ")

    def test_연결_중에_다시_누르면_무시한다(self):
        s = self.make()
        self.assertTrue(s.login("h", "alice_1", PW))
        self.assertFalse(s.login("h", "bob_2", PW))
        self.assertEqual(len(FakeConnection.instances), 1)

    def test_지문을_직접_입력하면_그것을_쓴다(self):
        s = self.make()
        fp = "cd" * 32
        self.assertTrue(s.login("h", "alice_1", PW, fingerprint=fp.upper()))
        self.assertEqual(FakeConnection.instances[0].settings.fingerprint, fp)

    def test_지문_입력이_틀리면_거부(self):
        s = self.make()
        self.assertFalse(s.login("h", "alice_1", PW, fingerprint="not a fingerprint"))
        self.assertIn("지문", s.message)

    def test_지문_입력이_비어_있으면_저장된_지문을_쓴다(self):
        fp = "ef" * 32
        s = self.make(ClientConfig(server=ServerSettings(host="h", fingerprint=fp)))
        s.login("h", "alice_1", PW, fingerprint="   ")
        self.assertEqual(FakeConnection.instances[0].settings.fingerprint, fp)

    def test_TLS_없는_설정은_외부_주소에_쓰지_않는다(self):
        s = self.make(ClientConfig(server=ServerSettings(host="127.0.0.1", tls=False)))
        self.assertFalse(s.login("203.0.113.5", "alice_1", PW))
        self.assertIn("TLS", s.message)
        self.assertTrue(s.login("127.0.0.1:9000", "alice_1", PW))
        self.assertFalse(FakeConnection.instances[0].settings.tls)

    # ----- 로그인 결과 -----

    def test_로그인에_성공하면_온라인이고_설정을_저장한다(self):
        s, _ = self.logged_in()
        self.assertEqual((s.state, s.user_id, s.message, s.created), (ONLINE, "alice_1", "", False))
        with open(self.path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["last_id"], "alice_1")
        self.assertNotIn("port", saved["server"], "서버 포트도 파일에 그대로 쓰지 않는다")
        self.assertEqual(load_config(self.path).server.port, 7000, "읽으면 접속한 포트가 나온다")
        self.assertNotIn("host", saved["server"], "서버 주소는 파일에 그대로 쓰지 않는다")
        self.assertNotIn("203.0.113.5", json.dumps(saved))
        self.assertNotIn(PW, json.dumps(saved))
        self.assertEqual((s.last_id, s.server.host), ("alice_1", "203.0.113.5"))

    def test_주소를_비우고_로그인하면_저장된_서버로_접속한다(self):
        s = self.make(ClientConfig(server=ServerSettings(host="203.0.113.5", port=7000)))
        self.assertTrue(s.login("", "alice_1", PW))
        self.assertEqual((FakeConnection.instances[0].settings.host, FakeConnection.instances[0].settings.port), ("203.0.113.5", 7000))
        self.assertTrue(s.server.hidden)

    def test_주소를_입력하면_저장된_서버보다_입력이_먼저다(self):
        s = self.make(ClientConfig(server=ServerSettings(host="203.0.113.5", port=7000)))
        self.assertTrue(s.login("198.51.100.9:7100", "alice_1", PW))
        self.assertEqual((FakeConnection.instances[0].settings.host, FakeConnection.instances[0].settings.port), ("198.51.100.9", 7100))

    def test_저장된_서버가_없고_주소도_비었으면_입력을_요구한다(self):
        s = self.make(ClientConfig())
        for blank in ("", "   ", None):
            with self.subTest(blank=blank):
                self.assertFalse(s.login(blank, "alice_1", PW))
                self.assertIn("주소", s.message)
        self.assertEqual(FakeConnection.instances, [])

    def test_새_계정이면_알려_준다(self):
        s, _ = self.logged_in(created=True)
        self.assertTrue(s.created)
        self.assertEqual(s.message_kind, "info")
        self.assertIn("새 계정", s.message)
        self.assertIn("alice_1", s.message)
        self.assertIn("복구", s.message)
        self.clock.t += 600
        s.poll()
        self.assertIn("새 계정", s.message, "새 계정 안내는 시간이 지나도 사라지지 않는다")

    def test_로그인에_실패하면_로그인_화면으로_돌아가고_저장하지_않는다(self):
        s = self.make()
        s.login("h", "alice_1", PW)
        c = FakeConnection.instances[0]
        c.push("failed", code="wrong_password", message="서버 문구", data={}, phase="login")
        self.assertTrue(s.poll())
        self.assertEqual((s.state, s.message_kind), (OFFLINE, "error"))
        self.assertIn("비밀번호가 틀렸습니다", s.message)
        self.assertFalse(os.path.exists(self.path))
        self.assertTrue(s.login("h", "alice_1", PW), "실패한 뒤 다시 시도할 수 있다")
        self.assertEqual(len(FakeConnection.instances), 2)

    def test_too_many_failures_는_남은_초를_보여_준다(self):
        s = self.make()
        s.login("h", "alice_1", PW)
        FakeConnection.instances[0].push("failed", code="too_many_failures", message="", data={"retry_after": 540.2}, phase="login")
        s.poll()
        self.assertIn("541초", s.message)

    def test_지문_불일치는_지문을_화면에_보이지_않는다(self):
        """지문으로 서버를 찾을 수 있어서, 주소처럼 접속 실패 문구에도 지문(앞부분 포함)을 넣지 않는다."""
        s = self.make()
        s.login("h", "alice_1", PW)
        FakeConnection.instances[0].push("failed", code="pin_mismatch", message="", phase="login",
                                         data={"expected": "aa" * 32, "actual": "bb" * 32})
        s.poll()
        self.assertIn("인증서", s.message)
        self.assertNotIn("aaaa", s.message)
        self.assertNotIn("bbbb", s.message)
        self.assertIn("비밀번호는 보내지 않았습니다", s.message)

    def test_모르는_코드는_서버가_보낸_문구를_보여_준다(self):
        s = self.make()
        s.login("h", "alice_1", PW)
        FakeConnection.instances[0].push("failed", code="brand_new_code", message="새로운 서버 문구", data={}, phase="login")
        s.poll()
        self.assertEqual(s.message, "새로운 서버 문구")

    # ----- 끊김과 재접속 -----

    def test_끊기면_재접속_상태와_남은_초를_보여_준다(self):
        s, c = self.logged_in()
        c.push("pong", latency=0.012)
        c.push("lost", code="connection_closed", message="", data={}, retry_in=4.0)
        self.assertTrue(s.poll())
        self.assertEqual((s.state, s.busy, s.latency_ms, s.message_kind), (RECONNECTING, True, None, "error"))
        self.assertEqual(s.message, "서버가 연결을 닫았습니다")     # 이유만. "연결이 끊겼습니다"는 화면의 상태 줄이 따로 보여 준다
        self.assertEqual(s.retry_remaining, 4)
        self.clock.t += 1.2
        self.assertTrue(s.poll(), "남은 초가 바뀌면 화면을 다시 그린다")
        self.assertEqual(s.retry_remaining, 3)
        self.assertFalse(s.poll(), "바뀐 것이 없으면 False")

    def test_다시_접속을_시작하면_안내가_바뀐다(self):
        s, c = self.logged_in()
        c.push("lost", code="ping_timeout", message="", data={}, retry_in=1.0)
        s.poll()
        c.push("connecting", attempt=2, reconnect=True)
        s.poll()
        self.assertEqual((s.state, s.retry_remaining), (RECONNECTING, 0))
        self.assertIn("다시 접속", s.message)

    def test_다시_연결되면_잠깐_알리고_지운다(self):
        s, c = self.logged_in()
        c.push("lost", code="connection_closed", message="", data={}, retry_in=1.0)
        c.push("connecting", attempt=2, reconnect=True)
        c.push("login_ok", id="alice_1", created=False, reconnected=True, ping_interval=15.0)
        s.poll()
        self.assertEqual((s.state, s.message_kind), (ONLINE, "info"))
        self.assertIn("다시 연결", s.message)
        self.assertEqual(s.retry_remaining, 0)
        self.clock.t += sess.RECONNECTED_NOTICE_SECONDS + 0.1
        self.assertTrue(s.poll())
        self.assertEqual((s.message, s.message_kind), ("", ""))

    def test_재접속에서_성공해도_새_계정_안내를_다시_띄우지_않는다(self):
        s, c = self.logged_in(created=True)
        c.push("login_ok", id="alice_1", created=False, reconnected=True, ping_interval=15.0)
        s.poll()
        self.assertNotIn("새 계정", s.message)

    def test_로그인한_뒤_자격이_거부되면_로그인_화면으로(self):
        s, c = self.logged_in()
        c.push("failed", code="wrong_password", message="", data={}, phase="online")
        s.poll()
        self.assertEqual((s.state, s.user_id), (OFFLINE, ""))
        self.assertIn("다시 로그인", s.message)

    def test_밀려나면_알리고_로그인_화면으로(self):
        s, c = self.logged_in()
        c.push("kicked", reason="login_elsewhere")
        s.poll()
        self.assertEqual((s.state, s.user_id, s.message_kind), (OFFLINE, "", "error"))
        self.assertIn("다른 곳에서", s.message)
        self.assertEqual(s.retry_remaining, 0)

    # ----- ping 지연, 로그아웃, 그 밖 -----

    def test_지연_시간(self):
        s, c = self.logged_in()
        c.push("pong", latency=0.0234)
        self.assertTrue(s.poll())
        self.assertEqual(s.latency_ms, 23)
        c.push("pong", latency=0.0231)
        self.assertFalse(s.poll(), "같은 값이면 화면을 다시 그리지 않는다")

    def test_로그아웃(self):
        s, c = self.logged_in()
        s.logout()
        self.assertTrue(c.stopped)
        self.assertEqual((s.state, s.user_id, s.message, s.latency_ms), (OFFLINE, "", "", None))
        self.assertTrue(s.login("h", "bob_2", PW), "로그아웃한 뒤 다른 계정으로 로그인할 수 있다")

    def test_로그아웃한_연결의_늦은_이벤트는_반영하지_않는다(self):
        s, old = self.logged_in()
        s.logout()
        s.login("h", "bob_2", PW)
        old.push("kicked", reason="login_elsewhere")
        old.push("login_ok", id="alice_1", created=False, reconnected=False, ping_interval=15.0)
        s.poll()
        self.assertEqual((s.state, s.user_id), (CONNECTING, ""))

    def test_서버_메시지는_콜백으로도_넘긴다(self):
        got = []
        s, c = self.logged_in()
        s.on_message = got.append
        c.push("message", msg={"type": "something_new", "x": 1})              # 로비가 모르는 메시지
        self.assertFalse(s.poll(), "로비가 모르는 메시지는 화면을 바꾸지 않는다")
        self.assertEqual(got, [{"type": "something_new", "x": 1}])

    # ----- 로비 연결 -----

    def sent_types(self, c):
        return [m["type"] for m in c.sent]

    def test_로그인하면_대표_모델_정보를_묻는다(self):
        s, c = self.logged_in()
        self.assertEqual(self.sent_types(c), ["model_info"])
        self.assertEqual(s.lobby.snapshot()["modelsLoaded"], False)

    def test_서버_메시지가_로비_상태를_바꾸고_화면에_알린다(self):
        s, c = self.logged_in()
        rid = c.sent[0]["rid"]
        c.push("message", msg={"type": "model_info", "slots": [1, 2, 3], "models": [{"slot": 1, "name": "a", "generation": 3}], "rid": rid})
        self.assertTrue(s.poll())
        snap = s.lobby.snapshot()
        self.assertEqual((snap["modelsLoaded"], [m["name"] for m in snap["models"]]), (True, ["a"]))
        self.assertFalse(s.poll(), "바뀐 것이 없으면 False")

    def test_연결이_끊기면_방이_사라지고_다시_연결되면_대표_모델을_다시_묻는다(self):
        s, c = self.logged_in()
        c.push("message", msg={"type": "room_state", "code": "ABC234", "host": "alice_1", "state": "open", "members": []})
        s.poll()
        self.assertIsNotNone(s.lobby.room)
        c.push("lost", code="connection_closed", message="", data={}, retry_in=1.0)
        s.poll()
        self.assertIsNone(s.lobby.room, "서버는 끊긴 사람을 방에서 뺀다")
        c.push("login_ok", id="alice_1", created=False, reconnected=True, ping_interval=15.0)
        s.poll()
        self.assertEqual(self.sent_types(c), ["model_info", "model_info"])

    def test_연결이_끊긴_동안에는_로비_요청을_보내지_않는다(self):
        s, c = self.logged_in()
        c.push("lost", code="connection_closed", message="", data={}, retry_in=30.0)
        s.poll()
        before = len(c.sent)
        self.assertFalse(s.lobby.refresh_models())
        self.assertEqual(len(c.sent), before)
        self.assertEqual(s.lobby.snapshot()["notice"]["kind"], "error")

    def test_로그아웃하면_로비를_비운다(self):
        s, c = self.logged_in()
        c.push("message", msg={"type": "room_state", "code": "ABC234", "host": "alice_1", "state": "open", "members": []})
        s.poll()
        s.logout()
        snap = s.lobby.snapshot()
        self.assertEqual((snap["room"], snap["models"], snap["upload"]), (None, [], None))
        self.assertTrue(s.login("h", "bob_2", PW))
        self.assertFalse(s.lobby.refresh_models(), "로그인이 끝나기 전에는 보내지 않는다")

    def test_리플레이는_설정_파일과_같은_폴더에_저장한다(self):
        s = self.make()
        self.assertEqual(s.lobby.replay_dir, os.path.join(os.path.dirname(self.path), "replays"))

    def test_설정_파일의_문제를_알린다(self):
        s = self.make(ClientConfig(problems=("설정 파일을 읽을 수 없어 기본값을 씁니다",)))
        self.assertEqual(s.problems, ["설정 파일을 읽을 수 없어 기본값을 씁니다"])

    def test_설정을_저장하지_못해도_로그인은_계속된다(self):
        s = Session(config=ClientConfig(), path=os.path.join(self.tmp.name, "client.json", "x", "y"),
                    connection_factory=FakeConnection, clock=self.clock)
        with open(os.path.join(self.tmp.name, "client.json"), "w") as f:     # 폴더여야 할 자리에 파일이 있다
            f.write("x")
        s.login("h", "alice_1", PW)
        c = FakeConnection.instances[0]
        c.push("login_ok", id="alice_1", created=False, reconnected=False, ping_interval=15.0)
        s.poll()
        self.assertEqual(s.state, ONLINE)
        self.assertEqual(len(s.problems), 1)
        self.assertIn("저장하지 못했습니다", s.problems[0])


if __name__ == "__main__":
    unittest.main()
