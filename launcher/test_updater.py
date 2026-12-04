"""updater.py 시험(서버 없이, 서버를 흉내 내는 가짜 연결로): 처음 설치, 고친 파일 복구, 새 버전, 낯선 파일 삭제, 그리고 서버가 거짓말을 하거나
받다가 실패할 때 설치 폴더가 그대로인지. 실제 서버와의 통신은 tests/test_launcher_update.py. 실행: python3 -m unittest discover -s launcher"""
import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import ed25519, manifest, updater  # noqa: E402
from launcher.connection import ChannelUnsupported, IntegrityError, LauncherError, ServerError, check_content  # noqa: E402

SECRET = bytes(range(32))
PUBLIC = ed25519.public_key(SECRET)
V1 = {"client/__main__.py": b"print('v1')\n", "client/app/Main.qml": "화면 v1\n".encode(), "sim/race.py": b"r" * 3000,
      "sdk/bundle.py": b"b1", "common/wire.py": b"w1", "client/__init__.py": b""}
V2 = {**{k: v for k, v in V1.items() if k != "sdk/bundle.py"}, "sim/race.py": b"R" * 3500, "client/new_feature.py": b"n"}   # 파일 하나 바뀜, 하나 사라짐, 하나 새로 생김


def write(root, rel, data=b"x"):
    full = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(data)


def release(files, version, secret=SECRET):
    """서버가 내줄 한 릴리스: (매니페스트 바이트, 서명, 파일들)."""
    with tempfile.TemporaryDirectory() as tmp:
        for rel, data in files.items():
            write(tmp, rel, data)
        data, sig = manifest.sign(manifest.build(tmp, version, "c-" + version), secret)
    return data, sig, dict(files)


class FakeConnection:
    """서버를 흉내 낸다. tamper: {이름: 바이트} 로 그 이름의 내용을 바꿔서 준다. fail_on: 이 이름을 받으려 하면 통신 실패."""

    def __init__(self, rel, tamper=None, fail_on=None, available=True, signature=None):
        self.data, self.sig, self.files = rel
        self.tamper, self.fail_on, self.available = tamper or {}, fail_on, available
        self.signature = signature
        self.fetched = []

    def info(self):
        if not self.available:
            return {"available": False}
        return {"available": True, "version": "?", "manifest_size": len(self.data), "manifest_sha256": hashlib.sha256(self.data).hexdigest(),
                "signature": self.signature or self.sig}

    def fetch(self, name, size, sha256=None, progress=None):
        self.fetched.append(name)
        if name == self.fail_on:
            raise LauncherError("통신 실패(시험)")
        data = self.tamper.get(name, self.data if name == "manifest" else self.files[name])
        if progress:
            progress(len(data))
        return check_content(name, data, size, sha256)


