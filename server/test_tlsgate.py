"""접속 이름(SNI)의 문(tlsutil.SniGate)과 TLS 준비(build_server_tls) 시험. 소켓 없이 메모리로 핸드셰이크한다(MemoryBIO).
단계 표(off/A/B/C/R)의 모든 칸, 예비 인증서, 최소 TLS 버전, 중립적인 CN, 센 수, 되돌리기, 잘못된 설정, 옛 인증서가 바뀌지 않음. 실행: python3 -m unittest discover -s server
"""
import hashlib
import os
import shutil
import ssl
import subprocess
import tempfile
import unittest

import tlsutil
from common import sniname

NEEDS_OPENSSL = unittest.skipUnless(shutil.which("openssl"), "인증서를 만들려면 openssl 이 필요함")


def read_file(path, mode="rb"):
    with open(path, mode) as f:
        return f.read()


def handshake(server_ctx, server_name, client_max=None):
    """메모리 위에서 TLS 클라이언트(검증 없음, 지문 고정 클라이언트와 같다)와 서버 컨텍스트를 맞대어 핸드셰이크한다.
    돌려주는 값: (클라이언트가 받은 인증서의 지문 또는 None, 서버가 보낸 바이트)."""
    cctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    cctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if client_max is not None:
        cctx.maximum_version = client_max          # 예: TLS 1.2 로만 접속하는 클라이언트(다운그레이드 흉내)
    cctx.check_hostname = False
    cctx.verify_mode = ssl.CERT_NONE
    c_in, c_out, s_in, s_out = ssl.MemoryBIO(), ssl.MemoryBIO(), ssl.MemoryBIO(), ssl.MemoryBIO()
    client = cctx.wrap_bio(c_in, c_out, server_hostname=server_name)
    server = server_ctx.wrap_bio(s_in, s_out, server_side=True)
    from_server = b""
    for _ in range(10):
        for side, bio_in, bio_out, peer_in in ((client, c_in, c_out, s_in), (server, s_in, s_out, c_in)):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                pass
            except ssl.SSLError:
                return None, from_server + (s_out.read() or b"")   # 한쪽이 멈췄다: 서버가 보낸 것은 경고뿐이어야 한다
            data = bio_out.read()
            if bio_out is s_out:
                from_server += data
            if data:
                peer_in.write(data)
        try:
            der = client.getpeercert(binary_form=True)
        except ValueError:
            der = None
        if der:
            return hashlib.sha256(der).hexdigest(), from_server
    return None, from_server


class GateBase(unittest.TestCase):
    @classmethod
    @NEEDS_OPENSSL
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old_dir = os.path.join(cls.tmp.name, "tls")
        cls.next_dir = os.path.join(cls.tmp.name, "tls-next")
        cls.old_fp = tlsutil.ensure_cert(cls.old_dir)[2]
        cls.new_fp = tlsutil.ensure_cert(cls.next_dir)[2]
        cls.spare_dir = os.path.join(cls.tmp.name, "tls-spare")
        cls.spare_fp = tlsutil.ensure_cert(cls.spare_dir)[2]     # 시험에서만 만든다(서버는 예비 인증서를 만들지 않는다)
        cls.names = {"none": None, "old": sniname.sni_for(cls.old_fp), "new": sniname.sni_for(cls.new_fp), "spare": sniname.sni_for(cls.spare_fp), "unknown": "localhost"}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def tls(self, phase, next_dir="default", spare_dir=None, min_tls="1.2"):
        next_dir = self.next_dir if next_dir == "default" else next_dir
        return tlsutil.build_server_tls(self.old_dir, next_dir, phase, spare_dir, min_tls)


