"""클라이언트 연결 계층(client/net/connection.py) 시험. Qt 가 필요 없다.

두 가지로 시험한다.
- 실제 서버(support.RunningServer)와: 가입, 로그인, 틀린 비밀번호, 지문 고정, ping, 중복 로그인(kicked).
- 가짜 서버(대본대로 움직이는 소켓)와: 실제 서버로는 만들기 어려운 상황. 버전 불일치, 응답 없음, 끊긴 뒤 재접속과 백오프, 조각난 프레임 등.

실행: python3 -m unittest discover -s tests    (TLS 시험에는 openssl 이 필요하다)
"""
import queue
import shutil
import socket
import ssl
import tempfile
import threading
import time
import unittest

import support
import tlsutil
from support import RefClient, RunningServer
from hub import Config
from common import wire

from client.net.connection import Connection, Event
from client.net.settings import ServerSettings

NEEDS_OPENSSL = unittest.skipUnless(shutil.which("openssl"), "인증서를 만들려면 openssl 이 필요함")
PASSWORD = "correct horse battery"
_counter = iter(range(1, 10 ** 6))


def uid():
    return f"cc_{next(_counter)}"


def roomy_config(**kw):
    base = dict(max_conns_per_addr=64, max_conns=128, create_limit=1000, fail_limit=1000)
    base.update(kw)
    return Config(**base)


def collect(conn, *until, timeout=10.0):
    """until 중 하나의 종류가 올 때까지 이벤트를 모아서 돌려준다 (마지막이 그 이벤트). 안 오면 실패."""
    seen = []
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            ev = conn.events.get(timeout=0.05)
        except queue.Empty:
            continue
        seen.append(ev)
        if ev.kind in until:
            return seen
    raise AssertionError(f"{until} 이벤트가 오지 않았다. 받은 것: {[(e.kind, e.data) for e in seen]}")


def kinds(events):
    return [e.kind for e in events]


def no_more_events(test, conn, wait=0.4):
    """wait 초 동안 새 이벤트가 없다."""
    time.sleep(wait)
    extra = []
    while True:
        try:
            extra.append(conn.events.get_nowait())
        except queue.Empty:
            break
    test.assertEqual(extra, [], f"더 이상 이벤트가 없어야 한다: {[(e.kind, e.data) for e in extra]}")


def started(settings, user, password=PASSWORD, **kw):
    kw.setdefault("poll_interval", 0.02)        # 멈춤 요청을 빨리 알아차려서 시험 뒷정리가 오래 걸리지 않게 (기본은 0.2초)
    conn = Connection(settings, **kw)
    conn.start(user, password)
    return conn


# ---------------------------------------------------------------- 실제 서버

class RealServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 서버의 시간 제한을 줄여서 띄운다 (hello 에 그 값이 실려 온다): 실제로 45초를 기다리지 않고도 같은 것을 본다
        cls.srv = RunningServer(roomy_config(idle_timeout=1.2, ping_interval=0.3), tls=False).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def settings(self, **kw):
        return ServerSettings(host="127.0.0.1", port=self.srv.port, tls=False, **kw)

    def conn(self, user=None, password=PASSWORD, **kw):
        kw.setdefault("min_ping_interval", 0.1)     # 서버가 0.3초 간격을 알려 주므로 클라이언트의 하한(기본 1초)을 낮춘다
        kw.setdefault("backoff_first", 0.1)         # 재접속하지 않음을 보이는 시험이 오래 기다리지 않아도 되게
        c = started(self.settings(), user or uid(), password, **kw)
        self.addCleanup(c.stop, 2.0)
        return c

    def test_없는_아이디면_계정이_만들어지고_다음에는_로그인된다(self):
        name = uid()
        ev = collect(self.conn(name), "login_ok", "failed")
        self.assertEqual(kinds(ev), ["connecting", "login_ok"])
        self.assertEqual((ev[0].get("attempt"), ev[0].get("reconnect")), (1, False))
        self.assertEqual((ev[1].get("id"), ev[1].get("created"), ev[1].get("reconnected")), (name, True, False))
        ev = collect(self.conn(name), "login_ok", "failed")
        self.assertEqual((ev[-1].kind, ev[-1].get("created")), ("login_ok", False))

    def test_대문자_아이디는_서버가_정규화한_값을_돌려준다(self):
        name = uid()
        ev = collect(self.conn(name.upper()), "login_ok", "failed")
        self.assertEqual((ev[-1].kind, ev[-1].get("id")), ("login_ok", name))

    def test_틀린_비밀번호는_로그인_전_실패로_끝난다(self):
        name = uid()
        collect(self.conn(name), "login_ok")
        c = self.conn(name, "another password")
        ev = collect(c, "failed", "login_ok")
        self.assertEqual(ev[-1].kind, "failed")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("wrong_password", "login"))
        c._thread.join(2)
        self.assertFalse(c.alive)

    def test_서버가_거부하는_형식(self):
        ev = collect(self.conn("ab"), "failed", "login_ok")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("invalid_id", "login"))
        ev = collect(self.conn(uid(), "short"), "failed", "login_ok")
        self.assertEqual(ev[-1].get("code"), "invalid_password")

    def test_서버가_닫힌_포트면_연결_실패(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        c = started(ServerSettings(host="127.0.0.1", port=port, tls=False), uid())
        ev = collect(c, "failed", "login_ok")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("connect_failed", "login"))

    def test_ping을_보내서_유휴_시간을_넘겨도_연결이_유지된다(self):
        # 서버의 유휴 제한은 1.2초, ping 간격은 0.3초다. ping 이 없으면 1.2초 뒤에 끊긴다. 그 1.5배보다 오래 기다려도 살아 있어야 한다.
        c = self.conn()
        collect(c, "login_ok")
        ev = []
        end = time.monotonic() + 1.8
        while time.monotonic() < end:
            try:
                ev.append(c.events.get(timeout=0.1))
            except queue.Empty:
                pass
        self.assertIn("pong", kinds(ev))
        self.assertNotIn("lost", kinds(ev))
        self.assertNotIn("failed", kinds(ev))
        pong = next(e for e in ev if e.kind == "pong")
        self.assertTrue(0 <= pong.get("latency") < 1.0)
        self.assertTrue(c.alive)

    def test_같은_아이디로_다른_곳에서_로그인하면_밀려나고_다시_접속하지_않는다(self):
        name = uid()
        first = self.conn(name)
        collect(first, "login_ok")
        second = self.conn(name)
        collect(second, "login_ok")
        ev = collect(first, "kicked", "lost", "failed")
        self.assertEqual(ev[-1].kind, "kicked")
        self.assertEqual(ev[-1].get("reason"), "login_elsewhere")
        no_more_events(self, first, 0.5)        # 백오프(0.1초)보다 훨씬 길게 기다려도 재접속하지 않는다
        self.assertFalse(first.alive)
        self.assertTrue(second.alive)           # 새 연결은 그대로다

    def test_stop_은_연결을_닫고_closed_로_끝난다(self):
        c = self.conn()
        collect(c, "login_ok")
        c.stop(2.0)
        ev = collect(c, "closed")
        self.assertEqual(ev[-1].kind, "closed")
        self.assertFalse(c.alive)

    def test_로그인한_뒤_서버가_알려_주는_연결_유지_에러는_message_로_나온다(self):
        c = self.conn()
        collect(c, "login_ok")
        self.assertTrue(c.send({"type": "login", "v": 1, "id": "x", "password": PASSWORD, "rid": 5}))   # already_logged_in
        ev = collect(c, "failed", "message")
        self.assertEqual((ev[-1].kind, ev[-1].get("code"), ev[-1].get("phase")), ("failed", "already_logged_in", "online"))
        no_more_events(self, c, 0.5)            # 클라이언트 버그성 에러는 다시 접속하지 않는다 (백오프는 0.1초)

    def test_로그인_전에는_send_가_버려진다(self):
        c = Connection(self.settings())
        self.assertFalse(c.send({"type": "ping"}))

    def test_두_번_시작할_수_없다(self):
        c = self.conn()
        with self.assertRaises(RuntimeError):
            c.start("abc", PASSWORD)

    def test_이벤트에_비밀번호가_없다(self):
        secret = "s3cret pass phrase!"
        c = self.conn(uid(), secret)
        ev = collect(c, "login_ok")
        c.stop(2.0)
        ev += collect(c, "closed")
        self.assertNotIn(secret, repr([(e.kind, e.data) for e in ev]))


