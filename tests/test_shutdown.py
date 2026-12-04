"""서버를 멈출 때의 동작 시험: 접속이 열린 채로 멈춰도 깨끗이 끝나는지, 실제 실행 파일이 종료 신호에 반응하는지.
실행: python3 -m unittest discover -s tests
"""
import gc
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import support
from support import RunningServer
from hub import Config

SERVER_DIR = support.SERVER_DIR
NEEDS_OPENSSL = unittest.skipUnless(shutil.which("openssl"), "인증서를 만들려면 openssl 이 필요함")


def roomy():
    return Config(max_conns_per_addr=64, max_conns=128, create_limit=1000, fail_limit=1000)


class StopWithOpenConnectionsTests(unittest.TestCase):
    """접속이 열려 있고 로그인 처리가 도는 도중에 서버를 멈춰도 asyncio 가 경고를 남기지 않아야 한다.
    (Windows 에서 'Task was destroyed but it is pending!' 로 보고된 문제. 리눅스에서도 평문 모드에서 재현된다)"""

    def _stop_many_times(self, tls, rounds):
        unraisable = []
        stop_times = []
        old_hook = sys.unraisablehook
        sys.unraisablehook = lambda u: unraisable.append(f"{u.exc_type.__name__}: {u.exc_value}")
        try:
            with self.assertNoLogs("asyncio", level="WARNING"):  # DEBUG 의 'Using selector' 소음은 제외
                for i in range(rounds):
                    srv = RunningServer(roomy(), tls=tls).start()
                    clients = [srv.client() for _ in range(6)]
                    for c in clients[:3]:
                        c.recv()
                    for n, c in enumerate(clients[:2]):  # 해시 계산이 도는 도중에 멈추는 경우
                        c.send({"type": "login", "v": 1, "id": f"stop_{i}_{n}", "password": "Password-1"})
                    t0 = time.perf_counter()
                    srv.stop()
                    stop_times.append(time.perf_counter() - t0)
                    for c in clients:
                        c.close()
                    gc.collect()
        finally:
            sys.unraisablehook = old_hook
        self.assertEqual(unraisable, [], "정리되지 않은 연결이 가비지 컬렉션에서 오류를 냄")
        # 접속은 받았지만 처리가 아직 시작되지 않은 연결을 놓치면 그 연결이 열려 있어 정지가 10초 제한까지 늘어난다.
        self.assertLess(max(stop_times), 2.0, f"서버 정지가 오래 걸림: {max(stop_times):.1f}초")

    def test_평문_모드(self):
        self._stop_many_times(tls=False, rounds=12)

    @NEEDS_OPENSSL
    def test_TLS_모드(self):
        self._stop_many_times(tls=True, rounds=6)

    @NEEDS_OPENSSL
    def test_가만히_있는_접속자가_있어도_정지는_금방_끝난다(self):
        # 접속자가 TLS 종료 인사에 답하지 않아도(가만히 있어도) ssl_shutdown_timeout(5초)을 기다리지 않아야 한다.
        import time
        for tls in (True, False):
            with self.subTest(tls=tls):
                srv = RunningServer(roomy(), tls=tls).start()
                clients = [srv.client() for _ in range(5)]
                for c in clients:
                    c.recv()
                t0 = time.perf_counter()
                srv.stop()
                elapsed = time.perf_counter() - t0
                for c in clients:
                    c.close()
                self.assertLess(elapsed, 1.5, f"서버 정지가 {elapsed:.1f}초 걸림")