@NEEDS_OPENSSL
class PhaseTableTests(GateBase):
    def test_단계마다_이름의_종류별로_옛_인증서_새_인증서_닫음이_표대로다(self):
        old, new, spare = self.old_fp, self.new_fp, self.spare_fp
        expected = {   # 단계 -> {이름의 종류: 클라이언트가 받는 인증서 지문 또는 None(닫힘)}
            "off": {"none": old, "old": old, "new": old, "spare": old, "unknown": old},
            "A": {"none": old, "old": old, "new": new, "spare": None, "unknown": None},
            "B": {"none": None, "old": old, "new": new, "spare": None, "unknown": None},
            "C": {"none": None, "old": None, "new": new, "spare": None, "unknown": None},
            "R": {"none": None, "old": None, "new": spare, "spare": spare, "unknown": None},
        }
        for phase, rows in expected.items():
            ctx = self.tls(phase, spare_dir=self.spare_dir)[0]       # 예비 인증서가 함께 있어도 R 밖의 단계는 예비 이름을 받지 않는다
            for kind, want in rows.items():
                with self.subTest(단계=phase, 이름=kind):
                    got, sent = handshake(ctx, self.names[kind])
                    self.assertEqual(got, want)
                    if want is None:
                        self.assertLess(len(sent), 20, "닫기 전에 서버가 보낸 것은 경고 한 줄뿐이어야 한다 (인증서가 나가면 안 된다)")

    def test_규칙표가_문서의_다섯_단계다(self):
        self.assertEqual(tlsutil.SNI_PHASES, ("off", "A", "B", "C", "R"))
        self.assertEqual(set(tlsutil.SNI_RULES), set(tlsutil.SNI_PHASES))
        for rules in tlsutil.SNI_RULES.values():
            self.assertEqual(len(rules), 5)

    def test_이름의_대소문자는_가리지_않는다(self):
        gate = self.tls("A")[1]
        self.assertEqual(gate.kind_of(self.names["new"].upper()), "new")
        self.assertEqual(gate.kind_of(self.names["old"].upper()), "old")
        self.assertEqual((gate.kind_of(""), gate.kind_of(None)), ("none", "none"))

    def test_단계를_되돌려도_상태가_남지_않는다(self):
        """C 에서 닫힌 옛 이름이 A 로 되돌리면 다시 접속된다 (서비스를 다른 플래그로 다시 시작하는 것과 같다)."""
        self.assertIsNone(handshake(self.tls("C")[0], self.names["old"])[0])
        self.assertEqual(handshake(self.tls("A")[0], self.names["old"])[0], self.old_fp)


def client_hello_with_bad_name():
    """접속 이름에 ASCII 가 아닌 바이트가 든 ClientHello (망가진 스캐너)."""
    placeholder = "abcdefghij.example"
    cctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    cctx.check_hostname, cctx.verify_mode = False, ssl.CERT_NONE
    c_in, c_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    obj = cctx.wrap_bio(c_in, c_out, server_hostname=placeholder)
    try:
        obj.do_handshake()
    except ssl.SSLWantReadError:
        pass
    hello = bytearray(c_out.read())
    i = hello.index(placeholder.encode())
    hello[i:i + 5] = b"\xff\xfe\xfd\xfc\xfb"
    return bytes(hello)


@NEEDS_OPENSSL
class BadNameTests(GateBase):
    def feed(self, ctx):
        s_in, s_out = ssl.MemoryBIO(), ssl.MemoryBIO()
        server = ctx.wrap_bio(s_in, s_out, server_side=True)
        s_in.write(client_hello_with_bad_name())
        with self.assertRaises(ssl.SSLError):          # 파이썬이 우리 콜백을 부르기 전에 이름을 못 읽어서 그 접속은 닫힌다
            server.do_handshake()
        return s_out.read()

    def test_ASCII_가_아닌_이름은_모르는_이름으로_세고_예외_글을_남기지_않는다(self):
        import sys
        ctx, gate = self.tls("A")[:2]
        others = []
        old_hook = sys.unraisablehook
        sys.unraisablehook = gate.filter_unraisable(others.append)
        try:
            sent = self.feed(ctx)
        finally:
            sys.unraisablehook = old_hook
        self.assertLess(len(sent), 20, "인증서가 나가면 안 된다")
        self.assertEqual(gate.take_counts()["unknown"], 1)
        self.assertEqual(others, [], "이 예외는 삼킨다")

    def test_다른_예외는_삼키지_않고_원래_훅에_넘긴다(self):
        gate = self.tls("off")[1]
        seen = []
        hook = gate.filter_unraisable(seen.append)
        other = type("U", (), {"exc_type": ValueError, "err_msg": "Exception ignored in ssl servername callback", "exc_value": ValueError("x")})()
        hook(other)
        self.assertEqual(seen, [other])
        self.assertEqual(gate.take_counts()["unknown"], 0)


