"""make_update.py(릴리스 도구) 시험: 키 만들기, 목록 서명, 덮어쓰기 방지, 파일 권한. 실행: python3 -m unittest discover -s launcher"""
import base64
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import ed25519, make_runtime, make_update, manifest, runtime  # noqa: E402


class MakeUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "release")
        for rel, data in {"client/__main__.py": b"c", "sim/race.py": b"s" * 100, "sdk/b.py": b"b", "common/wire.py": b"w", "server/hub.py": b"not shipped"}.items():
            full = os.path.join(self.root, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
        self.key = os.path.join(self.tmp.name, "keys", "update-signing.key")

    def run_main(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = make_update.main(list(argv))
        return code, out.getvalue().strip()

    def test_키를_만들고_공개키를_알려_준다(self):
        code, public = self.run_main("genkey", self.key)
        self.assertEqual(code, 0)
        self.assertRegex(public, r"^[0-9a-f]{64}$")
        self.assertEqual(self.run_main("pubkey", self.key)[1], public)
        self.assertEqual(ed25519.public_key(make_update.read_secret(self.key)).hex(), public)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(self.key).st_mode), 0o600)                      # 개인키는 소유자만 읽는다
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.key)).st_mode), 0o700)

    def test_이미_있는_키는_덮어쓰지_않는다(self):
        self.run_main("genkey", self.key)
        with open(self.key) as f:
            before = f.read()
        with self.assertRaises(SystemExit) as cm:
            self.run_main("genkey", self.key)
        self.assertIn("이미 있습니다", str(cm.exception))
        with open(self.key) as f:
            self.assertEqual(f.read(), before)

    def test_키_파일이_아니면_거절(self):
        for content in ("", "not hex", "ab" * 31, "ab" * 33, "zz" * 32):
            with open(os.path.join(self.tmp.name, "bad.key"), "w") as f:
                f.write(content)
            with self.assertRaises(SystemExit):
                make_update.read_secret(os.path.join(self.tmp.name, "bad.key"))
        with self.assertRaises(OSError):
            make_update.read_secret(os.path.join(self.tmp.name, "none.key"))

    def test_목록을_만들어_서명하면_공개키로_검증된다(self):
        _, public = self.run_main("genkey", self.key)
        code, summary = self.run_main("build", "--root", self.root, "--version", "v1.2.3", "--commit", "deadbeef", "--key", self.key)
        self.assertEqual(code, 0)
        self.assertIn("v1.2.3", summary)
        with open(os.path.join(self.root, "update", "manifest.json"), "rb") as f:
            data = f.read()
        with open(os.path.join(self.root, "update", "manifest.sig"), encoding="ascii") as f:
            sig = f.read().strip()
        m = manifest.parse_verified(data, sig, bytes.fromhex(public))
        self.assertEqual([f["path"] for f in m["files"]], ["client/__main__.py", "common/wire.py", "sdk/b.py", "sim/race.py"])  # server 는 들어가지 않는다
        self.assertEqual((m["version"], m["commit"]), ("v1.2.3", "deadbeef"))
        other = ed25519.public_key(bytes(31) + b"\x01")
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_verified(data, sig, other)

    def test_다시_만들면_같은_입력에서_같은_결과(self):
        self.run_main("genkey", self.key)
        args = ("build", "--root", self.root, "--version", "v1", "--commit", "c", "--key", self.key)
        self.run_main(*args)
        with open(os.path.join(self.root, "update", "manifest.json"), "rb") as f:
            first = f.read()
        self.run_main(*args)
        with open(os.path.join(self.root, "update", "manifest.json"), "rb") as f:
            self.assertEqual(f.read(), first)

    def test_관리하는_폴더에_이상한_파일이_있으면_만들지_않는다(self):
        self.run_main("genkey", self.key)
        with open(os.path.join(self.root, "client", "한글 파일.py"), "wb") as f:
            f.write(b"x")
        with self.assertRaises(manifest.ManifestError):
            self.run_main("build", "--root", self.root, "--version", "v1", "--commit", "c", "--key", self.key)
        self.assertFalse(os.path.exists(os.path.join(self.root, "update", "manifest.json")))