class ServerBusyTests(unittest.TestCase):
    def test_동시_접속이_가득_차면_로그인_전_실패(self):
        with RunningServer(roomy_config(max_conns_per_addr=1), tls=False) as srv:
            st = ServerSettings(host="127.0.0.1", port=srv.port, tls=False)
            a = started(st, uid())
            self.addCleanup(a.stop, 2.0)
            collect(a, "login_ok")
            b = started(st, uid())
            self.addCleanup(b.stop, 2.0)
            ev = collect(b, "failed", "login_ok")
            self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("server_busy", "login"))


@NEEDS_OPENSSL
class TlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = RunningServer(roomy_config(), tls=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def settings(self, **kw):
        kw.setdefault("fingerprint", self.srv.fingerprint)
        return ServerSettings(host="127.0.0.1", port=self.srv.port, tls=True, **kw)

    def test_지문이_맞으면_로그인된다(self):
        c = started(self.settings(), uid())
        self.addCleanup(c.stop, 2.0)
        ev = collect(c, "login_ok", "failed")
        self.assertEqual(ev[-1].kind, "login_ok")
        self.assertTrue(ev[-1].get("created"))

    def test_지문이_다르면_비밀번호를_보내지_않고_끊는다(self):
        name = uid()
        wrong = "0" * 64
        c = started(self.settings(fingerprint=wrong), name)
        self.addCleanup(c.stop, 2.0)
        ev = collect(c, "failed", "login_ok")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("pin_mismatch", "login"))
        self.assertEqual(ev[-1].get("data")["expected"], wrong)
        self.assertEqual(ev[-1].get("data")["actual"], self.srv.fingerprint)
        # 서버는 로그인 요청을 받지 못했으므로 계정이 만들어지지 않았다: 같은 아이디로 처음 로그인하면 created 가 참이다
        ref = RefClient(self.srv.port, fingerprint=self.srv.fingerprint).connect()
        try:
            ref.recv()      # hello
            self.assertTrue(ref.login(name, PASSWORD)["created"])
        finally:
            ref.close()

    def test_지문을_대문자나_콜론으로_써도_같다(self):
        fp = self.srv.fingerprint.upper()
        colon = ":".join(fp[i:i + 2] for i in range(0, 64, 2))
        c = started(self.settings(fingerprint=colon), uid())
        self.addCleanup(c.stop, 2.0)
        self.assertEqual(collect(c, "login_ok", "failed")[-1].kind, "login_ok")

    def test_TLS_서버에_TLS_없이_접속하면_실패한다(self):
        c = started(ServerSettings(host="127.0.0.1", port=self.srv.port, tls=False), uid(), hello_timeout=0.4)
        self.addCleanup(c.stop, 2.0)
        ev = collect(c, "failed", "login_ok", timeout=6.0)
        self.assertEqual(ev[-1].kind, "failed")
        self.assertEqual(ev[-1].get("phase"), "login")

    def test_TLS_없는_서버에_TLS_로_접속하면_tls_failed(self):
        with RunningServer(roomy_config(), tls=False) as plain:
            st = ServerSettings(host="127.0.0.1", port=plain.port, tls=True)
            c = started(st, uid(), connect_timeout=1.5)
            self.addCleanup(c.stop, 2.0)
            ev = collect(c, "failed", "login_ok", timeout=6.0)
            self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("tls_failed", "login"))

    # ---- 예비 지문 ----

    def test_주_지문이_틀려도_예비_지문이_맞으면_로그인된다(self):
        wrong = "0" * 64
        c = started(self.settings(fingerprint=f"{wrong},{self.srv.fingerprint}"), uid())
        self.addCleanup(c.stop, 2.0)
        self.assertEqual(collect(c, "login_ok", "failed")[-1].kind, "login_ok")

    def test_예비_지문이_앞에_있어도_로그인된다(self):
        c = started(self.settings(fingerprint=f"{self.srv.fingerprint},{'0' * 64}"), uid())
        self.addCleanup(c.stop, 2.0)
        self.assertEqual(collect(c, "login_ok", "failed")[-1].kind, "login_ok")

    def test_지문이_모두_다르면_비밀번호를_보내지_않고_끊는다(self):
        name = uid()
        a, b = "0" * 64, "1" * 64
        c = started(self.settings(fingerprint=f"{a},{b}"), name)
        self.addCleanup(c.stop, 2.0)
        ev = collect(c, "failed", "login_ok")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("pin_mismatch", "login"))
        self.assertEqual(ev[-1].get("data")["expected"], a)             # 알리는 지문은 주 지문 하나
        ref = RefClient(self.srv.port, fingerprint=self.srv.fingerprint).connect()
        try:
            ref.recv()      # hello
            self.assertTrue(ref.login(name, PASSWORD)["created"])       # 서버는 로그인 요청을 받지 못했다
        finally:
            ref.close()

    # ---- TLS 1.3 만 받는다 ----

    def test_TLS_1_2_까지만_되는_서버에는_접속하지_않는다(self):
        """서버(또는 중간 장치)가 1.2 로 내리자고 해도 비밀번호를 보내지 않고 tls_failed 로 끝낸다."""
        with tempfile.TemporaryDirectory() as tmp:
            cert, key, fp = tlsutil.ensure_cert(tmp)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(cert, key)
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            self.addCleanup(listener.close)
            port = listener.getsockname()[1]

            def serve():
                listener.settimeout(8)
                try:
                    raw, _ = listener.accept()
                except OSError:
                    return
                try:
                    ctx.wrap_socket(raw, server_side=True).close()
                except (ssl.SSLError, OSError):
                    pass            # 클라이언트가 1.3 만 받으니 핸드셰이크가 실패하는 것이 정상이다
                finally:
                    raw.close()

            t = threading.Thread(target=serve, daemon=True)
            t.start()
            c = started(ServerSettings(host="127.0.0.1", port=port, fingerprint=fp), uid(), connect_timeout=3.0)
            self.addCleanup(c.stop, 2.0)
            ev = collect(c, "failed", "login_ok", timeout=8.0)
            self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("tls_failed", "login"))
            t.join(8)

    def test_실제_서버와는_TLS_1_3_으로_맺어진다(self):
        """접속이 성공했을 때 협상된 버전을 직접 본다 (최소 버전을 올렸을 뿐 아니라 실제로 1.3 이 쓰이는지)."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", self.srv.port), timeout=5) as raw:
            with ctx.wrap_socket(raw) as s:
                self.assertEqual(s.version(), "TLSv1.3")


# ---------------------------------------------------------------- 가짜 서버

class FakeConn:
    """가짜 서버 쪽 연결 하나. 클라이언트가 보낸 메시지를 모으고 원하는 대로 보낸다."""

    def __init__(self, sock):
        self.sock = sock
        self.buf = b""
        self.received = []
        self.closed = False         # 클라이언트가 연결을 닫았다

    def send(self, msg):
        self.sock.sendall(wire.encode(msg))

    def send_slowly(self, msg, chunk=1):
        data = wire.encode(msg)
        for i in range(0, len(data), chunk):
            self.sock.sendall(data[i:i + chunk])
            time.sleep(0.002)

    def send_raw(self, data):
        self.sock.sendall(data)

    def read_msg(self, timeout=3.0):
        """클라이언트가 보낸 메시지 하나. 시간이 지나거나 닫히면 None."""
        end = time.monotonic() + timeout
        while True:
            if len(self.buf) >= 4:
                n = wire.parse_header(self.buf[:4])
                if len(self.buf) >= 4 + n:
                    msg = wire.decode_body(self.buf[4:4 + n])
                    self.buf = self.buf[4 + n:]
                    self.received.append(msg)
                    return msg
            remaining = end - time.monotonic()
            if remaining <= 0:
                return None
            self.sock.settimeout(remaining)
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                return None
            except OSError:
                self.closed = True
                return None
            if not chunk:
                self.closed = True
                return None
            self.buf += chunk

    def hold(self, seconds=10.0):
        """클라이언트가 닫을 때까지(또는 seconds 가 지날 때까지) 붙잡고, 들어오는 메시지를 received 에 모은다 (답하지는 않는다)."""
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self.closed:
            self.read_msg(0.2)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class FakeServer:
    """대본(함수 목록)대로 연결을 하나씩 받는다. 대본이 끝나면 더 받지 않는다."""

    def __init__(self, *scripts):
        self.scripts = scripts
        self.conns = []
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        for script in self.scripts:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            c = FakeConn(sock)
            self.conns.append(c)
            try:
                script(c)
            except (OSError, wire.FrameError):
                pass
            finally:
                c.close()
        self.listener.close()

    def close(self):
        try:
            self.listener.close()
        except OSError:
            pass

    def settings(self):
        return ServerSettings(host="127.0.0.1", port=self.port, tls=False)


def hello(c, **kw):
    msg = {"type": "hello", "v": 1, "max_frame": 65536, "login_timeout": 10.0, "idle_timeout": 45.0, "ping_interval": 15.0}
    msg.update(kw)
    c.send(msg)


def accept_login(c, created=False):
    m = c.read_msg()
    c.send({"type": "login_ok", "v": 1, "id": m["id"], "created": created, "rid": m.get("rid")})
    return m


def script_login_then(after):
    """hello -> login 을 받아 login_ok -> after(c)."""
    def run(c):
        hello(c)
        accept_login(c)
        after(c)
    return run


def script_login_then_close(c):
    hello(c)
    accept_login(c)


def script_login_then_hold(c):
    hello(c)
    accept_login(c)
    c.hold()


def script_hello_then_close(c):
    hello(c)


class FakeServerTests(unittest.TestCase):
    def fake(self, *scripts):
        srv = FakeServer(*scripts)
        self.addCleanup(srv.close)
        return srv

    def conn(self, srv, user="alice_1", password=PASSWORD, **kw):
        c = started(srv.settings(), user, password, **kw)
        self.addCleanup(c.stop, 2.0)
        return c

    # ----- 접속 순서 -----

    def test_서버의_프로토콜_버전을_지원하지_않으면_비밀번호를_보내지_않는다(self):
        srv = self.fake(lambda c: (hello(c, v=2), c.read_msg(0.5)))
        c = self.conn(srv)
        ev = collect(c, "failed", "login_ok")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("unsupported_version", "login"))
        self.assertEqual(ev[-1].get("data")["server_version"], 2)
        self.assertEqual(ev[-1].get("data")["supported"], [1])
        srv.thread.join(3)
        self.assertEqual(srv.conns[0].received, [], "비밀번호가 담긴 login 을 보내면 안 된다")

    def test_hello_가_오지_않으면_실패한다(self):
        srv = self.fake(lambda c: c.hold(3.0))
        c = self.conn(srv, hello_timeout=0.4)
        ev = collect(c, "failed", "login_ok")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("hello_timeout", "login"))

    def test_hello_대신_에러로_거절하면_그_코드로_실패한다(self):
        srv = self.fake(lambda c: c.send({"type": "error", "code": "server_busy", "message": "가득 참"}))
        ev = collect(self.conn(srv), "failed", "login_ok")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("server_busy", "login"))

    def test_hello_가_아닌_메시지로_시작하면_실패한다(self):
        srv = self.fake(lambda c: c.send({"type": "pong"}))
        ev = collect(self.conn(srv), "failed", "login_ok")
        self.assertEqual(ev[-1].get("code"), "protocol_error")

    def test_프레임이_조각나서_와도_읽는다(self):
        srv = self.fake(lambda c: (c.send_slowly({"type": "hello", "v": 1, "max_frame": 65536, "ping_interval": 15.0}),
                                   accept_login(c), c.hold()))
        c = self.conn(srv)
        self.assertEqual(collect(c, "login_ok", "failed")[-1].kind, "login_ok")

    def test_잘못된_프레임은_bad_frame(self):
        srv = self.fake(lambda c: c.send_raw(b"\x00\x00\x00\x00"))
        ev = collect(self.conn(srv), "failed", "login_ok")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("bad_frame", "login"))

    def test_hello_가_알려_준_최대_크기를_넘는_프레임은_거부한다(self):
        srv = self.fake(lambda c: (hello(c, max_frame=1024), accept_login(c), c.send_raw((5000).to_bytes(4, "big"))))
        ev = collect(self.conn(srv), "failed")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("bad_frame", "online"))

    def test_로그인_요청의_모양(self):
        srv = self.fake(script_login_then_hold)
        c = self.conn(srv, "Alice_1", "pässwörd 한글 ok")
        collect(c, "login_ok")
        srv.conns[0].sock.settimeout(1)
        login = srv.conns[0].received[0]
        self.assertEqual({k: login[k] for k in ("type", "v", "id", "password")},
                         {"type": "login", "v": 1, "id": "Alice_1", "password": "pässwörd 한글 ok"})
        self.assertIsInstance(login["rid"], int)

    def test_알려_주는_created_가_참일_때만_참이다(self):
        def script(c):
            hello(c)
            m = c.read_msg()
            c.send({"type": "login_ok", "v": 1, "id": m["id"], "created": "yes", "rid": m["rid"]})
            c.hold()
        ev = collect(self.conn(self.fake(script)), "login_ok")
        self.assertIs(ev[-1].get("created"), False)

    def test_모르는_서버_메시지는_message_로_나온다(self):
        srv = self.fake(script_login_then(lambda c: (c.send({"type": "room_list", "rooms": []}), c.hold())))
        ev = collect(self.conn(srv), "message", "failed")
        self.assertEqual((ev[-1].kind, ev[-1].get("msg")), ("message", {"type": "room_list", "rooms": []}))

    # ----- ping -----

    def test_ping_에_pong_이_안_오면_끊긴_것으로_본다(self):
        def silent(c):
            hello(c, ping_interval=0.3)
            accept_login(c)
            c.hold(5.0)         # ping 을 받아도 답하지 않는다
        srv = self.fake(silent)
        c = self.conn(srv, backoff_first=30.0, min_ping_interval=0.1)
        t0 = time.monotonic()
        ev = collect(c, "lost", "failed", timeout=5.0)
        self.assertEqual((ev[-1].kind, ev[-1].get("code")), ("lost", "ping_timeout"))
        self.assertTrue(0.5 < time.monotonic() - t0 < 2.5)      # 0.3초 뒤 ping, 그 뒤 0.3초 안에 pong 이 없다
        self.assertEqual(srv.conns[0].received[-1]["type"], "ping")

    def test_ping_간격이_너무_짧게_와도_기본_하한_1초_밑으로는_보내지_않는다(self):
        def script(c):
            hello(c, ping_interval=0.01)
            accept_login(c)
            c.hold(2.0)
        srv = self.fake(script)
        self.conn(srv)                              # min_ping_interval 을 낮추지 않은 기본값
        time.sleep(1.5)
        pings = [m for m in srv.conns[0].received if m.get("type") == "ping"]
        self.assertGreaterEqual(len(pings), 1)      # 보내긴 한다 (1초 뒤)
        self.assertLessEqual(len(pings), 2)         # 0.01초 간격이면 수십 개가 와야 한다. 하한(1초)이 지켜졌다

    def test_ping_하한은_바꿀_수_있다(self):
        def script(c):
            hello(c, ping_interval=0.01)
            accept_login(c)
            for _ in range(3):                      # pong 으로 답해 주면 하한만큼 간격으로 계속 보낸다
                m = c.read_msg(1.0)
                c.send({"type": "pong", "rid": m["rid"]})
            c.hold(1.0)
        srv = self.fake(script)
        c = self.conn(srv, min_ping_interval=0.15)
        collect(c, "login_ok")
        t0 = time.monotonic()
        for _ in range(3):
            collect(c, "pong", timeout=2.0)
        self.assertTrue(0.3 < time.monotonic() - t0 < 1.5)      # 0.15초 간격으로 세 번

    # ----- 재접속 -----

    def test_로그인한_뒤_끊기면_저장해_둔_자격으로_다시_접속한다(self):
        srv = self.fake(script_login_then_close, script_login_then_hold)
        c = self.conn(srv, "bob_2", "my password 123", backoff_first=0.05)
        ev = collect(c, "login_ok")
        self.assertFalse(ev[-1].get("reconnected"))
        ev = collect(c, "lost")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("retry_in")), ("connection_closed", 0.05))
        ev = collect(c, "login_ok")
        self.assertEqual(kinds(ev), ["connecting", "login_ok"])
        self.assertEqual((ev[0].get("attempt"), ev[0].get("reconnect")), (2, True))
        self.assertTrue(ev[1].get("reconnected"))
        first, second = (x.received[0] for x in srv.conns)
        self.assertEqual((second["id"], second["password"]), ("bob_2", "my password 123"))
        self.assertEqual(first["password"], second["password"])

    def test_재접속_간격은_두_배씩_늘고_상한에서_멈춘다(self):
        srv = self.fake(script_login_then_close, script_hello_then_close, script_hello_then_close, script_hello_then_close,
                        script_login_then_hold)
        c = self.conn(srv, backoff_first=0.05, backoff_max=0.2)
        waits = []
        end = time.monotonic() + 10
        while time.monotonic() < end:
            ev = collect(c, "lost", "login_ok", "failed")
            if ev[-1].kind == "lost":
                waits.append(ev[-1].get("retry_in"))
            elif ev[-1].kind == "login_ok":
                if ev[-1].get("reconnected"):
                    break               # 마지막 대본이 받아 준 재접속
            else:
                self.fail(f"뜻밖의 이벤트: {ev[-1]}")
        # 첫 끊김은 로그인 직후라 간격이 처음 값으로 되돌아가 있고, 연속 실패마다 두 배가 되며 상한(0.2)에서 멈춘다
        self.assertEqual(waits, [0.05, 0.1, 0.2, 0.2])

    def test_다시_로그인하면_간격이_처음으로_돌아간다(self):
        srv = self.fake(script_login_then_close, script_hello_then_close, script_login_then_close, script_login_then_hold)
        c = self.conn(srv, backoff_first=0.05, backoff_max=1.0)
        waits = []
        logins = 0
        while logins < 3:
            ev = collect(c, "lost", "login_ok", "failed")
            if ev[-1].kind == "lost":
                waits.append(ev[-1].get("retry_in"))
            elif ev[-1].kind == "login_ok":
                logins += 1
            else:
                self.fail(f"뜻밖의 이벤트: {ev[-1]}")
        self.assertEqual(waits, [0.05, 0.1, 0.05])      # 세 번째는 두 번째 로그인 성공으로 되돌아간 값이다

    def test_다시_접속하다_자격이_거부되면_더_시도하지_않는다(self):
        def reject(c):
            hello(c)
            c.read_msg()
            c.send({"type": "error", "code": "wrong_password", "message": "x"})
        srv = self.fake(script_login_then_close, reject, script_login_then_hold)
        c = self.conn(srv, backoff_first=0.05)
        ev = collect(c, "failed")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("wrong_password", "online"))
        no_more_events(self, c, 0.5)
        self.assertEqual(len(srv.conns), 2, "세 번째 접속은 없어야 한다")

    def test_kicked_는_알리고_다시_접속하지_않는다(self):
        srv = self.fake(script_login_then(lambda c: c.send({"type": "kicked", "reason": "login_elsewhere"})), script_login_then_hold)
        c = self.conn(srv, backoff_first=0.05)
        ev = collect(c, "kicked")
        self.assertEqual(ev[-1].get("reason"), "login_elsewhere")
        no_more_events(self, c, 0.5)
        self.assertEqual(len(srv.conns), 1)

    def test_서버가_닫히는_에러를_보내면_그_코드가_끊김의_이유다(self):
        srv = self.fake(script_login_then(lambda c: c.send({"type": "error", "code": "idle_timeout", "message": "x"})),
                        script_login_then_hold)
        c = self.conn(srv, backoff_first=0.05)
        ev = collect(c, "lost")
        self.assertEqual(ev[-1].get("code"), "idle_timeout")
        self.assertNotIn("message", kinds(ev), "닫히는 에러는 message 로 따로 알리지 않는다")

    def test_클라이언트_버그성_에러는_다시_접속하지_않는다(self):
        for code in ("bad_message", "unknown_type", "too_many_errors", "already_logged_in", "bad_json"):
            with self.subTest(code=code):
                srv = self.fake(script_login_then(lambda c, code=code: c.send({"type": "error", "code": code, "message": "x"})),
                                script_login_then_hold)
                c = self.conn(srv, backoff_first=0.05)
                ev = collect(c, "failed", "lost")
                self.assertEqual((ev[-1].kind, ev[-1].get("code")), ("failed", code))
                no_more_events(self, c, 0.3)

    def test_server_busy_는_5초_이상_기다린다(self):
        def busy(c):
            c.send({"type": "error", "code": "server_busy", "message": "x"})
        srv = self.fake(script_login_then_close, busy)
        c = self.conn(srv, backoff_first=0.05)
        collect(c, "login_ok")
        collect(c, "lost")                                  # 첫 끊김 (연결이 닫힘)
        ev = collect(c, "lost")                             # server_busy
        self.assertEqual((ev[-1].get("code"), ev[-1].get("retry_in")), ("server_busy", 5.0))
        t0 = time.monotonic()
        c.stop(2.0)                                         # 기다리는 중에 멈추면 바로 끝난다
        self.assertEqual(collect(c, "closed")[-1].kind, "closed")
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_too_many_failures_는_retry_after_만큼_기다린다(self):
        def blocked(c):
            c.send({"type": "error", "code": "too_many_failures", "message": "x", "retry_after": 7.2})
        srv = self.fake(script_login_then_close, blocked)
        c = self.conn(srv, backoff_first=0.05)
        collect(c, "login_ok")
        collect(c, "lost")
        ev = collect(c, "lost")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("retry_in")), ("too_many_failures", 7.2))

    def test_로그인_전_실패는_다시_시도하지_않는다(self):
        srv = self.fake(script_hello_then_close, script_login_then_hold)
        c = self.conn(srv, backoff_first=0.05)
        ev = collect(c, "failed", "login_ok")
        self.assertEqual((ev[-1].get("code"), ev[-1].get("phase")), ("connection_closed", "login"))
        no_more_events(self, c, 0.4)
        self.assertEqual(len(srv.conns), 1)

    def test_재접속을_기다리는_중에_stop_하면_closed(self):
        srv = self.fake(script_login_then_close)
        c = self.conn(srv, backoff_first=30.0)
        collect(c, "login_ok")
        collect(c, "lost")
        c.stop(2.0)
        self.assertEqual(collect(c, "closed", timeout=2.0)[-1].kind, "closed")
        self.assertFalse(c.alive)

    def test_이벤트에_비밀번호가_없다(self):
        secret = "s3cret pass phrase!"
        srv = self.fake(script_login_then_close, script_login_then_hold)
        c = self.conn(srv, "carol_3", secret, backoff_first=0.05)
        ev = collect(c, "login_ok") + collect(c, "lost") + collect(c, "login_ok")
        c.stop(2.0)
        ev += collect(c, "closed")
        self.assertNotIn(secret, repr([(e.kind, e.data) for e in ev]))

    def test_끝나면_비밀번호를_지운다(self):
        srv = self.fake(script_hello_then_close)
        c = self.conn(srv, backoff_first=0.05)
        collect(c, "failed")
        c._thread.join(2)
        self.assertIsNone(c._creds)


if __name__ == "__main__":
    unittest.main()
