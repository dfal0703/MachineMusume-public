"""통합 테스트: 실제 TCP + TLS 로 서버를 띄우고 참고 클라이언트(support.RefClient)로 접속한다.
실행: python3 -m unittest discover -s tests    (인증서 생성에 openssl 이 필요하다)
"""
import json
import os
import shutil
import socket
import stat
import statistics
import struct
import tempfile
import threading
import time
import unittest

import support
from support import PinMismatch, RefClient, RunningServer
from hub import Config
from common import wire

NEEDS_OPENSSL = unittest.skipUnless(shutil.which("openssl"), "인증서를 만들려면 openssl 이 필요함")
_counter = iter(range(1, 10 ** 6))


def uid():
    """테스트마다 겹치지 않는 아이디."""
    return f"user_{next(_counter)}"


def roomy_config(**kw):
    base = dict(max_conns_per_addr=64, max_conns=128, create_limit=1000, fail_limit=1000)
    base.update(kw)
    return Config(**base)


@NEEDS_OPENSSL
class TlsBasicsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = RunningServer(roomy_config()).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def connect(self):
        c = self.srv.client()
        self.addCleanup(c.close)
        return c

    def test_접속하면_hello가_온다(self):
        hello = self.connect().recv()
        self.assertEqual(hello["type"], "hello")
        self.assertEqual(hello["v"], 1)
        self.assertEqual(hello["max_frame"], wire.MAX_FRAME)
        self.assertEqual((hello["login_timeout"], hello["idle_timeout"], hello["ping_interval"]), (10.0, 45.0, 15.0))

    def test_가입_후_다시_로그인(self):
        name = uid()
        c = self.connect()
        c.recv()
        self.assertEqual(c.login(name, "Password-1"), {"type": "login_ok", "v": 1, "id": name, "created": True})
        c.close()
        c2 = self.connect()
        c2.recv()
        self.assertEqual(c2.login(name.upper(), "Password-1")["created"], False)  # 대문자로 쳐도 같은 계정

    def test_틀린_비밀번호와_rid(self):
        name = uid()
        c = self.connect()
        c.recv()
        c.login(name, "Password-1")
        c2 = self.connect()
        c2.recv()
        e = c2.login(name, "Wrong-pass-1", rid="r1")
        self.assertEqual((e["type"], e["code"], e["rid"]), ("error", "wrong_password", "r1"))
        self.assertEqual(c2.login(name, "Password-1")["type"], "login_ok")  # 같은 연결에서 다시 시도

    def test_로그인_전후_ping(self):
        c = self.connect()
        c.recv()
        c.send({"type": "ping", "rid": 1})
        self.assertEqual(c.recv(), {"type": "pong", "rid": 1})
        c.login(uid(), "Password-1")
        c.send({"type": "ping"})
        self.assertEqual(c.recv(), {"type": "pong"})

    def test_지문이_다르면_접속을_거부한다(self):
        with self.assertRaises(PinMismatch):
            RefClient(self.srv.port, fingerprint="0" * 64).connect()
        with self.assertRaises(PinMismatch):
            RefClient(self.srv.port, fingerprint=None).connect()
        self.connect().recv()  # 서버는 멀쩡하다

    def test_지문은_파일과_접속한_인증서가_같다(self):
        with open(os.path.join(self.srv.data_dir, "tls", "fingerprint.txt")) as f:
            self.assertEqual(f.read().strip(), self.srv.fingerprint)
        self.assertRegex(self.srv.fingerprint, r"^[0-9a-f]{64}$")

    def test_TLS가_아닌_연결은_받아주지_않는다(self):
        raw = socket.create_connection(("127.0.0.1", self.srv.port), timeout=3)
        self.addCleanup(raw.close)
        raw.sendall(wire.encode({"type": "ping"}))
        data = b""
        try:
            while True:
                chunk = raw.recv(4096)
                if not chunk:
                    break
                data += chunk
        except (ConnectionResetError, socket.timeout):
            pass
        self.assertNotIn(b"pong", data)
        self.assertNotIn(b"hello", data)
        self.connect().recv()  # 서버는 멀쩡하다

    def test_같은_아이디로_다시_로그인하면_옛_연결이_쫓겨난다(self):
        name = uid()
        c1 = self.connect()
        c1.recv()
        c1.login(name, "Password-1")
        c2 = self.connect()
        c2.recv()
        self.assertEqual(c2.login(name, "Password-1")["type"], "login_ok")
        self.assertEqual(c1.recv_all_until_eof(), [{"type": "kicked", "reason": "login_elsewhere"}])
        c2.send({"type": "ping"})
        self.assertEqual(c2.recv(), {"type": "pong"})  # 새 연결은 계속 살아 있다

    def test_로그에_비밀번호가_남지_않는다(self):
        secret = "SECRET-do-not-log-4242"
        name = uid()
        c = self.connect()
        c.recv()
        c.login(name, secret)
        c2 = self.connect()
        c2.recv()
        c2.login(name, secret + "x")  # 틀린 시도도 로그에 남지만 비밀번호는 없어야 한다
        c.close()
        c2.close()
        time.sleep(0.2)
        text = "\n".join(self.srv.logs)
        self.assertIn(name, text)
        self.assertNotIn(secret, text)

    def test_한_바이트씩_조각내어_보내도_된다(self):
        c = self.connect()
        c.recv()
        data = wire.encode({"type": "login", "v": 1, "id": uid(), "password": "Password-1", "rid": 9})
        for i in range(len(data)):
            c.send_raw(data[i:i + 1])
            time.sleep(0.001)
        self.assertEqual(c.recv()["rid"], 9)

    def test_여러_메시지를_한꺼번에_보내도_된다(self):
        c = self.connect()
        c.recv()
        c.send_raw(b"".join(wire.encode({"type": "ping", "rid": i}) for i in range(5)))
        self.assertEqual([c.recv()["rid"] for _ in range(5)], [0, 1, 2, 3, 4])

    def test_최대_크기_프레임은_받고_한_바이트라도_넘으면_닫는다(self):
        c = self.connect()
        c.recv()
        base = len(json.dumps({"type": "ping", "pad": ""}, separators=(",", ":")))
        body = json.dumps({"type": "ping", "pad": "x" * (wire.MAX_FRAME - base)}, separators=(",", ":")).encode()
        self.assertEqual(len(body), wire.MAX_FRAME)
        c.send_raw(struct.pack(">I", len(body)) + body)
        self.assertEqual(c.recv(), {"type": "pong"})
        for too_big in (wire.MAX_FRAME + 1, 2 ** 31, 2 ** 32 - 1):
            c2 = self.connect()
            c2.recv()
            c2.send_raw(struct.pack(">I", too_big))  # 본문은 보내지 않는다: 서버가 본문을 기다리지 않고 거절해야 한다
            msgs = c2.recv_all_until_eof()
            self.assertEqual([m["code"] for m in msgs], ["bad_frame"], too_big)

    def test_잘못된_프레임은_에러_후_닫힌다(self):
        cases = {
            "길이 0": (struct.pack(">I", 0), "bad_frame"),
            "JSON 아님": (struct.pack(">I", 7) + b"not json", "bad_json"),
            "배열": (struct.pack(">I", 5) + b"[1,2]", "bad_json"),
            "UTF-8 아님": (struct.pack(">I", 4) + b"\xff\xfe\xfd\xfc", "bad_json"),
            "NaN": (struct.pack(">I", 8) + b'{"a":NaN}', "bad_json"),
        }
        for name, (raw, code) in cases.items():
            with self.subTest(name):
                c = self.connect()
                c.recv()
                c.send_raw(raw)
                self.assertEqual([m["code"] for m in c.recv_all_until_eof()], [code])

    def test_쓰레기_바이트를_보내도_서버는_산다(self):
        for junk in (b"\x00" * 64, os.urandom(300), b"GET / HTTP/1.1\r\n\r\n"):
            c = self.connect()
            c.recv()
            c.send_raw(junk)
            c.is_closed(2.0)
        self.connect().recv()

    def test_동시에_여러_명이_가입해도_된다(self):
        names = [uid() for _ in range(8)]
        results, errors = {}, []
        barrier = threading.Barrier(len(names))

        def worker(n):
            try:
                c = self.srv.client()
                c.recv()
                barrier.wait()
                results[n] = c.login(n, "Password-1")
                c.close()
            except Exception as e:  # noqa
                errors.append(repr(e))

        threads = [threading.Thread(target=worker, args=(n,)) for n in names]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(errors, [])
        self.assertTrue(all(r["type"] == "login_ok" and r["created"] for r in results.values()), results)
        self.assertEqual(len(results), len(names))

    def test_로그인_중에도_다른_연결의_ping에_바로_답한다(self):
        # 해시 계산(약 70ms)이 이벤트 루프를 막으면 다른 연결의 응답이 그만큼 늦어진다.
        idle = self.connect()
        idle.recv()
        idle.login(uid(), "Password-1")
        stop = threading.Event()

        def hammer():
            while not stop.is_set():
                c = self.srv.client()
                c.recv()
                c.login(uid(), "Password-1")
                c.close()

        threads = [threading.Thread(target=hammer) for _ in range(3)]
        for t in threads:
            t.start()
        try:
            latencies = []
            for _ in range(30):
                t0 = time.perf_counter()
                idle.send({"type": "ping"})
                idle.recv()
                latencies.append(time.perf_counter() - t0)
                time.sleep(0.02)
        finally:
            stop.set()
            for t in threads:
                t.join(30)
        # 해시를 스레드에서 돌리면 중앙값이 1~2ms. 이벤트 루프에서 직접 돌리면 50~110ms 가 된다(실측).
        # 순간적인 CPU 지연에 흔들리지 않게 최악이 아니라 중앙값으로 판단한다.
        median = statistics.median(latencies)
        self.assertLess(median, 0.03, f"로그인 처리 중 ping 응답이 느림: 중앙값 {median * 1000:.0f}ms, 최악 {max(latencies) * 1000:.0f}ms")

    def test_상대가_끊으면_서버_장부에서_바로_사라진다(self):
        # idle_timeout(기본 45초)이 정리해 주기 전에, 끊김 자체가 Hub 에 전달되어 장부가 비워져야 한다.
        # (안 그러면 끊긴 접속이 한참 '접속 중'으로 남아 같은 IP 의 동시 연결 한도를 갉아먹는다)
        with RunningServer(roomy_config()) as srv:
            clients = []
            for i in range(5):
                c = srv.client()
                c.recv()
                if i < 3:
                    c.login(uid(), "Password-1")
                clients.append(c)
            self.assertEqual(srv.on_loop(srv.server.hub.conn_count), 5)
            self.assertEqual(len(srv.on_loop(srv.server.hub.online_users)), 3)
            for c in clients:
                c.close()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and srv.on_loop(srv.server.hub.conn_count) != 0:
                time.sleep(0.05)
            self.assertEqual(srv.on_loop(srv.server.hub.conn_count), 0)
            self.assertEqual(srv.on_loop(srv.server.hub.online_users), [])

    @unittest.skipIf(os.name == "nt", "Windows 는 POSIX 파일 권한 비트를 쓰지 않는다")
    def test_데이터_파일의_권한(self):
        d = self.srv.data_dir
        def mode(p):
            return stat.S_IMODE(os.stat(p).st_mode)
        self.assertEqual(mode(os.path.join(d, "tls", "server.key")), 0o600)
        self.assertEqual(mode(os.path.join(d, "accounts.sqlite3")), 0o600)
        self.assertEqual(mode(os.path.join(d, "tls")), 0o700)