class ServerStopContractTests(unittest.TestCase):
    """Server.stop() 의 약속: 반환했을 때 서버가 만든 작업이 하나도 남아 있지 않다.
    (RunningServer.stop() 은 남은 작업을 따로 정리해 주기 때문에, 그 도움 없이 Server.stop() 만으로 시험한다)"""

    def test_stop_이_돌아오면_서버가_만든_작업이_남지_않는다(self):
        import asyncio
        import tempfile
        import accounts
        import machine_server
        from common import wire

        async def scenario(late_connections):
            with tempfile.TemporaryDirectory() as d:
                store = accounts.AccountStore(os.path.join(d, "a.sqlite3"))
                try:
                    server = machine_server.Server(store, roomy(), None, "127.0.0.1", 0, logger=lambda _: None)
                    await server.start()
                    conns = [await asyncio.open_connection("127.0.0.1", server.port) for _ in range(5)]
                    for n, (_, w) in enumerate(conns[:2]):  # 로그인(해시 계산)이 진행 중인 연결
                        w.write(wire.encode({"type": "login", "v": 1, "id": f"c_{n}_{late_connections}", "password": "Password-1"}))
                        await w.drain()
                    if late_connections:  # 접속은 받았지만 서버가 아직 처리를 시작하지 못한 연결을 만든다
                        extra = [asyncio.ensure_future(asyncio.open_connection("127.0.0.1", server.port)) for _ in range(4)]
                    await server.stop()
                    me = asyncio.current_task()
                    leftover = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
                    handlers = list(server._handlers)
                    if late_connections:
                        for e in extra:
                            e.cancel()
                        await asyncio.gather(*extra, return_exceptions=True)
                    for _, w in conns:
                        w.close()
                    return leftover, handlers
                finally:
                    store.close()

        for late in (False, True):
            with self.subTest(늦게_접속한_연결=late):
                leftover, handlers = asyncio.run(scenario(late))
                self.assertEqual(handlers, [], "연결 처리 작업이 남음")
                names = [t.get_coro().__qualname__ for t in leftover]
                self.assertEqual(names, [], f"서버가 만든 작업이 남음: {names}")


def _start_cli(extra_code="", args=None, wait_for=r"\[SERVER STARTED\] tcp \S+:(\d+)"):
    """machine_server 를 별도 프로세스로 띄운다(포트 0). wait_for 정규식에 맞는 로그 줄이 나올 때까지 기다리고
    (프로세스, 포트, 읽은 줄들, 데이터 폴더)를 돌려준다. 기본은 시작 완료 로그이고, 포트는 그 줄에서 읽는다."""
    code = (
        "import asyncio, sys\n"
        f"sys.path.insert(0, {SERVER_DIR!r})\n"
        f"{extra_code}\n"
        "import machine_server\n"
        "sys.exit(machine_server.main(sys.argv[1:]))\n"
    )
    data_dir = tempfile.mkdtemp(prefix="mm-cli-")
    # -I 는 PYTHONUTF8 같은 환경변수를 무시해서 자식의 출력 인코딩이 그 PC 의 로케일(윈도우는 cp949)을 따른다. 읽는 쪽과 어긋나지 않게 둘 다 UTF-8 로 못 박는다.
    argv = [sys.executable, "-I", "-X", "utf8", "-c", code, "--no-tls", "--port", "0", "--data-dir", data_dir] + (args or [])
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    port = None
    lines = []
    while True:
        line = proc.stdout.readline()
        if not line:
            break
        lines.append(line)
        m = re.search(wait_for, line)
        if m:
            port = int(m.group(1)) if m.groups() else None
            break
    return proc, port, lines, data_dir


