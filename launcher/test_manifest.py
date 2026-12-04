"""manifest.py 시험: 목록 만들기, 서명, 위조 거절, 경로 규칙, 설치된 폴더와의 대조. 실행: python3 -m unittest discover -s launcher"""
import base64
import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import ed25519, manifest  # noqa: E402

SECRET = bytes(range(32))
PUBLIC = ed25519.public_key(SECRET)


def write(root, rel, data=b"x"):
    full = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(data)


def make_tree(root):
    write(root, "client/__main__.py", b"print('client')\n")
    write(root, "client/app/main.qml", "한글 QML\n".encode())
    write(root, "sim/race.py", b"x" * 1000)
    write(root, "sim/bot_assets/a.npz", bytes(range(256)))
    write(root, "sdk/bundle.py", b"y")
    write(root, "common/wire.py", b"z")
    # 릴리스에서 빠져야 하는 것들
    write(root, "client/test_x.py")
    write(root, "sim/test_race.py")
    write(root, "client/README.md")
    write(root, "client/viewer/screenshots/race.png")
    write(root, "client/__pycache__/m.cpython-312.pyc")
    write(root, "server/hub.py")        # 관리하는 폴더가 아니다
    write(root, "docs/PROTOCOL.md")


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        make_tree(self.root)

    def test_관리하는_폴더의_프로그램_파일만_들어간다(self):
        m = manifest.build(self.root, "v1.2.3", "abc123")
        self.assertEqual([f["path"] for f in m["files"]],
                         ["client/__main__.py", "client/app/main.qml", "common/wire.py", "sdk/bundle.py", "sim/bot_assets/a.npz", "sim/race.py"])
        self.assertEqual((m["format"], m["product"], m["version"], m["commit"]), (1, "machinemusume", "v1.2.3", "abc123"))
        self.assertEqual(m["total_size"], sum(f["size"] for f in m["files"]))
        by_path = {f["path"]: f for f in m["files"]}
        self.assertEqual(by_path["sim/race.py"]["size"], 1000)
        self.assertEqual(len(by_path["sim/race.py"]["sha256"]), 64)

    def test_같은_입력은_같은_바이트(self):
        a = manifest.canonical(manifest.build(self.root, "v1", "c"))
        b = manifest.canonical(manifest.build(self.root, "v1", "c"))
        self.assertEqual(a, b)
        write(self.root, "sdk/bundle.py", b"changed")
        self.assertNotEqual(a, manifest.canonical(manifest.build(self.root, "v1", "c")))

    def test_심볼릭_링크는_거절(self):
        if os.name == "nt":
            self.skipTest("Windows 는 심볼릭 링크를 만들려면 권한이 필요하다")
        os.symlink("/etc/passwd", os.path.join(self.root, "client", "link.py"))
        with self.assertRaises(manifest.ManifestError):
            manifest.build(self.root, "v1", "c")


class PathRuleTests(unittest.TestCase):
    def test_안전한_경로는_통과(self):
        for p in ("client/a.py", "sim/bot_assets/lurcher.npz", "sdk/core.wasm", "common/wire.py", "client/app/Main-2.qml", "sim/x_y.z.py"):
            self.assertEqual(manifest.check_path(p), p)

    def test_위험한_경로는_거절(self):
        bad = ["", None, 5, "client", "client/", "/etc/passwd", "client/../server/hub.py", "client/./a.py", "client//a.py", "..", "../client/a.py",
               "client\\a.py", "C:/Windows/x.py", "C:client/a.py", "server/hub.py", "launcher/x.py", "docs/a.py",
               "client/CON", "client/nul.txt", "client/COM1.py", "client/Lpt9", "client/a.py.", "client/a b.py", "client/한글.py",
               "client/.hidden", "client/.git/config", "client/a:b", "client/a\x00b", "client/" + "a" * 250, "sim/a/../../x", "client/~a"]
        for p in bad:
            with self.subTest(path=p):
                with self.assertRaises(manifest.ManifestError):
                    manifest.check_path(p)


class ValidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        make_tree(self.tmp.name)
        self.m = manifest.build(self.tmp.name, "v1", "c")

    def broken(self, mutate):
        m = copy.deepcopy(self.m)
        mutate(m)
        with self.assertRaises(manifest.ManifestError):
            manifest.validate(m)

    def test_모양이_틀리면_거절(self):
        self.broken(lambda m: m.update(format=2))
        self.broken(lambda m: m.update(product="other"))
        self.broken(lambda m: m.update(version=""))
        self.broken(lambda m: m.update(commit=5))
        self.broken(lambda m: m.update(files=[]))
        self.broken(lambda m: m.update(files="x"))
        self.broken(lambda m: m.update(total_size=1))
        self.broken(lambda m: m["files"][0].update(size=-1))
        self.broken(lambda m: m["files"][0].update(size=True))
        self.broken(lambda m: m["files"][0].update(sha256="ab"))
        self.broken(lambda m: m["files"][0].update(sha256="A" * 64))
        self.broken(lambda m: m["files"][0].update(path="../x"))
        self.broken(lambda m: m["files"][0].update(extra=1))
        self.broken(lambda m: m["files"].append(dict(m["files"][0])))                                     # 같은 경로 두 번
        self.broken(lambda m: m["files"].append({**m["files"][0], "path": m["files"][0]["path"].upper().replace("CLIENT", "client")}))  # 대소문자만 다른 경로
        self.assertEqual(manifest.validate(self.m), self.m)


class SignatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        make_tree(self.tmp.name)
        self.m = manifest.build(self.tmp.name, "v1", "c")
        self.data, self.sig = manifest.sign(self.m, SECRET)

    def test_서명한_것은_검증하고_파싱한다(self):
        self.assertEqual(manifest.parse_verified(self.data, self.sig, PUBLIC), self.m)

    def test_내용이_바뀌면_거절(self):
        tampered = self.data.replace(b'"version":"v1"', b'"version":"v9"')
        self.assertNotEqual(tampered, self.data)
        with self.assertRaisesRegex(manifest.ManifestError, "서명"):
            manifest.parse_verified(tampered, self.sig, PUBLIC)
        m = copy.deepcopy(self.m)
        m["files"][0]["sha256"] = "0" * 64  # 파일 해시를 바꿔 악성 파일을 받게 하는 공격
        with self.assertRaisesRegex(manifest.ManifestError, "서명"):
            manifest.parse_verified(manifest.canonical(m), self.sig, PUBLIC)

    def test_다른_키로_서명했거나_서명이_이상하면_거절(self):
        other_public = ed25519.public_key(bytes(31) + b"\x07")
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_verified(self.data, self.sig, other_public)
        bad_sig = bytearray(base64.b64decode(self.sig))
        bad_sig[10] ^= 1
        for sig in (base64.b64encode(bytes(bad_sig)).decode(), "", "not base64!!", self.sig[:-4], None):
            with self.subTest(sig=str(sig)[:12]):
                with self.assertRaises(manifest.ManifestError):
                    manifest.parse_verified(self.data, sig, PUBLIC)

    def test_서명이_맞아도_표준_형식이_아니거나_규칙에_어긋나면_거절(self):
        # 키 순서나 공백이 다른 JSON 은 같은 내용이어도 서명한 바이트가 아니므로, 서명했더라도 받지 않는다
        pretty = json.dumps(self.m, indent=2).encode()
        sig = base64.b64encode(ed25519.sign(SECRET, pretty)).decode()
        with self.assertRaisesRegex(manifest.ManifestError, "표준 형식"):
            manifest.parse_verified(pretty, sig, PUBLIC)
        evil = copy.deepcopy(self.m)
        evil["files"][0]["path"] = "client/../../x"   # 비밀키를 가진 쪽의 실수여도 경로 규칙은 지킨다
        data = manifest.canonical(evil)
        sig = base64.b64encode(ed25519.sign(SECRET, data)).decode()
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_verified(data, sig, PUBLIC)
        with self.assertRaises(manifest.ManifestError):
            manifest.sign(evil, SECRET)


class VerifyTreeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "src")
        self.dst = os.path.join(self.tmp.name, "dst")
        make_tree(self.src)
        self.m = manifest.build(self.src, "v1", "c")
        for f in self.m["files"]:  # 설치된 폴더를 만든다
            with open(os.path.join(self.src, *f["path"].split("/")), "rb") as r:
                write(self.dst, f["path"], r.read())

    def test_같으면_문제없다(self):
        problems = manifest.verify_tree(self.dst, self.m)
        self.assertFalse(problems)
        self.assertEqual(problems.need_download, [])

    def test_빠진_파일과_고친_파일과_낯선_파일을_찾는다(self):
        os.remove(os.path.join(self.dst, "common", "wire.py"))
        write(self.dst, "sdk/bundle.py", b"y!")                   # 크기가 다르다
        write(self.dst, "sim/race.py", b"y" * 1000)               # 크기는 같고 내용이 다르다
        write(self.dst, "client/sitecustomize.py", b"evil")      # 낯선 파일(import 경로를 가로챌 수 있다)
        write(self.dst, "client/__pycache__/x.cpython-312.pyc")  # 바이트코드도 낯선 파일이다
        problems = manifest.verify_tree(self.dst, self.m)
        self.assertEqual(problems.missing, ["common/wire.py"])
        self.assertEqual(problems.changed, ["sdk/bundle.py", "sim/race.py"])
        self.assertEqual(problems.extra, ["client/__pycache__/x.cpython-312.pyc", "client/sitecustomize.py"])
        self.assertEqual(problems.need_download, ["common/wire.py", "sdk/bundle.py", "sim/race.py"])

    def test_관리하지_않는_폴더의_파일은_상관없다(self):
        write(self.dst, "models/my_model.zip", b"mine")   # 모델 주입은 허용된다 (관리하는 폴더 밖)
        write(self.dst, "user/settings.json", b"{}")
        self.assertFalse(manifest.verify_tree(self.dst, self.m))

    def test_파일_자리에_폴더가_있거나_링크면_위반(self):
        os.remove(os.path.join(self.dst, "sdk", "bundle.py"))
        os.makedirs(os.path.join(self.dst, "sdk", "bundle.py"))
        self.assertEqual(manifest.verify_tree(self.dst, self.m).missing + manifest.verify_tree(self.dst, self.m).changed, ["sdk/bundle.py"])
        if os.name != "nt":
            os.rmdir(os.path.join(self.dst, "sdk", "bundle.py"))
            os.symlink(os.path.join(self.dst, "common", "wire.py"), os.path.join(self.dst, "sdk", "bundle.py"))
            self.assertIn("sdk/bundle.py", manifest.verify_tree(self.dst, self.m).changed)
            os.remove(os.path.join(self.dst, "sdk", "bundle.py"))
            os.symlink("/etc/passwd", os.path.join(self.dst, "client", "evil_link"))
            self.assertIn("client/evil_link", manifest.verify_tree(self.dst, self.m).extra)

    def test_설치_폴더가_없으면_전부_빠진_것(self):
        problems = manifest.verify_tree(os.path.join(self.tmp.name, "none"), self.m)
        self.assertEqual(len(problems.missing), len(self.m["files"]))


