"""사용자 PC 용 예비 인증서 도구(server/deploy/make-spare-cert.py) 시험: 지문만 출력, 개인키 권한, 저장소 안에는 만들지 않음, 덮어쓰지 않음, 서버가 예비 인증서로 읽는다.
실행: python3 -m unittest discover -s server (openssl 이 필요하다)"""
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

import tlsutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "server", "deploy", "make-spare-cert.py")
NEEDS_OPENSSL = unittest.skipUnless(shutil.which("openssl"), "인증서를 만들려면 openssl 이 필요함")


def load():
    spec = importlib.util.spec_from_file_location("make_spare_cert", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@NEEDS_OPENSSL
class MakeSpareCertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tool = load()

    def run_tool(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.tool.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_지문만_출력하고_인증서와_개인키를_만든다(self):
        target = os.path.join(self.tmp.name, "spare")
        code, out, err = self.run_tool(target)
        self.assertEqual(code, 0, err)
        cert, key = os.path.join(target, tlsutil.CERT_NAME), os.path.join(target, tlsutil.KEY_NAME)
        self.assertEqual(out.strip(), tlsutil.fingerprint_of_pem_file(cert))          # 표준 출력은 지문 한 줄뿐
        self.assertRegex(out.strip(), r"^[0-9a-f]{64}$")
        with open(key, encoding="ascii") as f:
            self.assertNotIn(f.read()[:40].strip(), out + err)                         # 개인키 내용은 어디에도 출력하지 않는다
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(key).st_mode), 0o600)

    def test_저장소_안에는_만들지_않는다(self):
        repo = os.path.join(self.tmp.name, "work")
        os.makedirs(os.path.join(repo, ".git"))
        code, out, err = self.run_tool(os.path.join(repo, "spare"))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("저장소", err)
        self.assertFalse(os.path.exists(os.path.join(repo, "spare")))

    def test_이미_있으면_덮어쓰지_않는다(self):
        target = os.path.join(self.tmp.name, "spare")
        self.assertEqual(self.run_tool(target)[0], 0)
        with open(os.path.join(target, tlsutil.KEY_NAME), "rb") as f:
            before = f.read()
        code, out, _ = self.run_tool(target)
        self.assertEqual((code, out), (1, ""))
        with open(os.path.join(target, tlsutil.KEY_NAME), "rb") as f:
            self.assertEqual(f.read(), before)

    def test_인자가_없으면_사용법(self):
        self.assertEqual(self.run_tool()[0], 2)

    def test_서버가_이_폴더를_예비_인증서로_읽는다(self):
        spare = os.path.join(self.tmp.name, "spare")
        self.assertEqual(self.run_tool(spare)[0], 0)
        old, new = os.path.join(self.tmp.name, "tls"), os.path.join(self.tmp.name, "tls-next")
        tlsutil.ensure_cert(old)
        tlsutil.ensure_cert(new)
        _, gate, _, _, _ = tlsutil.build_server_tls(old, new, "R", spare)
        self.assertTrue(gate.has_spare)

    def test_표준_출력의_지문이_서버가_계산한_지문과_같고_스크립트가_별도_프로세스로도_돈다(self):
        target = os.path.join(self.tmp.name, "spare2")
        r = subprocess.run([sys.executable, "-B", SCRIPT, target], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), tlsutil.fingerprint_of_pem_file(os.path.join(target, tlsutil.CERT_NAME)))


if __name__ == "__main__":
    unittest.main()