@NEEDS_OPENSSL
class CountTests(GateBase):
    def test_핸드셰이크가_시작된_접속을_이름의_종류별로_세고_읽으면_0으로_되돌린다(self):
        ctx, gate = self.tls("B")[:2]
        for kind, n in (("none", 3), ("old", 2), ("new", 1), ("unknown", 4)):
            for _ in range(n):
                handshake(ctx, self.names[kind])   # 닫힌 접속(이름 없음, 모르는 이름)도 센다
        self.assertEqual(gate.take_counts(), {"none": 3, "old": 2, "new": 1, "spare": 0, "unknown": 4})
        self.assertEqual(gate.take_counts(), {"none": 0, "old": 0, "new": 0, "spare": 0, "unknown": 0})

    def test_off_에서도_센다(self):
        ctx, gate = self.tls("off")[:2]
        handshake(ctx, self.names["new"])
        handshake(ctx, None)
        self.assertEqual(gate.take_counts(), {"none": 1, "old": 0, "new": 1, "spare": 0, "unknown": 0})

    def test_새_인증서_폴더가_없으면_새_이름도_모르는_이름이다(self):
        """off 이고 --tls-next-dir 도 없을 때: 새 지문을 모르니 옛 이름이 아닌 이름은 모두 모르는 이름이다."""
        ctx, gate = self.tls("off", next_dir=None)[:2]
        handshake(ctx, self.names["new"])
        self.assertEqual(gate.take_counts()["unknown"], 1)


@NEEDS_OPENSSL
class BuildTests(GateBase):
    def test_옛_인증서와_개인키는_새_인증서를_만들어도_바뀌지_않는다(self):
        before = {n: read_file(os.path.join(self.old_dir, n)) for n in (tlsutil.CERT_NAME, tlsutil.KEY_NAME)}
        with tempfile.TemporaryDirectory() as tmp:
            _, _, fp, next_fp, created = tlsutil.build_server_tls(self.old_dir, os.path.join(tmp, "n"), "A")
            self.assertTrue(created)
            self.assertNotEqual(fp, next_fp)
            _, _, fp2, next_fp2, created2 = tlsutil.build_server_tls(self.old_dir, os.path.join(tmp, "n"), "A")
            self.assertFalse(created2)                                  # 두 번째는 있는 것을 읽는다
            self.assertEqual((fp2, next_fp2), (fp, next_fp))            # 다시 시작해도 지문이 같다
            self.assertEqual(read_file(os.path.join(tmp, "n", tlsutil.FINGERPRINT_NAME), "r").strip(), next_fp)
        after = {n: read_file(os.path.join(self.old_dir, n)) for n in before}
        self.assertEqual(before, after)
        self.assertEqual(fp, self.old_fp)

    def test_새_인증서_폴더는_소유자만_읽는다(self):
        if os.name == "nt":
            self.skipTest("POSIX 권한")
        with tempfile.TemporaryDirectory() as tmp:
            tlsutil.build_server_tls(self.old_dir, os.path.join(tmp, "n"), "off")
            self.assertEqual(os.stat(os.path.join(tmp, "n")).st_mode & 0o077, 0)
            self.assertEqual(os.stat(os.path.join(tmp, "n", tlsutil.KEY_NAME)).st_mode & 0o077, 0)

    def test_새_인증서_폴더_없이_A_B_C_는_거절한다(self):
        for phase in ("A", "B", "C"):
            with self.subTest(phase), self.assertRaises(ValueError):
                self.tls(phase, next_dir=None)
        self.tls("off", next_dir=None)   # off 는 새 인증서 없이도 된다

    def test_모르는_단계와_같은_폴더와_같은_인증서는_거절한다(self):
        with self.assertRaises(ValueError):
            self.tls("D")
        with self.assertRaises(ValueError):
            self.tls("A", next_dir=self.old_dir)
        with tempfile.TemporaryDirectory() as tmp:                       # 옛 인증서를 복사해 둔 폴더: 지문이 같다
            copy = os.path.join(tmp, "copy")
            shutil.copytree(self.old_dir, copy)
            with self.assertRaises(ValueError):
                self.tls("A", next_dir=copy)

    def test_문이_없는_make_server_context_는_이름을_무시한다(self):
        """문 없이 만든 컨텍스트(옛 방식)는 이름이 있든 없든 인증서를 준다."""
        cert, key, fp = tlsutil.ensure_cert(self.old_dir)
        ctx = tlsutil.make_server_context(cert, key)
        for kind in ("none", "old", "unknown"):
            self.assertEqual(handshake(ctx, self.names[kind])[0], fp)