class BuildCodeTests(unittest.TestCase):
    """`build --channel code`: 런처 자신의 코드 묶음(launcher/SELF_UPDATE.md)."""

    FILES = {"launcher/__init__.py": b"", "launcher/updater.py": b"u", "launcher/test_updater.py": b"t", "launcher/make_update.py": b"m",
             "launcher/update_public_key.txt": b"key", "launcher/runtime_manifest.json": b"{}", "launcher/README.md": b"doc",
             "tools/launcher_gui/__init__.py": b"", "tools/launcher_gui/app.py": b"a", "tools/launcher_gui/entry.py": b"e",
             "tools/launcher_gui/assets/launcher_icon.png": b"png", "tools/launcher_gui/test_core.py": b"t",
             "client/a.py": b"not code", "server/hub.py": b"not code"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "release")
        for rel, data in self.FILES.items():
            full = os.path.join(self.root, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
        self.key = os.path.join(self.tmp.name, "update-signing.key")
        make_update.genkey(self.key)
        self.public = ed25519.public_key(make_update.read_secret(self.key))

    def build(self, *extra, root=None):
        out = io.StringIO()
        with redirect_stdout(out):
            make_update.main(["build", "--channel", "code", "--root", root or self.root, "--version", "v0.7.0", "--commit", "abc", "--key", self.key, *extra])
        return out.getvalue().strip()

    def read(self, *parts):
        with open(os.path.join(self.root, "update-code", *parts), "rb") as f:
            return f.read()

    def test_코드만_복사하고_복사한_것으로_서명한다(self):
        message = self.build()
        self.assertIn("런처 코드 v0.7.0 (4개 파일", message)
        data = self.read("manifest.json")
        m = manifest.parse_verified(data, self.read("manifest.sig").decode().strip(), self.public, manifest.CODE_PRODUCT)
        self.assertEqual([f["path"] for f in m["files"]], ["launcher/__init__.py", "launcher/updater.py", "launcher_gui/__init__.py", "launcher_gui/app.py"])
        served = sorted(os.path.relpath(os.path.join(d, n), os.path.join(self.root, "update-code", "files")).replace(os.sep, "/")
                        for d, _, names in os.walk(os.path.join(self.root, "update-code", "files")) for n in names)
        self.assertEqual(served, [f["path"] for f in m["files"]])                       # 서버가 내줄 파일 = 서명한 파일
        self.assertEqual(self.read("files", "launcher_gui", "app.py"), b"a")             # tools/launcher_gui/ 가 launcher_gui/ 가 된다
        self.assertFalse(os.path.exists(os.path.join(self.root, "update")))              # 클라이언트 채널의 결과는 건드리지 않는다

    def test_공개키와_runtime_목록과_도구는_안_넣는다(self):
        self.build()
        names = [f["path"] for f in json.loads(self.read("manifest.json"))["files"]]
        for banned in ("update_public_key", "runtime_manifest", "make_update", "README", "test_", "entry.py", "assets"):
            self.assertFalse([n for n in names if banned in n], banned)

    def test_클라이언트_검증으로는_받아들여지지_않는다(self):
        self.build()
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_verified(self.read("manifest.json"), self.read("manifest.sig").decode().strip(), self.public)

    def test_min_exe(self):
        self.build("--min-exe", "4")
        self.assertEqual(json.loads(self.read("manifest.json"))["min_exe"], 4)
        self.build()
        self.assertNotIn("min_exe", json.loads(self.read("manifest.json")))

    def test_다시_만들면_같은_결과이고_옛_파일이_남지_않는다(self):
        self.build()
        first = self.read("manifest.json")
        os.remove(os.path.join(self.root, "launcher", "updater.py"))
        with open(os.path.join(self.root, "launcher", "new_module.py"), "wb") as f:
            f.write(b"n")
        self.build()
        self.assertNotEqual(self.read("manifest.json"), first)
        self.assertFalse(os.path.exists(os.path.join(self.root, "update-code", "files", "launcher", "updater.py")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "update-code", "files", "launcher", "new_module.py")))

    def test_assemble_은_서명_없이_같은_트리를_만든다(self):
        self.build()
        signed = os.path.join(self.root, "update-code", "files")
        tree = os.path.join(self.tmp.name, "tree")
        out = io.StringIO()
        with redirect_stdout(out):
            make_update.main(["assemble", "--root", self.root, "--out", tree])
        self.assertIn("[ASSEMBLE]", out.getvalue())

        def listing(base):
            return sorted((os.path.relpath(os.path.join(d, n), base), open(os.path.join(d, n), "rb").read()) for d, _, names in os.walk(base) for n in names)
        self.assertEqual(listing(tree), listing(signed))
        with open(os.path.join(tree, "stale.txt"), "w") as f:                       # 다시 만들면 먼저 비운다
            f.write("x")
        make_update.assemble_code(self.root, tree)
        self.assertFalse(os.path.exists(os.path.join(tree, "stale.txt")))

    def test_assemble_도_원본이_없으면_거절(self):
        import shutil
        shutil.rmtree(os.path.join(self.root, "tools", "launcher_gui"))
        with self.assertRaises(SystemExit):
            make_update.assemble_code(self.root, os.path.join(self.tmp.name, "tree"))

    def test_원본이_없으면_만들지_않는다(self):
        import shutil
        shutil.rmtree(os.path.join(self.root, "tools", "launcher_gui"))          # 한쪽만 새 코드면 서로 어긋난다
        with self.assertRaises(SystemExit) as cm:
            self.build()
        self.assertIn("원본이 없습니다", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.root, "update-code", "manifest.json")))

    @unittest.skipIf(os.name == "nt", "심볼릭 링크 권한")
    def test_링크는_넣지_않는다(self):
        os.symlink("/etc/passwd", os.path.join(self.root, "launcher", "evil.py"))
        with self.assertRaises(SystemExit):
            self.build()
        self.assertFalse(os.path.exists(os.path.join(self.root, "update-code", "manifest.json")))

    def test_이상한_파일_이름은_만들지_않는다(self):
        with open(os.path.join(self.root, "launcher", "한글.py"), "wb") as f:
            f.write(b"x")
        with self.assertRaises(manifest.ManifestError):
            self.build()


