"""접속 이름(SNI)의 문과 이중 인증서(docs/PROTOCOL.md "접속 이름")를 **진짜 서버**(실제 TCP 소켓, 진짜 TLS)에서 단계마다 본다.
- off/A/B/C 각 단계에서 누가 접속되고 누가 인증서도 받지 못하고 닫히는가: 이름 없는 접속(스캔, 옛 클라이언트), 옛 이름, 새 이름.
  접속하는 쪽은 **실제 코드**를 쓴다: 런처의 UpdateConnection(launcher/connection.py), 클라이언트의 Connection(client/net), 점검 도구(probe_server.py).
- 요약 로그 `[SNI]`(분당 한 줄, 주소와 새 지문을 적지 않음).
- 실제 실행 파일(machine_server.py)을 --tls-next-dir, --sni-phase 로 띄워 로그에 새 지문이 없는지, 단계를 바꿔 다시 시작해도 되는지, 잘못된 플래그를 거절하는지.
실행: python3 -m unittest discover -s tests -p "test_sni_gate_e2e.py"   (openssl 이 필요하다)
"""
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import support
from support import RefClient, RunningServer

from client.net.settings import ServerSettings
from common import sniname
from launcher.connection import LauncherError, PinMismatch, UpdateConnection

import test_client_connection as base
from test_client_connection import NEEDS_OPENSSL, collect, roomy_config, started, uid
from test_client_sni import tls12_server_bytes
from test_tlsgate import client_hello_with_bad_name

sys.path.insert(0, os.path.join(support.ROOT_DIR, "tools", "package"))
import probe_server  # noqa: E402

# 단계 -> 누가 접속되는가 (C-37 의 표). 이름 없음(스캔, 이름을 보내지 않는 옛 클라이언트), 옛 지문의 이름(옛 클라이언트와 런처가 보낸다), 새 지문의 이름(새 exe)
WHO_CONNECTS = {
    "off": {"none": True, "old": True, "new": False},   # off 는 새 이름에도 옛 인증서를 준다: 새 지문을 고정한 클라이언트는 지문이 달라 접속하지 못한다(문 없음)
    "A": {"none": True, "old": True, "new": True},
    "B": {"none": False, "old": True, "new": True},
    "C": {"none": False, "old": False, "new": True},
}


def launcher_connects(srv, fingerprint):
    """런처의 UpdateConnection 이 접속해서 hello 까지 받는가 (지문에서 만든 이름을 보낸다)."""
    conn = UpdateConnection("127.0.0.1", srv.port, fingerprint, timeout=5.0)
    try:
        conn.connect()
        return True
    except (LauncherError, OSError, EOFError):
        return False
    finally:
        conn.close()


def nameless_connects(srv, fingerprint):
    """이름을 보내지 않는 접속(RefClient: 스캔 서비스, 이름을 보내지 않는 옛 클라이언트)이 접속되는가."""
    try:
        c = RefClient(srv.port, fingerprint=fingerprint).connect()
    except Exception:
        return False
    c.close()
    return True