class UnitFileTests(unittest.TestCase):
    """운영에서 바꾸는 플래그는 /etc/machinemusume/server.env 에 둔다(deploy.sh 가 유닛 파일을 매번 덮어쓴다)."""

    def test_서비스_유닛이_선택적_환경_파일의_플래그를_받는다(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "server", "deploy", "machinemusume-server.service"), encoding="utf-8") as f:
            unit = f.read()
        self.assertIn("\nEnvironmentFile=-/etc/machinemusume/server.env\n", unit)   # '-' = 파일이 없어도 시작한다(문 없음)
        exec_line = next(l for l in unit.splitlines() if l.startswith("ExecStart="))
        self.assertTrue(exec_line.endswith(" $MM_SERVER_ARGS"), exec_line)             # 따옴표 없이: systemd 가 공백으로 나눠 인자 여럿이 된다
        self.assertNotIn("--sni-phase", exec_line)                                       # 유닛에 단계를 박아 두지 않는다
        with open(os.path.join(root, "server", "deploy", "README.md"), encoding="utf-8") as f:
            self.assertIn("MM_SERVER_ARGS=", f.read())


@NEEDS_OPENSSL
class SpareCertAndRotationTests(GateBase):
    """예비 인증서와 단계 R(C-49 C): 회전할 때 exe 가 이미 가진 두 지문 중 어느 쪽 이름이든 예비 인증서를 받는다."""

    def test_R_에서_새_이름과_예비_이름은_예비_인증서를_받고_나머지는_닫힌다(self):
        ctx, gate, fp, next_fp, _ = self.tls("R", spare_dir=self.spare_dir)
        self.assertTrue(gate.has_spare)
        self.assertEqual(handshake(ctx, self.names["new"])[0], self.spare_fp)       # exe 의 주 지문 이름 -> 서버가 인증서를 예비로 갈았다
        self.assertEqual(handshake(ctx, self.names["spare"])[0], self.spare_fp)
        for kind in ("none", "old", "unknown"):
            self.assertIsNone(handshake(ctx, self.names[kind])[0], kind)

    def test_예비_이름을_세고_예비_인증서가_없으면_종류가_없다(self):
        gate = self.tls("R", spare_dir=self.spare_dir)[1]
        handshake(self.tls("R", spare_dir=self.spare_dir)[0], self.names["spare"])
        self.assertEqual(gate.kind_of(self.names["spare"]), "spare")
        no_spare_gate = self.tls("C")[1]
        self.assertEqual(no_spare_gate.kind_of(self.names["spare"]), "unknown")      # 예비 인증서를 모르면 그 이름은 모르는 이름이다
        self.assertFalse(no_spare_gate.has_spare)

    def test_잘못된_조합은_거절한다(self):
        with self.assertRaises(ValueError):
            self.tls("R")                                                             # 예비 인증서 폴더 없이 R
        with self.assertRaises(ValueError):
            self.tls("off", next_dir=None, spare_dir=self.spare_dir)                  # 새 인증서 폴더 없이 예비만
        with self.assertRaises(ValueError):
            self.tls("R", spare_dir=self.next_dir)                                    # 예비가 새 인증서와 같은 폴더
        with self.assertRaises(ValueError):
            self.tls("R", spare_dir=self.old_dir)                                     # 예비가 지금 인증서와 같은 폴더

    def test_서버는_예비_인증서를_만들지_않는다(self):
        missing = os.path.join(self.tmp.name, "no-such-spare")
        with self.assertRaises(ValueError) as cm:
            self.tls("R", spare_dir=missing)
        self.assertIn("만들지 않습니다", str(cm.exception))
        self.assertFalse(os.path.exists(missing), "예비 폴더를 만들면 안 된다")
        half = os.path.join(self.tmp.name, "half-spare")
        os.makedirs(half)
        shutil.copy(os.path.join(self.spare_dir, tlsutil.CERT_NAME), half)          # 인증서만 있고 키가 없다
        with self.assertRaises(ValueError):
            self.tls("R", spare_dir=half)
        self.assertFalse(os.path.exists(os.path.join(half, tlsutil.KEY_NAME)))

    def test_예비가_지금_인증서와_같은_인증서면_거절한다(self):
        dup = os.path.join(self.tmp.name, "dup-spare")
        os.makedirs(dup)
        for name in (tlsutil.CERT_NAME, tlsutil.KEY_NAME):
            shutil.copy(os.path.join(self.next_dir, name), dup)
        with self.assertRaises(ValueError):
            self.tls("R", spare_dir=dup)

    def test_예비_지문은_예비_폴더에_아무것도_쓰지_않는다(self):
        before = sorted(os.listdir(self.spare_dir))
        self.tls("R", spare_dir=self.spare_dir)
        self.assertEqual(sorted(os.listdir(self.spare_dir)), before)