PASS = "correct horse battery staple"
REAL_KDF_N = make_update.KDF_N


class ProtectedKeyTests(unittest.TestCase):
    """서명 개인키를 암호로 보호해 서버에 둔다(C-49 D①): 파일만으로는 서명할 수 없고, 배포할 때만 암호를 넣는다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.key = os.path.join(self.tmp.name, "update-signing.key")
        patcher = mock.patch.object(make_update, "KDF_N", 2 ** 10)       # 시험은 싼 비용으로(운영 비용은 한 시험이 따로 확인한다)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(make_update.set_passphrase, None)

    def main(self, *argv, stdin=""):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            code = make_update.main(list(argv))
        return code, out.getvalue().strip()

    def test_암호화하고_풀면_같은_키고_암호문에_키가_없다(self):
        secret = os.urandom(32)
        a, b = make_update.encrypt_secret(secret, PASS), make_update.encrypt_secret(secret, PASS)
        self.assertTrue(a.startswith("mmkey1$"))
        self.assertNotEqual(a, b)                                                   # 솔트가 달라 매번 다르다
        self.assertEqual(make_update.decrypt_secret(a, PASS), secret)
        self.assertNotIn(secret.hex(), a)
        self.assertNotIn(base64.b64encode(secret).decode(), a)

    def test_틀린_암호_바뀐_파일_깨진_파일은_끝낸다(self):
        secret = os.urandom(32)
        body = make_update.encrypt_secret(secret, PASS)
        with self.assertRaises(SystemExit):
            make_update.decrypt_secret(body, PASS + "x")
        parts = body.split("$")
        flipped = bytearray(base64.b64decode(parts[5]))
        flipped[0] ^= 1
        parts[5] = base64.b64encode(bytes(flipped)).decode()                        # 암호문을 한 비트 바꾼다
        with self.assertRaises(SystemExit):
            make_update.decrypt_secret("$".join(parts), PASS)
        parts = body.split("$")
        parts[1] = str(2 ** 30)                                                      # 비용이 상한을 넘으면 계산하지 않고 끝낸다
        with mock.patch.object(make_update.hashlib, "scrypt") as fake:
            with self.assertRaises(SystemExit):
                make_update.decrypt_secret("$".join(parts), PASS)
            fake.assert_not_called()
        for bad in ("", "mmkey1$1$2", "mmkey1$1024$8$1$!!$!!$!!", body.rsplit("$", 1)[0]):
            with self.assertRaises(SystemExit):
                make_update.decrypt_secret(bad, PASS)

    def test_짧은_암호는_거절한다(self):
        with self.assertRaises(SystemExit):
            make_update.encrypt_secret(os.urandom(32), "short")

    def test_진짜_운영_비용으로도_왕복한다(self):
        with mock.patch.object(make_update, "KDF_N", REAL_KDF_N):
            self.assertEqual(REAL_KDF_N, 2 ** 17)
            secret = os.urandom(32)
            self.assertEqual(make_update.decrypt_secret(make_update.encrypt_secret(secret, PASS), PASS), secret)

    def test_옛_평문_키_파일은_그대로_읽힌다(self):
        _, public = self.main("genkey", self.key)
        self.assertFalse(make_update.is_protected(self.key))
        self.assertEqual(ed25519.public_key(make_update.read_secret(self.key)).hex(), public)

    def test_암호가_없으면_읽지_못하고_끝낸다(self):
        self.main("genkey", self.key, "--encrypt", "--passphrase-stdin", stdin=PASS + "\n")
        self.assertTrue(make_update.is_protected(self.key))
        make_update.set_passphrase(None)
        with mock.patch.object(sys, "stdin", io.StringIO("")), self.assertRaises(SystemExit):     # 터미널도 아니고 표준 입력으로 받지도 않았다
            make_update.read_secret(self.key)

    def test_protect_는_제자리에서_보호하고_공개키는_그대로다(self):
        _, public = self.main("genkey", self.key)
        with open(self.key) as f:
            plain = f.read().strip()
        code, out = self.main("protect", self.key, "--passphrase-stdin", stdin=PASS + "\n")
        self.assertEqual((code, out), (0, public))
        with open(self.key) as f:
            body = f.read()
        self.assertTrue(body.startswith("mmkey1$"))
        self.assertNotIn(plain, body)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(self.key).st_mode), 0o600)
        self.assertEqual(self.main("pubkey", self.key, "--passphrase-stdin", stdin=PASS + "\n")[1], public)    # 암호로 읽으면 같은 키
        self.assertFalse(os.path.exists(self.key + ".tmp"))
        with self.assertRaises(SystemExit):
            self.main("protect", self.key, "--passphrase-stdin", stdin=PASS + "\n")            # 이미 보호됨

    def test_protect_는_암호_없이는_하지_않고_짧은_암호는_거절하며_키를_바꾸지_않는다(self):
        self.main("genkey", self.key)
        with open(self.key) as f:
            before = f.read()
        with self.assertRaises(SystemExit):
            self.main("protect", self.key)
        with self.assertRaises(SystemExit):
            self.main("protect", self.key, "--passphrase-stdin", stdin="short\n")
        with open(self.key) as f:
            self.assertEqual(f.read(), before)

    def test_보호된_키로_목록에_서명하고_공개키로_검증된다(self):
        _, public = self.main("genkey", self.key, "--encrypt", "--passphrase-stdin", stdin=PASS + "\n")
        root = os.path.join(self.tmp.name, "release")
        os.makedirs(os.path.join(root, "client"))
        with open(os.path.join(root, "client", "a.py"), "wb") as f:
            f.write(b"x")
        make_update.set_passphrase(PASS)
        m, out = make_update.build(root, "v9.9.9", "abc", self.key)
        with open(os.path.join(out, "manifest.json"), "rb") as f, open(os.path.join(out, "manifest.sig")) as g:
            self.assertEqual(manifest.parse_verified(f.read(), g.read().strip(), bytes.fromhex(public))["version"], "v9.9.9")
        make_update.set_passphrase(PASS + "x")                                       # 틀린 암호로는 서명하지 못한다
        with self.assertRaises(SystemExit):
            make_update.build(root, "v9.9.10", "abc", self.key)

    def test_CLI_build_는_표준_입력의_암호로_서명한다(self):
        _, public = self.main("genkey", self.key, "--encrypt", "--passphrase-stdin", stdin=PASS + "\n")
        root = os.path.join(self.tmp.name, "release")
        os.makedirs(os.path.join(root, "client"))
        with open(os.path.join(root, "client", "a.py"), "wb") as f:
            f.write(b"x")
        code, out = self.main("build", "--root", root, "--version", "v1.2.3", "--commit", "abc", "--key", self.key, "--passphrase-stdin", stdin=PASS + "\n")
        self.assertEqual(code, 0)
        self.assertIn("v1.2.3", out)

    def test_runtime_목록_서명도_보호된_키를_받는다(self):
        self.main("genkey", self.key, "--encrypt", "--passphrase-stdin", stdin=PASS + "\n")
        src = os.path.join(self.tmp.name, "rt")
        os.makedirs(src)
        with open(os.path.join(src, "python.exe"), "wb") as f:
            f.write(b"MZ")
        lst = os.path.join(self.tmp.name, "list.json")
        make_runtime.make_list(src, "py312-test", lst)
        out_dir = os.path.join(self.tmp.name, "out")
        os.makedirs(out_dir)
        stdout = io.StringIO()
        with redirect_stdout(stdout), mock.patch.object(sys, "stdin", io.StringIO(PASS + "\n")):
            code = make_runtime.main(["sign", lst, "--key", self.key, "--out-dir", out_dir, "--passphrase-stdin"])
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(os.path.join(out_dir, runtime.MANIFEST_NAME)))


class DeployScriptTests(unittest.TestCase):
    """deploy.sh 가 암호로 보호된 서명 키를 다루는 방법(정적 확인): 암호는 표준 입력으로만, 없거나 틀리면 배포를 시작하기 전에 끝낸다."""

    def setUp(self):
        with open(os.path.join(_ROOT, "server", "deploy", "deploy.sh"), encoding="utf-8") as f:
            self.text = f.read()

    @unittest.skipUnless(shutil.which("bash") and os.name != "nt", "bash 가 필요함")
    def test_문법이_맞다(self):
        r = subprocess.run(["bash", "-n", os.path.join(_ROOT, "server", "deploy", "deploy.sh")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_보호된_키는_표준_입력의_암호로_서명하고_명령행에_암호를_주지_않는다(self):
        for needle in ("mmkey1$", "--passphrase-stdin", "unset SIGN_PASS"):                # 쓴 뒤에는 지운다
            self.assertTrue(needle in self.text, needle)
        self.assertFalse("--passphrase " in self.text)

    def test_암호가_없거나_틀리면_배포를_시작하기_전에_끝낸다(self):
        for needle in ("서명 키의 암호가 필요합니다", "서명 키의 암호가 맞지 않습니다"):
            self.assertTrue(needle in self.text, needle)


if __name__ == "__main__":
    unittest.main()