class ClientManifestUnchangedTests(unittest.TestCase):
    """런처 코드 채널을 더하면서 **클라이언트 목록의 바이트가 바뀌면 안 된다**: 이미 나간 런처(exe)가 새 서버의 목록을 거절하면 업데이트를 영영 못 받는다."""

    def test_같은_파일이면_일반화_이전과_같은_바이트(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rel, data in (("client/a.py", b"x"), ("client/sub/b.py", b"hello"), ("sdk/c.py", b""), ("common/d.py", b"\n"), ("sim/e.txt", b"abc"),
                              ("client/test_x.py", b"no"), ("client/README.md", b"no"), ("client/__pycache__/a.pyc", b"no")):
                write(tmp, rel, data)
            data = manifest.canonical(manifest.build(tmp, "v1", "c"))
        self.assertEqual(hashlib.sha256(data).hexdigest(), "e17bb706785bfabb946685a1e3ba404d2cafdb6c5ffff3569c7d4d53e75a1467")
        self.assertNotIn(b"min_exe", data)

    def test_옛_런처의_규칙_그대로_코드_목록을_거절한다(self):
        code = {"format": 1, "product": manifest.CODE_PRODUCT, "version": "v1", "commit": "c", "total_size": 1,
                "files": [{"path": "launcher/a.py", "size": 1, "sha256": "0" * 64}]}
        with self.assertRaises(manifest.ManifestError):
            manifest.validate(code)                       # 기본(클라이언트) 규칙은 코드 목록을 받지 않는다
        self.assertIs(manifest.validate(code, manifest.CODE_PRODUCT), code)
        client = {**code, "product": manifest.PRODUCT, "files": [{"path": "client/a.py", "size": 1, "sha256": "0" * 64}]}
        with self.assertRaises(manifest.ManifestError):
            manifest.validate(client, manifest.CODE_PRODUCT)   # 반대로도 거절한다


class CodeManifestTests(unittest.TestCase):
    """런처 자신의 코드 목록(product=machinemusume-code, 폴더 launcher, launcher_gui)."""

    def make(self, root):
        for rel, data in (("launcher/__init__.py", b""), ("launcher/updater.py", b"u"), ("launcher_gui/app.py", b"a"), ("launcher_gui/core.py", b"c"),
                          # 빠져야 하는 것: 시험, 문서, 만드는 도구, 공개키, runtime 목록, exe 진입 파일, 아이콘 원본, 바이트코드
                          ("launcher/test_x.py", b"t"), ("launcher/README.md", b"m"), ("launcher/make_update.py", b"m"), ("launcher/make_runtime.py", b"m"),
                          ("launcher/update_public_key.txt", b"k"), ("launcher/runtime_manifest.json", b"{}"), ("launcher/runtime_manifest.sig", b"s"),
                          ("launcher/build_exe.bat", b"b"), ("launcher/exe_entry.py", b"e"), ("launcher_gui/entry.py", b"e"),
                          ("launcher_gui/assets/launcher_icon.png", b"p"), ("launcher_gui/assets/make_icons.py", b"i"),
                          ("launcher/__pycache__/a.pyc", b"p"), ("client/a.py", b"not code")):
            write(root, rel, data)

    def test_코드_목록은_코드만_담는다(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make(tmp)
            m = manifest.build(tmp, "v1", "c", product=manifest.CODE_PRODUCT)
        self.assertEqual([f["path"] for f in m["files"]], ["launcher/__init__.py", "launcher/updater.py", "launcher_gui/app.py", "launcher_gui/core.py"])
        self.assertEqual(m["product"], manifest.CODE_PRODUCT)
        self.assertNotIn("min_exe", m)

    def test_공개키와_runtime_목록은_코드_묶음에_없다(self):
        """디스크의 코드가 신뢰의 뿌리(공개키)나 exe 의 runtime 짝을 바꿀 수 없어야 한다."""
        for rel in ("launcher/update_public_key.txt", "launcher/runtime_manifest.json", "launcher/runtime_manifest.sig"):
            self.assertTrue(manifest.is_excluded(rel, manifest.CODE_PRODUCT), rel)
            self.assertFalse(manifest.is_excluded(rel), rel)        # 같은 이름이 클라이언트 목록(기본 규칙)에서는 빠지지 않는다: 규칙은 product 마다 따로다

    def test_클라이언트_목록은_코드_폴더를_받지_않는다(self):
        with self.assertRaises(manifest.ManifestError):
            manifest.check_path("launcher/a.py")
        manifest.check_path("launcher/a.py", manifest.CODE_DIRS)
        manifest.check_path("launcher_gui/a.py", manifest.CODE_DIRS)
        with self.assertRaises(manifest.ManifestError):
            manifest.check_path("client/a.py", manifest.CODE_DIRS)
        with self.assertRaises(manifest.ManifestError):
            manifest.check_path("launcher_gui", manifest.CODE_DIRS)

    def test_min_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make(tmp)
            m = manifest.build(tmp, "v1", "c", product=manifest.CODE_PRODUCT, min_exe=3)
        self.assertEqual(m["min_exe"], 3)
        manifest.validate(m, manifest.CODE_PRODUCT)
        for bad in (0, -1, True, "3", 2.5, None, 10**7):
            with self.subTest(min_exe=bad):
                with self.assertRaises(manifest.ManifestError):
                    manifest.validate({**m, "min_exe": bad}, manifest.CODE_PRODUCT)
        client = {"format": 1, "product": manifest.PRODUCT, "version": "v", "commit": "c", "total_size": 0, "files": [], "min_exe": 3}
        with self.assertRaises(manifest.ManifestError):
            manifest.validate({**client, "files": [{"path": "client/a.py", "size": 0, "sha256": "0" * 64}]})   # min_exe 는 코드 목록에만 있다

    def test_서명하고_검증한다_product_가_다르면_서명이_맞아도_거절(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make(tmp)
            m = manifest.build(tmp, "v1", "c", product=manifest.CODE_PRODUCT)
        data, sig = manifest.sign(m, SECRET, manifest.CODE_PRODUCT)
        self.assertEqual(manifest.parse_verified(data, sig, PUBLIC, manifest.CODE_PRODUCT)["version"], "v1")
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_verified(data, sig, PUBLIC)    # 코드 목록을 클라이언트 목록 자리에 받지 않는다 (서명이 맞아도)
        with self.assertRaises(manifest.ManifestError):
            manifest.sign(m, SECRET)

    def test_낯선_파일_검사는_그_product_의_폴더에만(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            self.make(src)
            m = manifest.build(src, "v1", "c", product=manifest.CODE_PRODUCT)
            for f in m["files"]:
                with open(os.path.join(src, *f["path"].split("/")), "rb") as fh:
                    write(dst, f["path"], fh.read())
            self.assertFalse(manifest.verify_tree(dst, m))
            write(dst, "state.json", b"{}")                          # 설치 폴더 바로 아래의 파일은 관리하는 폴더 밖이라 낯선 것이 아니다
            write(dst, "client/anything.py", b"x")                   # 클라이언트 폴더도 코드 목록의 관심 밖이다
            self.assertFalse(manifest.verify_tree(dst, m))
            write(dst, "launcher/evil.py", b"x")
            write(dst, "launcher_gui/__pycache__/app.pyc", b"x")
            self.assertEqual(manifest.verify_tree(dst, m).extra, ["launcher/evil.py", "launcher_gui/__pycache__/app.pyc"])


if __name__ == "__main__":
    unittest.main()