@NEEDS_OPENSSL
class MinTlsTests(GateBase):
    """최소 TLS 버전(C-49 A): 기본은 1.2(지금과 같다), 1.3 으로 올리면 1.2 로 내리는 접속이 거절된다. 이름으로 골라 준 인증서의 컨텍스트에도 적용된다."""

    TLS12 = ssl.TLSVersion.TLSv1_2

    def test_기본은_1_2_를_받는다(self):
        for phase, name in (("off", "old"), ("A", "new")):
            ctx = self.tls(phase)[0]
            self.assertIsNotNone(handshake(ctx, self.names[name], client_max=self.TLS12)[0], phase)

    def test_1_3_으로_올리면_1_2_전용_클라이언트를_거절하고_1_3_은_받는다(self):
        for phase, name in (("off", "old"), ("A", "new"), ("A", "old"), ("C", "new")):
            ctx = self.tls(phase, min_tls="1.3")[0]
            with self.subTest(단계=phase, 이름=name):
                self.assertIsNone(handshake(ctx, self.names[name], client_max=self.TLS12)[0])
                self.assertIsNotNone(handshake(ctx, self.names[name])[0])

    def test_R_의_예비_인증서에도_최소_버전이_적용된다(self):
        ctx = self.tls("R", spare_dir=self.spare_dir, min_tls="1.3")[0]
        self.assertIsNone(handshake(ctx, self.names["spare"], client_max=self.TLS12)[0])
        self.assertEqual(handshake(ctx, self.names["spare"])[0], self.spare_fp)

    def test_모르는_버전은_거절한다(self):
        with self.assertRaises(ValueError):
            self.tls("off", min_tls="1.1")
        with self.assertRaises(ValueError):
            tlsutil.make_server_context(os.path.join(self.old_dir, tlsutil.CERT_NAME), os.path.join(self.old_dir, tlsutil.KEY_NAME), min_tls="1.4")


@NEEDS_OPENSSL
class NeutralSubjectTests(unittest.TestCase):
    """새로 만드는 인증서의 주체 이름(CN)은 무작위다(프로젝트 이름을 넣지 않는다. C-38 §6, C-49)."""

    def subject(self, cert):
        out = subprocess.run([shutil.which("openssl"), "x509", "-noout", "-subject", "-in", cert], capture_output=True, text=True, check=True).stdout
        return out.strip()

    def test_CN_은_중립적이고_인증서마다_다르다(self):
        with tempfile.TemporaryDirectory() as tmp:
            subjects = []
            for i in range(2):
                cert, key = os.path.join(tmp, f"{i}.crt"), os.path.join(tmp, f"{i}.key")
                tlsutil.generate_cert(cert, key)
                subjects.append(self.subject(cert))
        for subject in subjects:
            self.assertNotIn("machinemusume", subject.lower())
            self.assertRegex(subject, r"CN\s*=\s*[0-9a-f]{16}\b")
        self.assertNotEqual(subjects[0], subjects[1])


if __name__ == "__main__":
    unittest.main()