class PhaseTests:
    """단계 하나의 시험(믹스인). PHASE 에 단계를 적고 서버는 클래스마다 하나."""
    PHASE = "off"

    @classmethod
    def setUpClass(cls):
        cls.srv = RunningServer(roomy_config(), tls=True, sni_phase=cls.PHASE, next_tls=True).start()
        cls.old_fp, cls.new_fp = cls.srv.fingerprint, cls.srv.next_fingerprint
        cls.who = WHO_CONNECTS[cls.PHASE]

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_런처의_접속(self):
        self.assertEqual(launcher_connects(self.srv, self.old_fp), self.who["old"], "옛 지문(옛 이름)")
        self.assertEqual(launcher_connects(self.srv, self.new_fp), self.who["new"], "새 지문(새 이름)")

    def test_이름을_보내지_않는_접속(self):
        self.assertEqual(nameless_connects(self.srv, self.old_fp), self.who["none"])

    def test_닫힐_때는_인증서가_한_바이트도_나가지_않는다(self):
        """TLS 1.2 는 인증서가 평문으로 와서 새는지 바이트로 볼 수 있다."""
        names = {"none": None, "old": sniname.sni_for(self.old_fp), "new": sniname.sni_for(self.new_fp)}
        for kind, name in names.items():
            with self.subTest(이름=kind):
                got = tls12_server_bytes(self.srv.port, name)
                if kind == "new" and self.PHASE == "off":
                    self.assertTrue(got)                     # off: 문이 없어서 옛 인증서를 준다
                elif kind == "new" or self.who[kind]:
                    self.assertTrue(got, "접속되는 이름인데 서버가 아무것도 보내지 않았다")
                else:
                    self.assertEqual(got, b"")

    def test_모르는_이름은_off_가_아니면_닫는다(self):
        got = tls12_server_bytes(self.srv.port, "mm-" + "e" * 32 + ".invalid")
        if self.PHASE == "off":
            self.assertTrue(got)
        else:
            self.assertEqual(got, b"")

    def test_클라이언트_프로그램의_접속(self):
        """클라이언트의 실제 Connection 은 고정한 지문에서 만든 이름을 보낸다. 로그인까지 된다."""
        for kind, fp in (("old", self.old_fp), ("new", self.new_fp)):
            with self.subTest(지문=kind):
                c = started(ServerSettings(host="127.0.0.1", port=self.srv.port, tls=True, fingerprint=fp), uid())
                self.addCleanup(c.stop, 2.0)
                last = collect(c, "login_ok", "failed")[-1]
                self.assertEqual(last.kind == "login_ok", self.who[kind], (kind, last.kind, last.get("code")))

    def test_점검_도구가_단계를_맞게_알려_준다(self):
        def run(fp, *args):
            lines = []
            code = probe_server.main([f"127.0.0.1:{self.srv.port}", fp, *args], out=lines.append)
            return code, "\n".join(lines)
        self.assertEqual(run(self.old_fp)[0] == 0, self.who["old"])
        self.assertEqual(run(self.new_fp)[0] == 0, self.who["new"])
        self.assertEqual(run(self.old_fp, "--no-sni", "--expect", "cert")[0] == 0, self.who["none"])
        self.assertEqual(run(self.new_fp, "--no-sni", "--expect", "closed")[0] == 0, not self.who["none"])


@NEEDS_OPENSSL
class PhaseOffTests(PhaseTests, unittest.TestCase):
    PHASE = "off"


@NEEDS_OPENSSL
class PhaseATests(PhaseTests, unittest.TestCase):
    PHASE = "A"


@NEEDS_OPENSSL
class PhaseBTests(PhaseTests, unittest.TestCase):
    PHASE = "B"


@NEEDS_OPENSSL
class PhaseCTests(PhaseTests, unittest.TestCase):
    PHASE = "C"


@NEEDS_OPENSSL
class LauncherEdgeTests(unittest.TestCase):
    def test_이상한_지문을_가진_런처는_이름_없이_접속하고_지문_불일치로_끊긴다(self):
        """지문에서 이름을 만들 수 없으면(ValueError) 예외로 죽지 않고 이름 없이 접속한다. 이 서버는 문이 없어서 TLS 는 되고, 지문이 달라 끊긴다."""
        srv = RunningServer(roomy_config(), tls=True).start()
        try:
            for bad in ("zz", "", "0" * 63):
                with self.subTest(지문=bad):
                    conn = UpdateConnection("127.0.0.1", srv.port, bad, timeout=5.0)
                    with self.assertRaises(PinMismatch):
                        conn.connect()
                    conn.close()
        finally:
            srv.stop()


