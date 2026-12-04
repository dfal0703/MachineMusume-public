"""TLS 접속 이름(SNI) 시험: 클라이언트가 인증서 지문에서 만든 이름을 보내는지, 그리고 **이름을 요구하는 서버**(서버 PC 에 제안한 문, docs/collab/client-to-server.md C-36)가
어떻게 움직이는지를 진짜 서버(RunningServer)에 **참고 구현**을 붙여서 보인다.

참고 구현(`reference_gate`)은 서버 PC 가 `server/tlsutil.py` 에 넣을 것의 본보기다: 이름이 맞지 않으면 인증서를 보내기 전에 연결을 닫는다.
이것이 시험에 있는 이유는 ① 제안한 방식이 실제로 인증서를 내보내지 않는지 ② 이름을 보내지 않는 옛 클라이언트와 런처가 이 문 앞에서 어떻게 되는지 를 증명하기 위해서다.

실행: python3 -m unittest discover -s tests -p "test_client_sni.py"   (openssl 이 필요하다)
"""
import os
import socket
import ssl
import sys
import unittest

import support  # noqa: F401  (경로 설정)
from support import RefClient, RunningServer

from common import sniname
from client.net.settings import ServerSettings

import test_client_connection as base
from test_client_connection import NEEDS_OPENSSL, collect, roomy_config, started, uid


def reference_gate(fingerprint, mode="enforce", seen=None):
    """서버 컨텍스트의 `sni_callback`. mode: "enforce"(이름이 맞지 않으면 끊는다) | "log"(받아 주되 이름을 기록한다) | "off"."""
    expected = sniname.sni_for(fingerprint)

    def callback(sslobj, server_name, ctx):
        if seen is not None:
            seen.append(server_name)
        if mode == "enforce" and server_name != expected:
            return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME        # 핸드셰이크를 여기서 멈춘다: 서버의 인증서는 나가지 않는다
        return None
    return callback