@NEEDS_OPENSSL
class RestartTests(unittest.TestCase):
    def test_재시작해도_계정과_인증서_지문이_그대로다(self):
        with tempfile.TemporaryDirectory() as d:
            s1 = RunningServer(roomy_config(), data_dir=d).start()
            try:
                fp1 = s1.fingerprint
                c = s1.client()
                c.recv()
                self.assertTrue(c.login("persist_user", "Password-1")["created"])
                c.close()
            finally:
                s1.stop()
            s2 = RunningServer(roomy_config(), data_dir=d).start()
            try:
                self.assertEqual(s2.fingerprint, fp1)
                c = s2.client()
                c.recv()
                self.assertEqual(c.login("persist_user", "Password-1")["created"], False)
                c.close()
                c = s2.client()
                c.recv()
                self.assertEqual(c.login("persist_user", "Wrong-pass-1")["code"], "wrong_password")
                c.close()
            finally:
                s2.stop()


@NEEDS_OPENSSL
class TimeoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = RunningServer(roomy_config(login_timeout=0.6, idle_timeout=0.8), tick_interval=0.05).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_로그인하지_않으면_닫힌다(self):
        c = self.srv.client()
        self.addCleanup(c.close)
        c.recv()
        msgs = c.recv_all_until_eof()
        self.assertEqual([m["code"] for m in msgs], ["login_timeout"])

    def test_헤더를_반만_보내고_멈춰도_닫힌다(self):
        c = self.srv.client()
        self.addCleanup(c.close)
        c.recv()
        c.send_raw(b"\x00\x00")  # 프레임 헤더 4바이트 중 2바이트만
        self.assertEqual([m["code"] for m in c.recv_all_until_eof()], ["login_timeout"])

    def test_로그인_뒤_조용하면_닫히고_ping을_보내면_유지된다(self):
        quiet = self.srv.client()
        alive = self.srv.client()
        self.addCleanup(quiet.close)
        self.addCleanup(alive.close)
        quiet.recv()
        alive.recv()
        quiet.login(uid(), "Password-1")
        alive.login(uid(), "Password-1")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:  # 제한(0.8초)의 두 배 넘게 ping 으로 버틴다
            alive.send({"type": "ping"})
            self.assertEqual(alive.recv(), {"type": "pong"})
            time.sleep(0.25)
        self.assertEqual([m["code"] for m in quiet.recv_all_until_eof()], ["idle_timeout"])

    def test_시간_초과로_닫힌_아이디는_바로_다시_로그인할_수_있다(self):
        name = uid()
        c = self.srv.client()
        self.addCleanup(c.close)
        c.recv()
        c.login(name, "Password-1")
        c.recv_all_until_eof()  # idle_timeout 으로 닫힐 때까지
        c2 = self.srv.client()
        self.addCleanup(c2.close)
        c2.recv()
        self.assertEqual(c2.login(name, "Password-1")["created"], False)