@NEEDS_OPENSSL
class SummaryLogTests(unittest.TestCase):
    def test_분당_한_줄로_이름의_종류별_접속_수를_남긴다(self):
        srv = RunningServer(roomy_config(), tls=True, sni_phase="B", next_tls=True, sni_log_interval=0.2).start()
        try:
            nameless_connects(srv, srv.fingerprint)           # 이름 없음 (닫힘) x2
            nameless_connects(srv, srv.fingerprint)
            launcher_connects(srv, srv.fingerprint)           # 옛 이름 x1
            launcher_connects(srv, srv.next_fingerprint)      # 새 이름 x1
            tls12_server_bytes(srv.port, "localhost")         # 모르는 이름 x1
            deadline = time.monotonic() + 5
            lines = []
            while time.monotonic() < deadline and sum(1 for _ in lines) == 0:
                time.sleep(0.05)
                lines = [l for l in srv.logs if l.startswith("[SNI]")]
            self.assertTrue(lines, srv.logs[-5:])
            self.assertEqual(lines[0], "[SNI] 이름 없음 2, 옛 이름 1, 새 이름 1, 모르는 이름 1 (단계 B)")
            time.sleep(0.6)                                   # 센 것이 없는 구간에는 줄을 남기지 않는다
            self.assertEqual(len([l for l in srv.logs if l.startswith("[SNI]")]), 1)
            self.assertNotIn("127.0.0.1", lines[0])           # 요약 줄에는 주소를 적지 않는다 (접속된 연결의 [CONNECTED] 줄과 다르다)
            self.assertNotIn(srv.next_fingerprint, "\n".join(srv.logs))   # 새 지문은 어떤 줄에도 없다
        finally:
            srv.stop()


# ---------------------------------------------------------------- 실제 실행 파일 (서비스가 실행하는 것과 같은 모양)

SERVER_PY = os.path.join(support.SERVER_DIR, "machine_server.py")


def start_cli(data_dir, *args):
    argv = [sys.executable, "-I", "-X", "utf8", SERVER_PY, "--port", "0", "--data-dir", data_dir, "--worker-socket", os.path.join(data_dir, "none.sock"), *args]
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    lines, port = [], None
    while True:
        line = proc.stdout.readline()
        if not line:
            break
        lines.append(line)
        m = re.search(r"\[SERVER STARTED\] tcp \S+:(\d+)", line)
        if m:
            port = int(m.group(1))
            break
    return proc, port, lines


def stop_cli(proc):
    proc.send_signal(signal.SIGTERM)
    out = proc.stdout.read()
    proc.wait(timeout=20)
    proc.stdout.close()
    return out