def tls12_server_bytes(port, name):
    """TLS 1.2 로 고정한 ClientHello(이름이 있으면 SNI 포함)를 보내고 서버가 돌려준 바이트를 그대로 받는다 (1.2 는 인증서가 평문으로 오므로 새는지 볼 수 있다)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    obj = ctx.wrap_bio(incoming, outgoing, server_hostname=name)
    try:
        obj.do_handshake()
    except ssl.SSLWantReadError:
        pass
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        sock.sendall(outgoing.read())
        sock.settimeout(1.5)
        data = b""
        try:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        except (socket.timeout, OSError):
            pass
        return data
    finally:
        sock.close()


@NEEDS_OPENSSL
class SniTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = RunningServer(roomy_config(), tls=True).start()
        cls.ctx = cls.srv.server._ssl                 # 서버가 쓰는 TLS 컨텍스트: 시험마다 문(sni_callback)을 달고 뗀다
        with open(cls.srv.data_dir + "/tls/server.crt", encoding="ascii") as f:
            cls.der = ssl.PEM_cert_to_DER_cert(f.read())

    @classmethod
    def tearDownClass(cls):
        cls.ctx.sni_callback = None
        cls.srv.stop()

    def tearDown(self):
        self.ctx.sni_callback = None

    def settings(self, **kw):
        kw.setdefault("fingerprint", self.srv.fingerprint)
        return ServerSettings(host="127.0.0.1", port=self.srv.port, tls=True, **kw)

    def gate(self, mode="enforce"):
        seen = []
        self.ctx.sni_callback = reference_gate(self.srv.fingerprint, mode, seen)
        return seen

    def login(self, settings=None):
        c = started(settings or self.settings(), uid())
        self.addCleanup(c.stop, 2.0)
        return collect(c, "login_ok", "failed")[-1]

    # ----- 클라이언트가 보내는 이름 -----

    def test_클라이언트는_지문에서_만든_이름을_보낸다(self):
        seen = self.gate("log")
        self.assertEqual(self.login().kind, "login_ok")
        self.assertEqual(seen, [sniname.sni_for(self.srv.fingerprint)])

    def test_지문을_대문자나_콜론으로_써도_같은_이름이다(self):
        seen = self.gate("log")
        fp = self.srv.fingerprint.upper()
        colon = ":".join(fp[i:i + 2] for i in range(0, 64, 2))
        self.assertEqual(self.login(self.settings(fingerprint=colon)).kind, "login_ok")
        self.assertEqual(seen, [sniname.sni_for(self.srv.fingerprint)])

    def test_이름을_요구하지_않는_서버는_이름을_무시한다(self):
        """지금의 서버(문 없음)에도 접속된다: 클라이언트를 서버보다 먼저 배포해도 안전하다."""
        self.assertIsNone(self.ctx.sni_callback)
        self.assertEqual(self.login().kind, "login_ok")

    # ----- 문(참고 구현) -----

    def test_이름을_요구하는_서버에도_접속된다(self):
        seen = self.gate("enforce")
        self.assertEqual(self.login().kind, "login_ok")
        self.assertEqual(seen, [sniname.sni_for(self.srv.fingerprint)])

    def test_문은_이름이_없거나_틀린_접속에_인증서를_보내지_않는다(self):
        """인터넷 스캔 서비스는 이름 없이 IP 로 접속한다. 그때 서버가 인증서를 내밀지 않으면 지문을 모을 수 없다."""
        self.gate("enforce")
        for label, name in (("이름 없음", None), ("틀린 이름", "mm-" + "f" * 32 + ".invalid"), ("흔한 이름", "localhost")):
            with self.subTest(label):
                data = tls12_server_bytes(self.srv.port, name)
                self.assertEqual(data, b"", "서버가 아무것도 보내지 않고 닫는다")
                self.assertNotIn(self.der, data)
        ok = tls12_server_bytes(self.srv.port, sniname.sni_for(self.srv.fingerprint))
        self.assertIn(self.der, ok, "대조: 맞는 이름이면 인증서가 (1.2 는 평문으로) 온다")

    def test_문이_없으면_이름이_없어도_인증서를_준다(self):
        """대조군: 지금의 서버는 이름 없는 접속에도 인증서를 내민다(스캔 서비스가 지문을 모을 수 있다)."""
        self.assertIn(self.der, tls12_server_bytes(self.srv.port, None))

    def test_로그_모드는_받아_주되_이름_없는_접속을_센다(self):
        seen = self.gate("log")
        self.assertIn(self.der, tls12_server_bytes(self.srv.port, None))
        self.assertEqual(seen, [None])

    def test_이름을_보내지_않는_옛_클라이언트는_문_앞에서_막힌다(self):
        """**배포 순서의 이유**: 이름을 보내지 않는 클라이언트와 런처(지금까지 나간 모든 것)는 문을 켜는 순간 접속하지 못한다. 그래서 문은 새 클라이언트가 퍼진 뒤에 켠다."""
        self.gate("enforce")
        with self.assertRaises((ssl.SSLError, OSError)):
            RefClient(self.srv.port, fingerprint=self.srv.fingerprint).connect()

    def test_지문이_틀린_클라이언트는_이름도_달라서_pin_mismatch_가_아니라_tls_failed(self):
        self.gate("enforce")
        ev = self.login(self.settings(fingerprint="0" * 64))
        self.assertEqual((ev.kind, ev.get("code")), ("failed", "tls_failed"))
        self.assertIn("EOF", ev.get("data", {}).get("detail", ""), "서버가 인증서도 보내지 않고 닫았다")


# ----------------------------------------------------------------------------------------------------------------------------------------------------------
# 인증서 교체(무중단): 서버가 옛 인증서와 새 인증서를 **함께** 들고, 접속 이름으로 골라 준다 (서버 PC 에 제안, docs/collab/client-to-server.md C-37)
# ----------------------------------------------------------------------------------------------------------------------------------------------------------

PHASES = {
    # 단계: (이름 없음, 옛 이름, 새 이름) -> "old"(옛 인증서) | "new"(새 인증서) | None(인증서 없이 닫음)
    "A": ("old", "old", "new"),        # 이중: 옛 클라이언트도 새 클라이언트도 접속된다. 이름 없는 스캔은 옛 인증서를 얻는다
    "B": (None, "old", "new"),         # 스캔 차단: 이름 없는 접속(스캔, 갱신 못 한 옛 런처)은 닫는다. 이름을 보내는 옛 클라이언트는 아직 접속된다
    "C": (None, None, "new"),          # 옛 인증서 폐기: 새 이름만 받는다
}


def dual_cert_gate(old_fp, new_fp, new_ctx, phase):
    """서버 컨텍스트(옛 인증서)의 `sni_callback`. 새 이름이면 `sslobj.context` 를 새 인증서의 컨텍스트로 바꿔 새 인증서를 내민다."""
    none_rule, old_rule, new_rule = PHASES[phase]
    name_old, name_new = sniname.sni_for(old_fp), sniname.sni_for(new_fp)

    def callback(sslobj, server_name, ctx):
        rule = none_rule if server_name is None else old_rule if server_name == name_old else new_rule if server_name == name_new else None
        if rule is None:
            return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
        if rule == "new":
            sslobj.context = new_ctx
        return None
    return callback


@NEEDS_OPENSSL
class DualCertTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile
        import tlsutil
        cls.srv = RunningServer(roomy_config(), tls=True).start()
        cls.ctx = cls.srv.server._ssl
        cls.old_fp = cls.srv.fingerprint
        cls.tmp = tempfile.TemporaryDirectory()
        cert, key, cls.new_fp = tlsutil.ensure_cert(cls.tmp.name)            # 새 인증서(서버 PC 가 새로 만든 것)
        cls.new_ctx = tlsutil.make_server_context(cert, key)
        with open(cert, encoding="ascii") as f:
            cls.new_der = ssl.PEM_cert_to_DER_cert(f.read())
        with open(cls.srv.data_dir + "/tls/server.crt", encoding="ascii") as f:
            cls.old_der = ssl.PEM_cert_to_DER_cert(f.read())

    @classmethod
    def tearDownClass(cls):
        cls.ctx.sni_callback = None
        cls.srv.stop()
        cls.tmp.cleanup()

    def tearDown(self):
        self.ctx.sni_callback = None

    def phase(self, name):
        self.ctx.sni_callback = dual_cert_gate(self.old_fp, self.new_fp, self.new_ctx, name)

    def connect(self, fingerprint):
        c = started(ServerSettings(host="127.0.0.1", port=self.srv.port, tls=True, fingerprint=fingerprint), uid())
        self.addCleanup(c.stop, 2.0)
        return collect(c, "login_ok", "failed")[-1]

    def scanner_sees(self):
        data = tls12_server_bytes(self.srv.port, None)
        return {"old": self.old_der in data, "new": self.new_der in data, "bytes": len(data)}

    def test_두_인증서는_다르다(self):
        self.assertNotEqual(self.old_fp, self.new_fp)

    def test_A_이중_단계에서_옛_클라이언트와_새_클라이언트가_모두_접속된다(self):
        self.phase("A")
        self.assertEqual(self.connect(self.old_fp).kind, "login_ok", "옛 지문을 고정한 클라이언트(이름은 옛 지문에서 만든 것)")
        self.assertEqual(self.connect(self.new_fp).kind, "login_ok", "새 지문을 고정한 새 exe (이름은 새 지문에서 만든 것)")
        ref = RefClient(self.srv.port, fingerprint=self.old_fp).connect()          # 이름을 보내지 않는 이미 나간 exe 와 런처
        ref.close()

    def test_A_새_지문을_고정했는데_이름이_없으면_옛_인증서를_받아_막힌다(self):
        self.phase("A")
        with self.assertRaises(Exception) as c:
            RefClient(self.srv.port, fingerprint=self.new_fp).connect()
        self.assertIn("PinMismatch", type(c.exception).__name__)

    def test_A_이름_없는_스캔은_옛_인증서만_얻는다(self):
        self.phase("A")
        self.assertEqual(self.scanner_sees()["old"], True)
        self.assertEqual(self.scanner_sees()["new"], False, "새 인증서는 새 이름을 아는 접속에만 나간다: 스캔 서비스가 새 지문을 모을 수 없다")

    def test_B_스캔은_아무것도_얻지_못하고_이름을_보내는_클라이언트는_접속된다(self):
        self.phase("B")
        self.assertEqual(self.scanner_sees(), {"old": False, "new": False, "bytes": 0})
        self.assertEqual(self.connect(self.old_fp).kind, "login_ok")
        self.assertEqual(self.connect(self.new_fp).kind, "login_ok")
        with self.assertRaises((ssl.SSLError, OSError)):
            RefClient(self.srv.port, fingerprint=self.old_fp).connect()            # 이름을 보내지 않는 옛 exe 와 런처는 이 단계에서 막힌다

    def test_C_옛_인증서를_폐기하면_새_이름만_접속된다(self):
        self.phase("C")
        self.assertEqual(self.scanner_sees(), {"old": False, "new": False, "bytes": 0})
        self.assertEqual(self.connect(self.new_fp).kind, "login_ok")
        ev = self.connect(self.old_fp)
        self.assertEqual((ev.kind, ev.get("code")), ("failed", "tls_failed"), "옛 클라이언트는 인증서 없이 닫힌다 -> '옛 버전일 수 있다'는 안내")

    def test_단계를_되돌리면_바로_이전으로_돌아간다(self):
        """문제가 생기면 서버를 이전 단계로 다시 시작하면 된다: 연결마다 규칙을 읽으므로 상태가 남지 않는다."""
        self.phase("C")
        self.assertEqual(self.connect(self.old_fp).kind, "failed")
        self.phase("A")
        self.assertEqual(self.connect(self.old_fp).kind, "login_ok")

    def test_모르는_이름은_어느_단계에서도_닫힌다(self):
        for phase in PHASES:
            self.phase(phase)
            self.assertEqual(tls12_server_bytes(self.srv.port, "mm-" + "e" * 32 + ".invalid"), b"", phase)


# ----------------------------------------------------------------------------------------------------------------------------------------------------------
# 예비 인증서와 회전(단계 R, C-49 C): 진짜 서버의 SniGate 와 진짜 클라이언트 접속 코드로. exe 는 `주,예비` 지문 목록을 가진다
# ----------------------------------------------------------------------------------------------------------------------------------------------------------

@NEEDS_OPENSSL
class RotationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = RunningServer(roomy_config(), tls=True, sni_phase="R", next_tls=True, spare_tls=True).start()
        cls.old_fp, cls.new_fp, cls.spare_fp = cls.srv.fingerprint, cls.srv.next_fingerprint, cls.srv.spare_fingerprint

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def connect(self, fingerprint):
        c = started(ServerSettings(host="127.0.0.1", port=self.srv.port, tls=True, fingerprint=fingerprint), uid())
        self.addCleanup(c.stop, 2.0)
        return collect(c, "login_ok", "failed")[-1]

    def test_세_인증서는_서로_다르다(self):
        self.assertEqual(len({self.old_fp, self.new_fp, self.spare_fp}), 3)

    def test_주_지문과_예비_지문을_가진_exe_는_인증서가_예비로_갈려도_그대로_접속된다(self):
        ev = self.connect(f"{self.new_fp},{self.spare_fp}")          # 접속 이름은 주(첫째) 지문에서, 서버는 그 이름에 예비 인증서를 낸다
        self.assertEqual(ev.kind, "login_ok")

    def test_예비_지문이_첫째여도_접속된다(self):
        self.assertEqual(self.connect(f"{self.spare_fp},{self.new_fp}").kind, "login_ok")

    def test_예비_지문이_없는_exe_는_갈린_인증서를_받아_보안_경고로_막힌다(self):
        ev = self.connect(self.new_fp)
        self.assertEqual((ev.kind, ev.get("code")), ("failed", "pin_mismatch"))

    def test_옛_이름과_이름_없는_접속은_인증서_없이_닫힌다(self):
        ev = self.connect(self.old_fp)
        self.assertEqual((ev.kind, ev.get("code")), ("failed", "tls_failed"))
        self.assertEqual(tls12_server_bytes(self.srv.port, None), b"")                    # 이름 없는 스캔은 아무것도 얻지 못한다

    def test_예비_이름을_센다(self):
        self.srv.gate.take_counts()
        self.connect(f"{self.new_fp},{self.spare_fp}")
        self.connect(f"{self.spare_fp},{self.new_fp}")
        counts = self.srv.gate.take_counts()
        self.assertGreaterEqual(counts["new"], 1)
        self.assertGreaterEqual(counts["spare"], 1)


@NEEDS_OPENSSL
class MinTlsServerTests(unittest.TestCase):
    """서버의 최소 TLS 버전을 1.3 으로 올린 운영 설정(--min-tls 1.3): 진짜 클라이언트(1.3 전용)는 접속되고, 1.2 로만 접속하는 것은 인증서 없이 닫힌다."""

    @classmethod
    def setUpClass(cls):
        cls.srv = RunningServer(roomy_config(), tls=True, min_tls="1.3").start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_클라이언트는_접속되고_1_2_전용_접속은_인증서_없이_닫힌다(self):
        c = started(ServerSettings(host="127.0.0.1", port=self.srv.port, tls=True, fingerprint=self.srv.fingerprint), uid())
        self.addCleanup(c.stop, 2.0)
        self.assertEqual(collect(c, "login_ok", "failed")[-1].kind, "login_ok")
        self.assertEqual(tls12_server_bytes(self.srv.port, sniname.sni_for(self.srv.fingerprint)), b"")


@NEEDS_OPENSSL
class ProbeTests(unittest.TestCase):
    """`tools/package/probe_server.py` 가 단계마다 서버의 모습을 맞게 알려 준다 (실제 서버 + 이중 인증서 참고 구현)."""

    @classmethod
    def setUpClass(cls):
        DualCertTests.setUpClass.__func__(cls)
        sys.path.insert(0, os.path.join(support.ROOT_DIR, "tools", "package"))
        import probe_server
        cls.probe = probe_server

    tearDownClass = classmethod(lambda cls: DualCertTests.tearDownClass.__func__(cls))

    def tearDown(self):
        self.ctx.sni_callback = None
        self.ctx.minimum_version = ssl.TLSVersion.TLSv1_2       # tls12-only 시험이 올린 최소 버전을 되돌린다

    def run_probe(self, fp, *args):
        lines = []
        code = self.probe.main(["127.0.0.1:%d" % self.srv.port, fp, *args], out=lines.append)
        return code, "\n".join(lines)

    def phase(self, name):
        self.ctx.sni_callback = dual_cert_gate(self.old_fp, self.new_fp, self.new_ctx, name)

    # ---- 예비 지문과 TLS 1.2 점검 ----

    def test_예비_지문이_하나라도_맞으면_works(self):
        code, text = self.run_probe(f"{'0' * 64},{self.old_fp}")       # 문 없음: 이름과 상관없이 옛 인증서가 온다
        self.assertEqual(code, 0, text)
        code, text = self.run_probe(f"{'0' * 64},{'1' * 64}")
        self.assertEqual(code, 1, text)
        self.assertIn("다름", text)

    def test_접속_이름은_주_지문에서_만든다(self):
        self.phase("A")                                                # 새 지문의 이름에는 새 인증서, 옛 지문의 이름에는 옛 인증서
        new_first, old_first = f"{self.new_fp},{self.old_fp}", f"{self.old_fp},{self.new_fp}"
        c1, t1 = self.run_probe(new_first)
        c2, t2 = self.run_probe(old_first)
        self.assertEqual((c1, c2), (0, 0), t1 + t2)                    # 어느 쪽이 주여도 서버가 준 인증서가 둘 중 하나라 맞다
        name = lambda text: [line for line in text.splitlines() if "접속 이름" in line]
        self.assertNotEqual(name(t1), name(t2), "보내는 이름이 다르다: 주 지문(첫 번째)에서 만들기 때문")

    def test_TLS_1_2_로만_접속하면_1_3_만_받는_서버는_인증서_없이_닫는다(self):
        self.assertEqual(self.run_probe(self.old_fp, "--tls12-only", "--expect", "cert")[0], 0, "지금의 서버는 1.2 도 받는다")
        self.ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        code, text = self.run_probe(self.old_fp, "--tls12-only", "--expect", "closed")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.run_probe(self.old_fp)[0], 0, "1.3 으로는 그대로 접속된다")

    def test_문이_없는_지금의_서버(self):
        code, text = self.run_probe(self.old_fp)
        self.assertEqual(code, 0, text)
        self.assertIn("프로토콜 v1", text)
        self.assertEqual(self.run_probe(self.old_fp, "--no-sni", "--expect", "cert")[0], 0)
        self.assertEqual(self.run_probe(self.old_fp, "--no-sni", "--expect", "closed")[0], 1, "지금은 스캔이 인증서를 얻는다")

    def test_A_단계(self):
        self.phase("A")
        self.assertEqual(self.run_probe(self.new_fp)[0], 0)
        self.assertEqual(self.run_probe(self.old_fp)[0], 0)
        self.assertEqual(self.run_probe(self.new_fp, "--no-sni")[0], 1, "새 지문을 기대했는데 이름이 없으면 옛 인증서가 온다")
        self.assertEqual(self.run_probe(self.old_fp, "--no-sni", "--expect", "cert")[0], 0)

    def test_B_단계는_스캔을_막고_이름을_보내는_접속은_받는다(self):
        self.phase("B")
        code, text = self.run_probe(self.new_fp, "--no-sni", "--expect", "closed")
        self.assertEqual(code, 0, text)
        self.assertIn("인증서를 내밀지 않는다", text)
        self.assertEqual(self.run_probe(self.new_fp)[0], 0)
        self.assertEqual(self.run_probe(self.old_fp)[0], 0)
        self.assertEqual(self.run_probe(self.new_fp, "--name-from", self.old_fp)[0], 1, "옛 이름으로 새 지문을 기대하면 옛 인증서가 온다")

    def test_C_단계에서_옛_이름은_닫힌다(self):
        self.phase("C")
        self.assertEqual(self.run_probe(self.new_fp)[0], 0)
        code, text = self.run_probe(self.old_fp, "--expect", "works")
        self.assertEqual(code, 1)
        self.assertIn("인증서를 내밀지 않고 닫았다", text)
        self.assertEqual(self.run_probe(self.new_fp, "--name-from", self.old_fp, "--expect", "closed")[0], 0)

    def test_서버가_없으면_닫힌_것이_아니라_TCP_실패(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        lines = []
        code = self.probe.main([f"127.0.0.1:{port}", self.old_fp, "--expect", "closed", "--timeout", "2"], out=lines.append)
        self.assertEqual(code, 1, "꺼진 서버를 '스캔이 막힌 것'으로 착각하지 않는다")
        self.assertIn("TCP 연결: 실패", "\n".join(lines))

    def test_주소는_출력하지_않는다(self):
        code, text = self.run_probe(self.old_fp)
        self.assertNotIn("127.0.0.1", text)
        self.assertNotIn(str(self.srv.port), text)

    def test_가린_토큰으로도_접속한다(self):
        from common import addrcode
        lines = []
        code = self.probe.main([addrcode.encode(f"127.0.0.1:{self.srv.port}"), self.old_fp], out=lines.append)
        self.assertEqual(code, 0, "\n".join(lines))

    def test_사용법_오류는_2(self):
        lines = []
        self.assertEqual(self.probe.main(["127.0.0.1:1", "짧은지문"], out=lines.append), 2)
        self.assertEqual(self.probe.main(["127.0.0.1:1", self.old_fp, "--no-sni", "--name-from", self.new_fp], out=lines.append), 2)
        self.assertEqual(self.probe.main(["안녕 하세요", self.old_fp], out=lines.append), 2)


if __name__ == "__main__":
    unittest.main()