@NEEDS_OPENSSL
class BruteForceTests(unittest.TestCase):
    def test_비밀번호를_계속_틀리면_그_IP는_막힌다(self):
        with RunningServer(roomy_config(fail_limit=3, block_time=60.0)) as srv:
            victim = uid()
            c = srv.client()
            c.recv()
            c.login(victim, "Password-1")
            c.close()
            c = srv.client()
            self.addCleanup(c.close)
            c.recv()
            self.assertEqual(c.login(victim, "Wrong-pass-1")["code"], "wrong_password")
            self.assertEqual(c.login(victim, "Wrong-pass-2")["code"], "wrong_password")
            e = c.login(victim, "Wrong-pass-3")
            self.assertEqual((e["code"], e["retry_after"]), ("too_many_failures", 60))
            self.assertEqual(c.recv_all_until_eof(), [])  # 에러 뒤 연결이 닫힌다
            # 맞는 비밀번호로도 새 연결에서는 막혀 있다
            c2 = srv.client()
            c2.recv()
            self.assertEqual(c2.login(victim, "Password-1")["code"], "too_many_failures")
            c2.close()

    def test_새_계정_만들기_속도_제한(self):
        with RunningServer(roomy_config(create_limit=2)) as srv:
            names = [uid() for _ in range(4)]
            results = []
            for name in names:  # 같은 IP(127.0.0.1)에서 새 아이디 4개를 만들어 본다
                c = srv.client()
                c.recv()
                results.append(c.login(name, "Password-1"))
                c.close()
            self.assertEqual([r["type"] for r in results], ["login_ok", "login_ok", "error", "error"])
            self.assertEqual([r.get("code") for r in results[2:]], ["register_limited", "register_limited"])
            # 이미 있는 계정으로 로그인은 계속 된다
            c = srv.client()
            c.recv()
            self.assertEqual(c.login(names[0], "Password-1")["created"], False)
            c.close()


class NoTlsTests(unittest.TestCase):
    def test_TLS_없이도_같은_프로토콜로_동작한다(self):
        with RunningServer(roomy_config(), tls=False) as srv:
            c = srv.client()
            self.addCleanup(c.close)
            self.assertEqual(c.recv()["type"], "hello")
            self.assertEqual(c.login(uid(), "Password-1")["type"], "login_ok")


if __name__ == "__main__":
    unittest.main()
