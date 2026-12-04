"""machine_server.py 단위 테스트: 소켓 없이 확인할 수 있는 껍데기 규칙. 실제 TCP/TLS 는 tests/test_integration.py 에서 시험한다.
실행: cd server && python3 -m unittest
"""
import os
import unittest

import machine_server  # 저장소 루트를 import 경로에 넣어 준다
from common import wire


class ResolveHostTests(unittest.TestCase):
    def test_기본_주소(self):
        self.assertEqual(machine_server.resolve_host(None, no_tls=False), "0.0.0.0")
        self.assertEqual(machine_server.resolve_host(None, no_tls=True), "127.0.0.1")

    def test_TLS를_쓰면_어느_주소든_열_수_있다(self):
        for host in ("0.0.0.0", "192.168.0.111", "::", "127.0.0.1"):
            self.assertEqual(machine_server.resolve_host(host, no_tls=False), host)

    def test_TLS_없이는_루프백에만_열_수_있다(self):
        for host in ("127.0.0.1", "127.5.5.5", "::1", "localhost"):
            self.assertEqual(machine_server.resolve_host(host, no_tls=True), host)

    def test_TLS_없이_바깥에_열려_하면_거부(self):
        for host in ("0.0.0.0", "::", "192.168.0.111", "203.0.113.5", "example.com", ""):
            with self.assertRaises(ValueError, msg=host):
                machine_server.resolve_host(host, no_tls=True)

    def test_인자_기본값(self):
        args = machine_server.parse_args([])
        self.assertEqual(args.port, 7979)
        self.assertFalse(args.no_tls)
        self.assertTrue(args.data_dir.endswith(os.path.join("server", "data")))

    def test_접속_이름_단계_인자(self):
        args = machine_server.parse_args([])
        self.assertEqual((args.sni_phase, args.tls_next_dir), ("off", None))            # 기본은 지금과 같다
        for given, want in (("off", "off"), ("A", "A"), ("b", "B"), ("C", "C")):          # A~C 는 대소문자를 가리지 않는다
            self.assertEqual(machine_server.parse_args(["--sni-phase", given, "--tls-next-dir", "/x"]).sni_phase, want)
        self.assertEqual(machine_server.parse_args(["--tls-next-dir", "/x"]).sni_phase, "off")   # 새 인증서만 읽어 두고 문은 열지 않는다

    def test_잘못된_접속_이름_인자는_시작_전에_거절한다(self):
        import contextlib
        import io
        for argv in (["--sni-phase", "A"], ["--sni-phase", "D", "--tls-next-dir", "/x"], ["--no-tls", "--tls-next-dir", "/x"], ["--no-tls", "--sni-phase", "B", "--tls-next-dir", "/x"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    machine_server.parse_args(argv)
                self.assertEqual(cm.exception.code, 2)

    def test_회전_예비_인증서와_최소_TLS_인자(self):
        args = machine_server.parse_args([])
        self.assertEqual((args.min_tls, args.tls_spare_dir), ("1.3", None))                # 기본은 1.3
        self.assertEqual((args.open_register, machine_server.parse_args(["--open-register"]).open_register), (False, True))  # 가입은 기본 닫힘
        self.assertEqual(machine_server.parse_args(["--min-tls", "1.2"]).min_tls, "1.2")
        self.assertEqual(machine_server.parse_args(["--min-tls", "1.3"]).min_tls, "1.3")
        ok = machine_server.parse_args(["--tls-next-dir", "/n", "--tls-spare-dir", "/s", "--sni-phase", "r"])
        self.assertEqual((ok.sni_phase, ok.tls_spare_dir), ("R", "/s"))                    # R 은 대소문자를 가리지 않는다
        self.assertEqual(machine_server.parse_args(["--tls-next-dir", "/n", "--tls-spare-dir", "/s"]).sni_phase, "off")   # 예비만 읽어 두고 문은 열지 않는다

    def test_잘못된_회전_인자는_시작_전에_거절한다(self):
        import contextlib
        import io
        for argv in (["--sni-phase", "R", "--tls-next-dir", "/n"],                       # 예비 인증서 폴더 없이 R
                     ["--tls-spare-dir", "/s"],                                          # 새 인증서 폴더 없이 예비
                     ["--min-tls", "1.1"], ["--min-tls", "1.4"],                         # 모르는 버전
                     ["--no-tls", "--min-tls", "1.2"], ["--no-tls", "--tls-spare-dir", "/s"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    machine_server.parse_args(argv)
                self.assertEqual(cm.exception.code, 2)

    def test_main_은_바깥에_TLS_없이_열려는_시도를_시작_전에_거절한다(self):
        self.assertEqual(machine_server.main(["--no-tls", "--host", "0.0.0.0", "--port", "0"]), 2)


class StartOptionsTests(unittest.TestCase):
    def test_reuse_address_를_직접_켜지_않는다(self):
        # asyncio 의 기본값은 POSIX 에서 True, Windows 에서 False 다. Windows 의 SO_REUSEADDR 는 다른 프로세스가 같은 포트를
        # 가로채게 허용하므로 명시적으로 True 를 넘기면 안 된다. (리눅스에서는 동작으로 구분할 수 없어 호출 인자를 확인한다)
        import asyncio
        from unittest import mock

        seen = {}

        async def fake_start_server(*args, **kwargs):
            seen.update(kwargs)
            raise ConnectionAbortedError("여기서 멈춘다")

        server = machine_server.Server(store=object(), logger=lambda _: None, port=0)
        with mock.patch.object(asyncio, "start_server", fake_start_server):
            with self.assertRaises(ConnectionAbortedError):
                asyncio.run(server.start())
        self.assertNotIn("reuse_address", seen)


class FakeTransport:
    def __init__(self, buffered):
        self.buffered = buffered
        self.aborted = False

    def get_write_buffer_size(self):
        return self.buffered

    def abort(self):
        self.aborted = True


class FakeWriter:
    def __init__(self, buffered=0):
        self.transport = FakeTransport(buffered)
        self.written = []
        self.closed = False

    def write(self, data):
        self.written.append(data)

    def close(self):
        self.closed = True


class LateConnectionTests(unittest.TestCase):
    def test_정지가_시작된_뒤에_처리가_시작된_연결은_받지_않고_바로_끊는다(self):
        # stop() 이 열린 연결 목록을 만든 뒤에 처리가 시작된 연결이 취소 대상에서 빠져 열린 채 남으면,
        # wait_closed() 가 그 연결을 기다리느라 정지가 10초 제한까지 늘어난다. (실제로 겪은 문제)
        # 타이밍에 기대지 않고 정지 표시를 세운 서버의 _handle 을 직접 부른다.
        import asyncio
        server = machine_server.Server(store=object(), logger=lambda _: None)
        server._stopping = True
        w = FakeWriter()
        asyncio.run(server._handle(reader=None, writer=w))
        self.assertTrue(w.transport.aborted)
        self.assertEqual(server._writers, {})       # 장부에 올리지 않는다
        self.assertEqual(server.hub.conn_count(), 0)  # Hub 에도 알리지 않는다


class SendTests(unittest.TestCase):
    def make(self, writer):
        logs = []
        server = machine_server.Server(store=object(), logger=logs.append)
        server._writers[1] = writer
        server._addrs[1] = "1.2.3.4"
        return server, logs

    def test_정상적으로_프레임을_쓴다(self):
        w = FakeWriter()
        server, _ = self.make(w)
        server._send(1, {"type": "pong"})
        self.assertEqual(w.written, [wire.encode({"type": "pong"})])
        self.assertFalse(w.closed)

    def test_상대가_읽지_않아_쓰기_버퍼가_한도를_넘으면_닫는다(self):
        w = FakeWriter(buffered=machine_server.WRITE_BUFFER_LIMIT + 1)
        server, logs = self.make(w)
        server._send(1, {"type": "pong"})
        self.assertTrue(w.closed)
        self.assertIn(1, server._closing)
        self.assertTrue(any("너무 쌓임" in line for line in logs))

    def test_한도_이하면_닫지_않는다(self):
        w = FakeWriter(buffered=machine_server.WRITE_BUFFER_LIMIT)
        server, _ = self.make(w)
        server._send(1, {"type": "pong"})
        self.assertFalse(w.closed)

    def test_닫기로_한_연결에는_더_쓰지_않는다(self):
        w = FakeWriter()
        server, _ = self.make(w)
        server._close(1)
        server._send(1, {"type": "pong"})
        self.assertEqual(w.written, [])

    def test_없는_연결에_보내도_조용히_무시한다(self):
        server, _ = self.make(FakeWriter())
        server._send(99, {"type": "pong"})
        server._close(99)

    def test_에러와_kicked_는_로그에_남고_pong_은_남기지_않는다(self):
        w = FakeWriter()
        server, logs = self.make(w)
        server._send(1, {"type": "pong"})
        self.assertEqual(logs, [])
        server._send(1, {"type": "error", "code": "wrong_password", "message": "x"})
        self.assertEqual(len(logs), 1)
        self.assertIn("wrong_password", logs[0])


if __name__ == "__main__":
    unittest.main()