@unittest.skipIf(os.name == "nt", "POSIX 신호로 시험한다")
class CliSignalTests(unittest.TestCase):
    def finish(self, proc, sig, data_dir):
        self.addCleanup(shutil.rmtree, data_dir, True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        proc.send_signal(sig)
        out = proc.stdout.read()
        code = proc.wait(timeout=20)
        return code, out

    def test_SIGTERM_과_SIGINT_로_깨끗이_종료한다(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig=sig.name):
                proc, port, lines, data_dir = _start_cli()
                self.assertIsNotNone(port, "".join(lines))
                code, out = self.finish(proc, sig, data_dir)
                self.assertEqual(code, 0, out)
                self.assertIn("[SERVER STOPPING]", out)
                self.assertNotIn("Traceback", out)

    def test_종료할_때_DB_를_닫고_자원_경고가_없다(self):
        """계정 DB 와 대표 모델 DB 를 닫지 않으면 sqlite3 가 ResourceWarning 을 낸다 (경고를 항상 보이게 해서 확인한다)."""
        proc, port, lines, data_dir = _start_cli(extra_code="import warnings; warnings.simplefilter('always', ResourceWarning)")
        self.assertIsNotNone(port, "".join(lines))
        code, out = self.finish(proc, signal.SIGTERM, data_dir)
        out = "".join(lines) + out
        self.assertEqual(code, 0, out)
        self.assertNotIn("ResourceWarning", out)
        self.assertNotIn("unclosed", out)
        self.assertIn("대표 모델 0개", out)  # 대표 모델 DB 를 열었다

    def test_시작할_때_워커_연결을_확인해_로그에_남긴다(self):
        proc, port, lines, data_dir = _start_cli(args=["--worker-socket", os.path.join(tempfile.gettempdir(), "mm-no-such-worker.sock")],
                                                 wait_for=r"경기 워커에 닿지 못했습니다")
        self.assertTrue(any("경기 워커에 닿지 못했습니다" in line for line in lines), "".join(lines))  # 워커가 없어도 서버는 뜬다
        code, out = self.finish(proc, signal.SIGTERM, data_dir)
        self.assertEqual(code, 0, out)
        with support.FakeRaceWorker() as worker:
            proc, port, lines, data_dir = _start_cli(args=["--worker-socket", worker.path], wait_for=r"\[WORKER\] 연결 확인")
            self.assertTrue(any("[WORKER] 연결 확인" in line for line in lines), "".join(lines))
            code, out = self.finish(proc, signal.SIGTERM, data_dir)
            self.assertEqual(code, 0, out)

    def test_시작_로그보다_앞에서_종료_신호를_받아도_깨끗이_끝난다(self):
        # 서비스 관리자가 시작 직후 곧바로 중지하는 경우. 종료 신호 처리를 시작 완료 로그 뒤에 준비하면 이 사이에 온 신호로 기본 동작(즉사)을 한다.
        # 시작 완료 로그보다 앞에 찍히는 줄("TLS 없이 실행")을 보자마자 신호를 보내 이 구간을 결정적으로 시험한다.
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig=sig.name):
                proc, _, lines, data_dir = _start_cli(wait_for=r"TLS 없이 실행합니다")
                self.assertTrue(any("TLS 없이 실행합니다" in l for l in lines), "".join(lines))
                code, out = self.finish(proc, sig, data_dir)
                self.assertEqual(code, 0, "".join(lines) + out)
                self.assertNotIn("Traceback", out)

    def test_Windows_처럼_add_signal_handler_가_지원되지_않아도_시작되고_종료된다(self):
        # Windows 의 asyncio 는 loop.add_signal_handler 가 NotImplementedError 를 낸다. 리눅스에서 같은 상황을 만들어 시험한다.
        patch = (
            "def _nope(self, *a, **k):\n"
            "    raise NotImplementedError\n"
            "asyncio.unix_events._UnixSelectorEventLoop.add_signal_handler = _nope\n"
        )
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig.name):
                proc, port, lines, data_dir = _start_cli(patch)
                self.assertIsNotNone(port, "".join(lines))
                code, out = self.finish(proc, sig, data_dir)
                self.assertEqual(code, 0, out)
                self.assertIn("[SERVER STOPPING]", out)
                self.assertNotIn("Traceback", out)

    def test_시작_실패_메시지에_예외_이름이_보인다(self):
        # 메시지가 빈 예외(NotImplementedError 등)도 원인을 알 수 있어야 한다.
        patch = (
            "def _boom(*a, **k):\n"
            "    raise NotImplementedError\n"
            "asyncio.run = _boom\n"
        )
        proc, port, lines, data_dir = _start_cli(patch)
        self.addCleanup(shutil.rmtree, data_dir, True)
        self.addCleanup(proc.stdout.close)
        out = "".join(lines) + proc.stdout.read()
        code = proc.wait(timeout=20)
        self.assertEqual(code, 2, out)
        self.assertIn("NotImplementedError", out)


if __name__ == "__main__":
    unittest.main()