def snapshot(root):
    """폴더의 (경로 -> 내용) 전체."""
    out = {}
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            full = os.path.join(dirpath, name)
            with open(full, "rb") as f:
                out[os.path.relpath(full, root).replace(os.sep, "/")] = f.read()
    return out


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "install")
        self.v1, self.v2 = release(V1, "v1"), release(V2, "v2")

    def installed(self):
        return {k: v for k, v in snapshot(self.dir).items() if k.split("/")[0] in manifest.MANAGED_DIRS}

    def test_처음_설치하면_전부_받고_다음에는_받을_것이_없다(self):
        conn = FakeConnection(self.v1)
        result = updater.sync(conn, self.dir, PUBLIC)
        self.assertIsInstance(result, updater.Updated)
        self.assertEqual((result.version, result.previous, sorted(result.downloaded)), ("v1", None, sorted(V1)))
        self.assertEqual(self.installed(), V1)
        self.assertEqual(updater.verify_installed(self.dir, PUBLIC)["version"], "v1")   # 서버 없이도 검증된다
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".u")))
        again = FakeConnection(self.v1)
        self.assertIsInstance(updater.sync(again, self.dir, PUBLIC), updater.UpToDate)
        self.assertEqual(again.fetched, ["manifest"])  # 목록만 받고 파일은 받지 않았다

    def test_고친_파일과_지운_파일과_낯선_파일을_되돌린다(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        write(self.dir, "sim/race.py", b"cheat" * 600)                        # 고친 파일 (크기도 다르다)
        write(self.dir, "common/wire.py", b"w2")                              # 같은 크기로 고친 파일
        os.remove(os.path.join(self.dir, "sdk", "bundle.py"))                 # 지운 파일
        write(self.dir, "client/sitecustomize.py", b"import os")              # 낯선 파일: import 경로를 가로챈다
        write(self.dir, "client/__pycache__/main.cpython-312.pyc", b"\0")      # 바이트코드
        write(self.dir, "models/mine.zip", b"my model")                        # 모델 주입은 관리하는 폴더 밖이라 그대로다
        conn = FakeConnection(self.v1)
        result = updater.sync(conn, self.dir, PUBLIC)
        self.assertEqual(sorted(result.downloaded), ["common/wire.py", "sdk/bundle.py", "sim/race.py"])  # 어긋난 것만 받았다
        self.assertEqual(sorted(conn.fetched), sorted(["manifest", "common/wire.py", "sdk/bundle.py", "sim/race.py"]))
        self.assertEqual(sorted(result.removed), ["client/__pycache__/main.cpython-312.pyc", "client/sitecustomize.py"])
        self.assertEqual(self.installed(), V1)
        self.assertEqual(snapshot(self.dir)["models/mine.zip"], b"my model")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "client", "__pycache__")))

    def test_새_버전은_바뀐_것만_받고_사라진_파일은_지운다(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        conn = FakeConnection(self.v2)
        result = updater.sync(conn, self.dir, PUBLIC)
        self.assertEqual((result.version, result.previous), ("v2", "v1"))
        self.assertEqual(sorted(result.downloaded), ["client/new_feature.py", "sim/race.py"])
        self.assertEqual(result.removed, ["sdk/bundle.py"])
        self.assertEqual(self.installed(), V2)
        self.assertEqual(updater.verify_installed(self.dir, PUBLIC)["version"], "v2")

    def test_진행_상황을_알린다(self):
        seen = []
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC, progress=lambda stage, done, total: seen.append((stage, done, total)))
        self.assertEqual(seen[-1], ("파일", sum(len(v) for v in V1.values()), sum(len(v) for v in V1.values())))

    # ---- 서버가 거짓말을 하거나 실패할 때: 설치 폴더는 그대로여야 한다 ----

    def assert_untouched(self, before):
        self.assertEqual(snapshot(self.dir), before)
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".u")))

    def test_서명이_틀린_목록은_받지_않는다(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        before = snapshot(self.dir)
        evil = release(V2, "v2", secret=bytes(31) + b"\x09")  # 다른 키로 서명한 (공격자의) 업데이트
        with self.assertRaisesRegex(IntegrityError, "믿을 수 없"):
            updater.sync(FakeConnection(evil), self.dir, PUBLIC)
        self.assert_untouched(before)
        bad_sig = base64.b64encode(bytes(64)).decode()
        with self.assertRaises(IntegrityError):
            updater.sync(FakeConnection(self.v2, signature=bad_sig), self.dir, PUBLIC)
        self.assert_untouched(before)

    def test_서버가_파일_내용을_바꿔서_주면_거절하고_설치_폴더는_그대로(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        before = snapshot(self.dir)
        with self.assertRaises(IntegrityError):
            updater.sync(FakeConnection(self.v2, tamper={"sim/race.py": b"R" * 3500 + b"!"}), self.dir, PUBLIC)   # 크기가 다르다
        self.assert_untouched(before)
        with self.assertRaisesRegex(IntegrityError, "SHA-256"):
            updater.sync(FakeConnection(self.v2, tamper={"client/new_feature.py": b"x"}), self.dir, PUBLIC)       # 크기는 같고 내용이 다르다
        self.assert_untouched(before)
        self.assertEqual(updater.verify_installed(self.dir, PUBLIC)["version"], "v1")  # 이전 버전은 여전히 온전하다

    def test_받다가_실패하면_설치_폴더는_그대로(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        before = snapshot(self.dir)
        with self.assertRaises(LauncherError):
            updater.sync(FakeConnection(self.v2, fail_on="client/new_feature.py"), self.dir, PUBLIC)
        self.assert_untouched(before)

    def test_목록의_크기와_해시를_서버_말이_아니라_서명된_목록으로_대조한다(self):
        """서버가 update_info 의 manifest_sha256 을 거짓으로 줘도 서명된 목록의 값으로 확인하므로 파일은 속지 않는다. 목록 자체는 info 의 해시로도 대조한다."""
        conn = FakeConnection(self.v1)
        info = conn.info()
        conn.info = lambda: {**info, "manifest_sha256": "0" * 64}
        with self.assertRaisesRegex(IntegrityError, "SHA-256"):
            updater.sync(conn, self.dir, PUBLIC)
        conn = FakeConnection(self.v1)
        conn.info = lambda: {**info, "manifest_size": 0}
        with self.assertRaises(IntegrityError):
            updater.sync(conn, self.dir, PUBLIC)

    def test_서버가_업데이트를_제공하지_않으면(self):
        with self.assertRaisesRegex(LauncherError, "제공하지 않"):
            updater.sync(FakeConnection(self.v1, available=False), self.dir, PUBLIC)

    def test_서버_접속_없이_실행_전_검사(self):
        with self.assertRaisesRegex(LauncherError, "목록이 없"):
            updater.verify_installed(self.dir, PUBLIC)
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        updater.verify_installed(self.dir, PUBLIC)
        write(self.dir, "client/__main__.py", b"print('cheat')\n")
        with self.assertRaisesRegex(LauncherError, "다릅니다"):
            updater.verify_installed(self.dir, PUBLIC)
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)  # 복구
        updater.verify_installed(self.dir, PUBLIC)

    def test_저장된_목록을_고치면_서명이_맞지_않아_믿지_않는다(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        mpath = os.path.join(self.dir, "manifest.json")
        with open(mpath, "rb") as f:
            data = f.read()
        # 사용자가 파일을 고친 뒤 목록의 해시도 같이 고쳐서 검사를 통과시키려는 시도
        cheat = b"print('cheat')\n"
        write(self.dir, "client/__main__.py", cheat)
        m = json.loads(data)
        for entry in m["files"]:
            if entry["path"] == "client/__main__.py":
                entry["sha256"], entry["size"] = hashlib.sha256(cheat).hexdigest(), len(cheat)
        m["total_size"] = sum(e["size"] for e in m["files"])
        with open(mpath, "wb") as f:
            f.write(manifest.canonical(m))
        with self.assertRaisesRegex(LauncherError, "믿을 수 없"):
            updater.verify_installed(self.dir, PUBLIC)
        # 서버에서 다시 받으면 복구된다
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        self.assertEqual(self.installed(), V1)

    def test_서명_파일이_없거나_망가져도_거절(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        spath = os.path.join(self.dir, "manifest.sig")
        os.remove(spath)
        with self.assertRaises(LauncherError):
            updater.verify_installed(self.dir, PUBLIC)
        with open(spath, "w") as f:
            f.write("???")
        with self.assertRaises(LauncherError):
            updater.verify_installed(self.dir, PUBLIC)

    def test_파일_자리가_폴더나_링크여도_교체한다(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        target = os.path.join(self.dir, "common", "wire.py")
        os.remove(target)
        os.makedirs(os.path.join(target, "sub"))
        write(self.dir, "common/wire.py/sub/x.py", b"x")
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        self.assertEqual(self.installed(), V1)
        if os.name != "nt":
            os.remove(target)
            os.symlink("/etc/hostname", target)
            updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
            self.assertFalse(os.path.islink(target))
            self.assertEqual(self.installed(), V1)


class HardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "install")
        self.v1, self.v2 = release(V1, "v1.0.0"), release(V2, "v2.0.0")

    def test_낮은_버전은_서명이_맞아도_받지_않는다(self):
        """롤백 공격: 서버(또는 중간자)가 옛 버전의 서명된 목록을 다시 내주는 것. 설치된 것은 그대로다."""
        updater.sync(FakeConnection(self.v2), self.dir, PUBLIC)
        before = snapshot(self.dir)
        with self.assertRaisesRegex(IntegrityError, "낮은 버전"):
            updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        self.assertEqual(snapshot(self.dir), before)
        self.assertEqual(updater.verify_installed(self.dir, PUBLIC)["version"], "v2.0.0")
        updater.sync(FakeConnection(self.v2), self.dir, PUBLIC)  # 같은 버전은 괜찮다

    def test_설치된_버전은_서명이_맞는_저장된_목록에서만_읽는다(self):
        """사용자가 저장된 목록의 버전을 높여 써서 업데이트를 막지 못한다 (서명이 틀리면 설치된 버전이 없는 것으로 본다)."""
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        mpath = os.path.join(self.dir, "manifest.json")
        with open(mpath, "rb") as f:
            data = f.read()
        with open(mpath, "wb") as f:
            f.write(data.replace(b'"version":"v1.0.0"', b'"version":"v99.0.0"'))
        self.assertIsNone(updater.installed_version(self.dir, PUBLIC))
        result = updater.sync(FakeConnection(self.v2), self.dir, PUBLIC)  # 막히지 않고 업데이트된다
        self.assertEqual(result.version, "v2.0.0")

    def test_버전_비교(self):
        self.assertLess(updater.version_key("v0.3.0"), updater.version_key("v0.10.0"))
        self.assertLess(updater.version_key("v1.9.9"), updater.version_key("v2.0.0"))
        self.assertIsNone(updater.version_key("latest"))
        self.assertIsNone(updater.version_key(None))
        updater.sync(FakeConnection(release(V1, "nightly")), self.dir, PUBLIC)   # 숫자가 없는 버전 이름은 비교하지 않는다
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)

    @unittest.skipIf(os.name == "nt", "심볼릭 링크를 만들려면 권한이 필요하다")
    def test_관리하는_폴더가_링크로_바뀌어_있으면_링크를_지우고_다시_받는다(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        os.rename(os.path.join(self.dir, "common"), elsewhere)         # 폴더를 밖으로 옮기고
        os.symlink(elsewhere, os.path.join(self.dir, "common"))        # 그 자리에 링크를 둔다 (파일 내용은 그대로여도)
        self.assertTrue(manifest.verify_tree(self.dir, self.v1_manifest()))
        with self.assertRaises(LauncherError):
            updater.verify_installed(self.dir, PUBLIC)
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        self.assertFalse(os.path.islink(os.path.join(self.dir, "common")))
        updater.verify_installed(self.dir, PUBLIC)
        with open(os.path.join(elsewhere, "wire.py"), "rb") as f:
            self.assertEqual(f.read(), b"w1")                          # 링크가 가리키던 밖의 폴더는 건드리지 않았다

    @unittest.skipIf(os.name == "nt", "심볼릭 링크를 만들려면 권한이 필요하다")
    def test_중간_폴더가_링크여서_밖으로_쓰게_되면_링크를_치우고_밖에는_쓰지_않는다(self):
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(outside)
        shutil.rmtree(os.path.join(self.dir, "client", "app"))
        os.symlink(outside, os.path.join(self.dir, "client", "app"))    # client/app 이 밖을 가리킨다 (새 버전은 client/app/Main.qml 을 바꾼다)
        v1b = release({**V1, "client/app/Main.qml": "바뀐 화면\n".encode()}, "v1.1.0")
        result = updater.sync(FakeConnection(v1b), self.dir, PUBLIC)
        self.assertIn("client/app", result.removed)                      # 링크를 지우고
        self.assertEqual(os.listdir(outside), [])                       # 밖에는 아무것도 쓰지 않았고
        self.assertFalse(os.path.islink(os.path.join(self.dir, "client", "app")))
        self.assertEqual(updater.verify_installed(self.dir, PUBLIC)["version"], "v1.1.0")   # 제자리에 새로 받았다

    def test_쓰기_위치가_설치_폴더_밖이면_거절한다(self):
        """위의 링크 치우기를 빠져나가는 경우를 위한 이중 안전장치: 실제 경로가 설치 폴더 밖이면 쓰지 않는다."""
        os.makedirs(self.dir)
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(outside)
        self.assertTrue(updater._inside(self.dir, os.path.join(self.dir, "client")))
        self.assertFalse(updater._inside(self.dir, outside))
        self.assertFalse(updater._inside(self.dir, os.path.join(self.dir, "..", "outside")))

    def test_파일을_쓰지_못하면_런처_오류로_알린다(self):
        """윈도우에서 백신 등이 파일을 잡고 있으면 os.replace 가 PermissionError 를 낸다."""
        updater.sync(FakeConnection(self.v1), self.dir, PUBLIC)
        real = os.replace

        def deny(src, dst):
            if dst.endswith("race.py"):
                raise PermissionError(13, "다른 프로세스가 사용 중", dst)
            return real(src, dst)
        os.replace = deny
        try:
            with self.assertRaisesRegex(LauncherError, "쓰지 못"):
                updater.sync(FakeConnection(self.v2), self.dir, PUBLIC)
        finally:
            os.replace = real
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".u")))
        updater.sync(FakeConnection(self.v2), self.dir, PUBLIC)         # 풀리면 다시 되풀이하면 끝난다
        updater.verify_installed(self.dir, PUBLIC)

    def v1_manifest(self):
        return manifest.parse_verified(self.v1[0], self.v1[1], PUBLIC)


class CheckContentTests(unittest.TestCase):
    def test_크기와_해시(self):
        data = b"abc"
        self.assertEqual(check_content("f", data, 3, hashlib.sha256(data).hexdigest()), data)
        self.assertEqual(check_content("f", data, 3), data)
        with self.assertRaises(IntegrityError):
            check_content("f", data, 4)
        with self.assertRaises(IntegrityError):
            check_content("f", data, 3, "0" * 64)


CODE_V1 = {"launcher/__init__.py": b"", "launcher/updater.py": b"u1", "launcher_gui/app.py": b"a1", "launcher_gui/__init__.py": b""}
CODE_V2 = {**CODE_V1, "launcher/updater.py": b"u2", "launcher/new.py": b"n"}


def code_release(files, version, min_exe=0):
    with tempfile.TemporaryDirectory() as tmp:
        for rel, data in files.items():
            write(tmp, rel, data)
        data, sig = manifest.sign(manifest.build(tmp, version, "c-" + version, product=manifest.CODE_PRODUCT, min_exe=min_exe), SECRET, manifest.CODE_PRODUCT)
    return data, sig, dict(files)


class CodeSyncTests(unittest.TestCase):
    """런처 코드 채널(product=machinemusume-code)의 sync: 같은 절차, 다른 폴더와 product."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "code")
        self.v1, self.v2 = code_release(CODE_V1, "v1"), code_release(CODE_V2, "v2")

    def sync(self, rel, **kw):
        return updater.sync(FakeConnection(rel), self.dir, PUBLIC, product=manifest.CODE_PRODUCT, **kw)

    def files(self):
        return {k: v for k, v in snapshot(self.dir).items() if k.split("/")[0] in manifest.CODE_DIRS}

    def test_설치하고_새_버전으로_바꾸고_사라진_파일은_지운다(self):
        r = self.sync(self.v1)
        self.assertIsInstance(r, updater.Updated)
        self.assertEqual(self.files(), CODE_V1)
        self.assertIsInstance(self.sync(self.v1), updater.UpToDate)
        r = self.sync(self.v2)
        self.assertEqual((r.previous, r.version), ("v1", "v2"))
        self.assertEqual(self.files(), CODE_V2)
        self.assertEqual(updater.verify_installed(self.dir, PUBLIC, manifest.CODE_PRODUCT)["version"], "v2")

    def test_클라이언트_목록으로는_코드_설치를_검증하지_못한다(self):
        self.sync(self.v1)
        with self.assertRaises(LauncherError):
            updater.verify_installed(self.dir, PUBLIC)                      # product 가 다르다
        self.assertIsNone(updater.installed_version(self.dir, PUBLIC))      # 클라이언트 쪽의 "설치된 버전"으로 읽히지 않는다
        self.assertEqual(updater.installed_version(self.dir, PUBLIC, manifest.CODE_PRODUCT), "v1")

    def test_서버가_코드_목록_대신_클라이언트_목록을_주면_받지_않는다(self):
        """channel 을 모르는 옛 서버나 바꿔치기: 서명이 맞아도 product 가 다르다."""
        with self.assertRaises(IntegrityError):
            self.sync(release(V1, "v1"))
        self.assertEqual(snapshot(self.dir), {})

    def test_반대로_코드_목록을_클라이언트_자리에_받지_않는다(self):
        with self.assertRaises(IntegrityError):
            updater.sync(FakeConnection(self.v1), os.path.join(self.tmp.name, "client"), PUBLIC)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "client", "manifest.json")))

    def test_제공하지_않는_서버는_ChannelUnsupported(self):
        with self.assertRaises(ChannelUnsupported):
            updater.sync(FakeConnection(self.v1, available=False), self.dir, PUBLIC, product=manifest.CODE_PRODUCT)
        with self.assertRaises(LauncherError) as cm:                         # 클라이언트 채널은 지금처럼 일반 LauncherError
            updater.sync(FakeConnection(self.v1, available=False), self.dir, PUBLIC)
        self.assertNotIsInstance(cm.exception, ChannelUnsupported)

    def test_낮은_버전은_거절하고_설치된_것은_그대로(self):
        self.sync(self.v2)
        before = self.files()
        with self.assertRaises(IntegrityError):
            self.sync(self.v1)
        self.assertEqual(self.files(), before)

    def test_accept_가_거절하면_아무것도_받지_않는다(self):
        conn = FakeConnection(self.v1)

        def refuse(m):
            raise LauncherError("이 exe 로는 쓸 수 없다(시험)")

        with self.assertRaises(LauncherError):
            updater.sync(conn, self.dir, PUBLIC, product=manifest.CODE_PRODUCT, accept=refuse)
        self.assertEqual(conn.fetched, ["manifest"])                        # 목록만 받았다. 파일은 받지 않았다
        self.assertFalse(os.path.exists(os.path.join(self.dir, "launcher")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "manifest.json")))

    def test_accept_는_서명을_확인한_목록을_받는다(self):
        seen = []
        self.sync(code_release(CODE_V1, "v1", min_exe=2), accept=seen.append)
        self.assertEqual((seen[0]["version"], seen[0]["min_exe"]), ("v1", 2))
        with self.assertRaises(IntegrityError):                              # 서명이 틀린 목록은 accept 까지 가지 못한다
            updater.sync(FakeConnection(self.v2, signature=base64.b64encode(bytes(64)).decode()), self.dir, PUBLIC, product=manifest.CODE_PRODUCT, accept=seen.append)
        self.assertEqual(len(seen), 1)

    def test_낯선_파일과_변조는_코드_폴더에서도_복구한다(self):
        self.sync(self.v1)
        write(self.dir, "launcher/evil.py", b"evil")
        write(self.dir, "launcher_gui/__pycache__/app.cpython-312.pyc", b"evil")
        write(self.dir, "launcher/updater.py", b"tampered")
        r = self.sync(self.v1)
        self.assertEqual(self.files(), CODE_V1)
        self.assertEqual(sorted(r.removed), ["launcher/evil.py", "launcher_gui/__pycache__/app.cpython-312.pyc"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "launcher_gui", "__pycache__")))

    def test_관리하는_폴더_밖의_파일은_건드리지_않는다(self):
        """code/ 바로 아래의 state.json 같은 파일은 낯선 파일이 아니다."""
        self.sync(self.v1)
        write(self.dir, "state.json", b"{}")
        write(self.dir, "client/mine.py", b"mine")
        self.sync(self.v2)
        self.assertEqual(snapshot(self.dir)["state.json"], b"{}")
        self.assertIn("client/mine.py", snapshot(self.dir))


if __name__ == "__main__":
    unittest.main()