@NEEDS_OPENSSL
@unittest.skipIf(os.name == "nt", "POSIX 신호로 끈다")
class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mm-sni-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.next_dir = os.path.join(self.tmp, "tls-next")

    def read(self, *parts):
        with open(os.path.join(*parts), encoding="ascii") as f:
            return f.read().strip()

    def probe(self, port, fp, *args):
        lines = []
        return probe_server.main([f"127.0.0.1:{port}", fp, *args], out=lines.append)

    def test_실제_실행_파일이_단계_A_로_뜨고_새_지문을_로그에_적지_않는다(self):
        proc, port, lines = start_cli(self.tmp, "--tls-next-dir", self.next_dir, "--sni-phase", "A")
        try:
            self.assertIsNotNone(port, "".join(lines))
            old_fp, new_fp = self.read(self.tmp, "tls", "fingerprint.txt"), self.read(self.next_dir, "fingerprint.txt")
            self.assertNotEqual(old_fp, new_fp)
            self.assertEqual(self.probe(port, old_fp), 0)                                  # 옛 클라이언트(옛 이름)
            self.assertEqual(self.probe(port, new_fp), 0)                                  # 새 exe(새 이름)
            self.assertEqual(self.probe(port, old_fp, "--no-sni", "--expect", "cert"), 0)   # A: 이름 없는 스캔은 아직 옛 인증서를 얻는다
        finally:
            out = stop_cli(proc)
        text = "".join(lines) + out
        self.assertIn(f"[TLS] 인증서 지문(SHA-256): {old_fp}", text)                          # 옛 지문은 지금까지처럼 적는다
        self.assertNotIn(new_fp, text, "새 인증서의 지문이 로그에 있다")
        self.assertIn("새 인증서를 만들었습니다", text)
        self.assertIn("접속 이름(SNI) 단계 A", text)
        self.assertNotIn("Traceback", text)

    def test_단계를_B_로_올렸다가_A_로_되돌려_다시_시작할_수_있다(self):
        proc, port, lines = start_cli(self.tmp, "--tls-next-dir", self.next_dir, "--sni-phase", "A")
        stop_cli(proc)
        old_fp, new_fp = self.read(self.tmp, "tls", "fingerprint.txt"), self.read(self.next_dir, "fingerprint.txt")
        proc, port, lines = start_cli(self.tmp, "--tls-next-dir", self.next_dir, "--sni-phase", "b")   # 소문자도 받는다
        try:
            self.assertIsNotNone(port, "".join(lines))
            self.assertIn("새 인증서를 읽었습니다", "".join(lines))                           # 두 번째부터는 있는 것을 쓴다
            self.assertEqual(self.read(self.next_dir, "fingerprint.txt"), new_fp)             # 다시 시작해도 새 지문이 같다
            self.assertEqual(self.probe(port, old_fp, "--no-sni", "--expect", "closed"), 0)   # B: 이름 없는 접속은 닫는다
            self.assertEqual(self.probe(port, old_fp), 0)                                     # 옛 이름은 접속된다
            self.assertEqual(self.probe(port, new_fp), 0)
        finally:
            stop_cli(proc)
        proc, port, lines = start_cli(self.tmp, "--tls-next-dir", self.next_dir, "--sni-phase", "A")   # 되돌리기
        try:
            self.assertEqual(self.probe(port, old_fp, "--no-sni", "--expect", "cert"), 0)
        finally:
            stop_cli(proc)

    def test_플래그가_없으면_지금과_같다(self):
        """기본(--sni-phase off, --tls-next-dir 없음): 문 없음. 이름이 없어도 접속된다."""
        proc, port, lines = start_cli(self.tmp)
        try:
            self.assertIsNotNone(port, "".join(lines))
            old_fp = self.read(self.tmp, "tls", "fingerprint.txt")
            self.assertEqual(self.probe(port, old_fp), 0)
            self.assertEqual(self.probe(port, old_fp, "--no-sni", "--expect", "cert"), 0)
            self.assertFalse(os.path.exists(self.next_dir))
        finally:
            out = stop_cli(proc)
        self.assertIn("접속 이름(SNI) 단계 off", "".join(lines) + out)

    def test_ASCII_가_아닌_접속_이름은_닫히고_로그에_예외_글을_남기지_않는다(self):
        """망가진 스캐너가 보낸 이름. 파이썬이 콜백 전에 읽지 못해 그 접속은 닫히는데, 예외 글이 로그에 새면 안 된다. 서버는 계속 접속을 받는다."""
        proc, port, lines = start_cli(self.tmp, "--tls-next-dir", self.next_dir, "--sni-phase", "A")
        try:
            self.assertIsNotNone(port, "".join(lines))
            old_fp = self.read(self.tmp, "tls", "fingerprint.txt")
            for _ in range(3):
                with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
                    raw.sendall(client_hello_with_bad_name())
                    raw.settimeout(2)
                    try:
                        data = raw.recv(65536)
                    except OSError:
                        data = b""
                    self.assertLess(len(data), 20, "인증서가 나가면 안 된다")
            self.assertEqual(self.probe(port, old_fp), 0, "그 뒤에도 정상 접속이 된다")
        finally:
            out = stop_cli(proc)
        self.assertNotIn("Exception ignored", out)
        self.assertNotIn("Traceback", out)
        self.assertNotIn("UnicodeDecodeError", out)

    def test_단계_R_로_뜨고_예비_지문을_로그에_적지_않는다(self):
        """실제 실행 파일을 --tls-spare-dir 과 --sni-phase R 로 띄운다(C-49 C). 예비 인증서는 시험이 만들어 두고, 서버는 읽기만 한다."""
        import tlsutil
        spare_dir = os.path.join(self.tmp, "tls-spare")
        spare_fp = tlsutil.ensure_cert(spare_dir)[2]                      # 운영에서는 사용자 PC 에서 만들어 올린다
        before = sorted(os.listdir(spare_dir))
        proc, port, lines = start_cli(self.tmp, "--tls-next-dir", self.next_dir, "--tls-spare-dir", spare_dir, "--sni-phase", "R")
        try:
            self.assertIsNotNone(port, "".join(lines))
            new_fp = self.read(self.next_dir, "fingerprint.txt")
            self.assertEqual(self.probe(port, f"{new_fp},{spare_fp}"), 0, "주,예비 지문 목록으로 접속된다(서버는 예비 인증서를 낸다)")
        finally:
            out = stop_cli(proc)
        log = "".join(lines) + out
        self.assertIn("접속 이름(SNI) 단계 R", log)
        self.assertIn("예비 인증서를 읽었습니다", log)
        self.assertNotIn(spare_fp, log, "예비 지문은 로그에 적지 않는다")
        self.assertNotIn(new_fp, log, "새 지문도 적지 않는다")
        self.assertEqual(sorted(os.listdir(spare_dir)), before, "서버가 예비 폴더에 아무것도 쓰지 않았다")

    def test_예비_폴더에_인증서가_없으면_만들지_않고_시작을_거절한다(self):
        spare_dir = os.path.join(self.tmp, "no-spare")
        r = subprocess.run([sys.executable, "-I", "-X", "utf8", SERVER_PY, "--port", "0", "--data-dir", self.tmp, "--tls-next-dir", self.next_dir,
                            "--tls-spare-dir", spare_dir, "--sni-phase", "R"], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("만들지 않습니다", r.stdout + r.stderr)
        self.assertFalse(os.path.exists(spare_dir), "서버가 예비 인증서(개인키)를 만들면 안 된다")

    def test_min_tls_1_3_이_로그에_나오고_1_2_로만_접속하면_닫힌다(self):
        import tlsutil
        proc, port, lines = start_cli(self.tmp, "--min-tls", "1.3")
        try:
            self.assertIsNotNone(port, "".join(lines))
            fp = self.read(self.tmp, "tls", "fingerprint.txt")
            self.assertEqual(self.probe(port, fp), 0)
            lines12 = []
            self.assertNotEqual(probe_server.main([f"127.0.0.1:{port}", fp, "--tls12-only"], out=lines12.append), 0, "\n".join(lines12))
        finally:
            out = stop_cli(proc)
        self.assertIn("최소 버전 TLS 1.3", "".join(lines) + out)

    def test_잘못된_플래그는_시작을_거절한다(self):
        for args in (["--sni-phase", "A"],                                       # 새 인증서 폴더 없이 A
                     ["--sni-phase", "D", "--tls-next-dir", self.next_dir],      # 모르는 단계
                     ["--no-tls", "--sni-phase", "off", "--tls-next-dir", self.next_dir],   # TLS 없이
                     ["--sni-phase", "R", "--tls-next-dir", self.next_dir],                 # 예비 인증서 폴더 없이 R
                     ["--tls-spare-dir", os.path.join(self.tmp, "s")],                      # 새 인증서 폴더 없이 예비
                     ["--min-tls", "1.1"]):                                                  # 모르는 TLS 버전
            with self.subTest(args=args):
                r = subprocess.run([sys.executable, "-I", "-X", "utf8", SERVER_PY, "--port", "0", "--data-dir", self.tmp, *args],
                                   capture_output=True, text=True, encoding="utf-8", timeout=30)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertNotIn("Traceback", r.stderr)
        self.assertFalse(os.path.exists(self.next_dir), "거절했는데 새 인증서가 만들어졌다")


if __name__ == "__main__":
    unittest.main()
