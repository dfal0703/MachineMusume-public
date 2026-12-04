"""runtime.py(서명된 목록으로 설치된 실행 환경 검증)와 make_runtime.py(목록 만들기, 서명, 대조) 시험.
실행: python3 -m unittest discover -s launcher"""
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import ed25519, make_runtime, make_update, runtime  # noqa: E402
from launcher import manifest as appmanifest  # noqa: E402

SECRET = bytes(range(32))
PUBLIC = ed25519.public_key(SECRET)
OTHER_PUBLIC = ed25519.public_key(bytes(range(1, 33)))

# 실제 runtime 과 비슷한 모양: 실행 파일, 코드, 큰 dll/pyd, 설정, 폴더 안의 폴더
FILES = {
    "python.exe": b"MZ" + b"p" * 100,
    "python312.dll": b"d" * 300,
    "python312._pth": b"python312.zip\n.\n..\nLib\\site-packages\n",
    "Lib/site-packages/numpy/__init__.py": b"import x\n",
    "Lib/site-packages/numpy/_core/multiarray.pyd": b"P" * 5000,
    "Lib/site-packages/numpy.libs/libscipy_openblas64_-abc.dll": b"B" * 9000,
    "Lib/site-packages/PySide6/Qt6Core.dll": b"Q" * 7000,
    "Lib/site-packages/PySide6/qml/QtQuick/qmldir": b"module QtQuick\n",
    "Lib/site-packages/PySide6/__pycache__/__init__.cpython-312.pyc": b"c" * 50,
}


def write_tree(root, files):
    for rel, data in files.items():
        full = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def read_text(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def zip_bytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for rel, data in files.items():
            z.writestr(rel, data)
    return buf.getvalue()


class PathRuleTests(unittest.TestCase):
    def test_실제_runtime_에_있는_모양의_경로는_받는다(self):
        for path in FILES:
            self.assertEqual(runtime.check_path(path), path)
        for path in ("Lib/site-packages/numpy-2.5.5.dist-info/METADATA", "Lib/site-packages/wasmtime/_bindings/win32-x86_64/_wasmtime.dll",
                     "Lib/site-packages/PySide6/Qt/qml/QtQuick/Controls/Basic/impl/CheckIndicator.qml", "a+b/c~d/e(1).txt"):
            runtime.check_path(path)

    def test_위험하거나_이상한_경로는_거절(self):
        for path in ("", "/abs/x", "../x", "a/../x", "a/./x", "a//b", "a\\b", "C:x", "C:/x", "a/b/", "con.txt", "a/NUL", "a/com1.dll", "aux",
                     "한글.txt", "a b ", "a /b", ".hidden", "a/.git/x", "a/b.", "a|b", "a*b", "a?b", "a:b", "a\nb", "x" * 241, None, 5, ["a"]):
            with self.subTest(path=path):
                with self.assertRaises(runtime.RuntimeManifestError):
                    runtime.check_path(path)

    def test_공백은_이름_안에서만(self):
        runtime.check_path("Program Files/x y.txt")


class BuildAndSignTests(unittest.TestCase):
    def test_폴더와_zip_으로_만든_목록이_같다(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, FILES)
            z = os.path.join(tmp + ".zip")
            with open(z, "wb") as f:
                f.write(zip_bytes(FILES))
            self.addCleanup(os.unlink, z)
            self.assertEqual(runtime.build(tmp, "rt1"), runtime.build(z, "rt1"))

    def test_목록의_모양과_정렬_합계(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, FILES)
            m = runtime.build(tmp, "py312-1")
            self.assertEqual([f["path"] for f in m["files"]], sorted(FILES))
            self.assertEqual(m["total_size"], sum(len(d) for d in FILES.values()))
            self.assertEqual((m["format"], m["product"], m["runtime_id"]), (1, "machinemusume-runtime", "py312-1"))
            self.assertEqual(appmanifest.canonical(m), appmanifest.canonical(runtime.build(tmp, "py312-1")))  # 같은 입력이면 같은 바이트

    def test_표식_파일은_목록에_넣지_않는다(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, dict(FILES, **{".runtime_id": b"abcd"}))
            self.assertNotIn(".runtime_id", [f["path"] for f in runtime.build(tmp, "x")["files"]])

    def test_규칙에_어긋나는_경로는_한꺼번에_알려_준다(self):
        # 윈도우는 디렉터리 이름 끝의 공백을 허용하지 않아 그런 파일을 만들 수 없다: 거기서는 한글 이름 하나만 만들고, 끝 공백 규칙은 아래 시험이 목록 데이터로 본다
        bad = {"Lib/한글.py": b"1"} if os.name == "nt" else {"Lib/한글.py": b"1", "Lib/with space /x.py": b"1"}
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, dict(FILES, **bad))
            with self.assertRaises(runtime.RuntimeManifestError) as cm:
                runtime.build(tmp, "x")
            self.assertIn("한글", str(cm.exception))
            self.assertIn(f"{len(bad)}개", str(cm.exception))   # 하나씩이 아니라 한꺼번에 알려 준다

    def test_이름_끝의_공백은_경로_규칙이_거절한다(self):
        """파일을 만들지 않고 규칙만 본다(윈도우에서도 돈다)."""
        for path in ("Lib/with space /x.py", "Lib/x.py ", "Lib/dot./x.py", "Lib/x.py."):
            with self.subTest(path=path):
                with self.assertRaises(runtime.RuntimeManifestError):
                    runtime.check_path(path)

    def test_runtime_id_규칙(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, FILES)
            for bad in ("", "a b", "한글", "x" * 101, "a/b"):
                with self.subTest(runtime_id=bad):
                    with self.assertRaises(runtime.RuntimeManifestError):
                        runtime.build(tmp, bad)

    def test_대소문자만_다른_두_경로는_한_파일이다(self):
        with self.assertRaises(runtime.RuntimeManifestError):
            runtime.validate({"format": 1, "product": "machinemusume-runtime", "runtime_id": "x", "total_size": 2,
                              "files": [{"path": "A.dll", "size": 1, "sha256": "0" * 64}, {"path": "a.DLL", "size": 1, "sha256": "1" * 64}]})

    def test_합계가_다르거나_한도를_넘으면_거절(self):
        base = {"format": 1, "product": "machinemusume-runtime", "runtime_id": "x",
                "files": [{"path": "a.dll", "size": 5, "sha256": "0" * 64}]}
        runtime.validate(dict(base, total_size=5))
        for total in (4, 6, "5", None, True):
            with self.subTest(total=total), self.assertRaises(runtime.RuntimeManifestError):
                runtime.validate(dict(base, total_size=total))
        big = dict(base, files=[{"path": "a.dll", "size": runtime.MAX_TOTAL + 1, "sha256": "0" * 64}], total_size=runtime.MAX_TOTAL + 1)
        with self.assertRaises(runtime.RuntimeManifestError):
            runtime.validate(big)

    def test_서명하고_검증한다(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, FILES)
            data, sig = runtime.sign(runtime.build(tmp, "rt"), SECRET)
        self.assertEqual(runtime.parse_verified(data, sig, PUBLIC)["runtime_id"], "rt")
        with self.assertRaises(runtime.RuntimeManifestError):  # 다른 키
            runtime.parse_verified(data, sig, OTHER_PUBLIC)
        with self.assertRaises(runtime.RuntimeManifestError):  # 한 바이트 변조
            runtime.parse_verified(data[:-3] + b"X" + data[-2:], sig, PUBLIC)
        for bad_sig in ("", "not base64!!", "AAAA"):
            with self.subTest(sig=bad_sig), self.assertRaises(runtime.RuntimeManifestError):
                runtime.parse_verified(data, bad_sig, PUBLIC)

    def test_서명한_바이트가_표준_형식이_아니면_받지_않는다(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, FILES)
            m = runtime.build(tmp, "rt")
        loose = json.dumps(m, indent=1).encode("ascii")   # 공백이 있는 JSON 에 서명해도 거절한다(파서마다 읽는 결과가 다를 수 있다)
        sig = base64.b64encode(ed25519.sign(SECRET, loose)).decode()
        with self.assertRaises(runtime.RuntimeManifestError):
            runtime.parse_verified(loose, sig, PUBLIC)


class InstallCase(unittest.TestCase):
    """서명된 목록 하나와 그대로 풀어 놓은 설치 폴더를 준비한다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.install = os.path.join(self.tmp.name, "app")
        self.root = os.path.join(self.install, "runtime")
        write_tree(self.root, FILES)
        with open(os.path.join(self.root, ".runtime_id"), "w") as f:
            f.write("zipid")   # 창이 적는 표식: 검사에서 빠진다
        manifest = runtime.build(self.root, "rt-test")
        data, sig = runtime.sign(manifest, SECRET)
        self.mpath, self.spath = os.path.join(self.tmp.name, "m.json"), os.path.join(self.tmp.name, "m.sig")
        with open(self.mpath, "wb") as f:
            f.write(data)
        with open(self.spath, "w") as f:
            f.write(sig + "\n")
        self.files = (self.mpath, self.spath)
        self.manifest = manifest

    def check(self, **kw):
        return runtime.check_installed(self.install, PUBLIC, self.files, **kw)

    def path(self, rel):
        return os.path.join(self.root, *rel.split("/"))

    def rewrite(self, rel, data, keep_mtime=False):
        st = os.stat(self.path(rel))
        with open(self.path(rel), "wb") as f:
            f.write(data)
        if keep_mtime:
            os.utime(self.path(rel), ns=(st.st_atime_ns, st.st_mtime_ns))
        else:
            os.utime(self.path(rel), ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


class CheckInstalledTests(InstallCase):
    def test_그대로면_통과하고_처음에는_전부_해시한다(self):
        r = self.check()
        self.assertEqual((r["runtime_id"], r["files"], r["hashed"], r["removed"]), ("rt-test", len(FILES), len(FILES), []))
        self.assertTrue(os.path.isfile(os.path.join(self.install, runtime.CACHE_NAME)))

    def test_두_번째부터는_코드_파일만_해시한다(self):
        self.check()
        r = self.check()
        always = [p for p in FILES if runtime._always_hash(p)]
        self.assertEqual(r["hashed"], len(always))
        self.assertLess(r["hashed"], len(FILES))
        self.assertIn("python.exe", always)
        self.assertIn("Lib/site-packages/numpy/__init__.py", always)
        self.assertIn("python312.dll", always)
        self.assertNotIn("Lib/site-packages/PySide6/Qt6Core.dll", always)

    def test_대조할_것이_없으면_None(self):
        with tempfile.TemporaryDirectory() as empty, mock.patch.object(sys, "_MEIPASS", empty, create=True):   # 런처에 내장된 목록이 없는 환경(개발)
            self.assertIsNone(runtime.check_installed(self.install, PUBLIC))
        shutil.rmtree(self.root)
        self.assertIsNone(self.check())   # runtime 폴더가 없으면 목록이 있어도 대조할 것이 없다

    def test_빠진_파일은_실패(self):
        os.unlink(self.path("python312.dll"))
        with self.assertRaises(runtime.RuntimeIntegrityError) as cm:
            self.check()
        self.assertIn("python312.dll", str(cm.exception))
        self.assertIn("다시 풀어야", str(cm.exception))

    def test_크기가_다른_파일은_실패(self):
        self.rewrite("Lib/site-packages/PySide6/Qt6Core.dll", b"Q" * 6999)
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check()

    def test_같은_크기로_바뀐_파일을_처음에는_해시로_잡는다(self):
        self.rewrite("Lib/site-packages/PySide6/Qt6Core.dll", b"E" * 7000, keep_mtime=True)
        with self.assertRaises(runtime.RuntimeIntegrityError) as cm:
            self.check()
        self.assertIn("Qt6Core.dll", str(cm.exception))

    def test_빠른_확인은_수정_시각이_바뀌면_큰_dll_도_해시한다(self):
        self.check()
        self.rewrite("Lib/site-packages/PySide6/Qt6Core.dll", b"E" * 7000)   # 같은 크기, 새 수정 시각
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check()

    def test_코드_파일은_수정_시각을_맞춰도_매번_해시해서_잡는다(self):
        self.check()
        self.rewrite("Lib/site-packages/numpy/__init__.py", b"import Y\n", keep_mtime=True)
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check()
        self.rewrite("python.exe", b"MZ" + b"X" * 100, keep_mtime=True)
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check()

    def test_한계_같은_크기_같은_수정_시각의_큰_dll_은_빠른_확인이_못_잡고_전체_확인이_잡는다(self):
        self.check()
        self.rewrite("Lib/site-packages/PySide6/Qt6Core.dll", b"E" * 7000, keep_mtime=True)
        self.check()   # 문서에 적은 한계: 빠른 확인은 통과한다
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check(hash_all=True)

    def test_낯선_파일은_지우고_통과한다(self):
        for rel in ("Lib/site-packages/evil.py", "Lib/site-packages/PySide6/__pycache__/x.cpython-312.pyc", "sitecustomize.py", "extra/deep/er.pyd"):
            write_tree(self.root, {rel: b"x"})
        r = self.check()
        self.assertEqual(sorted(r["removed"]), ["Lib/site-packages/PySide6/__pycache__/x.cpython-312.pyc", "Lib/site-packages/evil.py", "extra/deep/er.pyd", "sitecustomize.py"])
        for rel in r["removed"]:
            self.assertFalse(os.path.exists(self.path(rel)), rel)
        self.assertTrue(os.path.exists(self.path("python.exe")))
        self.assertEqual(self.check()["removed"], [])

    def test_remove_extra_가_꺼져_있으면_낯선_파일이_있다고_실패한다(self):
        write_tree(self.root, {"evil.py": b"x"})
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check(remove_extra=False)
        self.assertTrue(os.path.exists(self.path("evil.py")))

    @unittest.skipUnless(hasattr(os, "symlink"), "심볼릭 링크가 필요하다")
    def test_링크는_낯선_것으로_세고_지운다_링크_대상은_건드리지_않는다(self):
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "keep.txt"), "w") as f:
            f.write("k")
        try:
            os.symlink(outside, self.path("linkdir"))
            os.symlink(os.path.join(outside, "keep.txt"), self.path("linkfile.py"))
        except OSError:
            self.skipTest("이 환경은 링크를 만들 수 없다")
        r = self.check()
        self.assertEqual(sorted(r["removed"]), ["linkdir", "linkfile.py"])
        self.assertTrue(os.path.isfile(os.path.join(outside, "keep.txt")))   # 링크만 지우고 가리키는 곳은 지우지 않는다

    @unittest.skipUnless(hasattr(os, "symlink"), "심볼릭 링크가 필요하다")
    def test_목록의_파일_자리에_링크가_있으면_실패한다(self):
        target = os.path.join(self.tmp.name, "same.dll")
        with open(target, "wb") as f:
            f.write(FILES["python312.dll"])   # 내용이 정상 파일과 똑같아도 링크는 믿지 않는다(가리키는 곳은 나중에 바뀔 수 있다)
        os.unlink(self.path("python312.dll"))
        try:
            os.symlink(target, self.path("python312.dll"))
        except OSError:
            self.skipTest("이 환경은 링크를 만들 수 없다")
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check()

    def test_verify_tree_는_hash_all_이면_캐시가_있어도_전부_해시한다(self):
        problems, stats = runtime.verify_tree(self.root, self.manifest)
        self.assertEqual((bool(problems), stats["hashed"]), (False, len(FILES)))
        self.rewrite("Lib/site-packages/PySide6/Qt6Core.dll", b"E" * 7000, keep_mtime=True)
        problems, _ = runtime.verify_tree(self.root, self.manifest, trusted=stats["seen"])
        self.assertFalse(problems)   # 빠른 확인의 한계
        problems, _ = runtime.verify_tree(self.root, self.manifest, trusted=stats["seen"], hash_all=True)
        self.assertEqual(problems.changed, ["Lib/site-packages/PySide6/Qt6Core.dll"])

    def test_다른_목록의_캐시는_통계가_맞아도_믿지_않는다(self):
        self.check()
        cache = os.path.join(self.install, runtime.CACHE_NAME)
        data = json.loads(read_text(cache))
        self.assertEqual(len(data["stats"]), len(FILES))
        data["manifest_sha256"] = "f" * 64
        with open(cache, "w") as f:
            json.dump(data, f)
        self.assertEqual(self.check()["hashed"], len(FILES))   # 믿었다면 코드 파일만 해시했을 것이다

    def test_파일_자리에_폴더가_있으면_빠진_것이다(self):
        os.unlink(self.path("python312._pth"))
        os.makedirs(self.path("python312._pth"))
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check()

    def test_표식_파일만_다르거나_없어도_상관없다(self):
        os.unlink(self.path(".runtime_id"))
        self.check()
        write_tree(self.root, {".runtime_id": b"other"})
        self.assertEqual(self.check()["removed"], [])   # 낯선 파일로 세지도 않는다

    def test_캐시가_이상하거나_다른_목록의_것이면_전부_해시한다(self):
        cache = os.path.join(self.install, runtime.CACHE_NAME)
        self.check()
        for content in ("not json", "[1]", json.dumps({"manifest_sha256": "0" * 64, "stats": {}}), json.dumps({"manifest_sha256": 1}), ""):
            with self.subTest(content=content[:20]):
                with open(cache, "w") as f:
                    f.write(content)
                self.assertEqual(self.check()["hashed"], len(FILES))
        with open(cache, "w") as f:   # 거대한 캐시는 읽지 않는다
            f.write(" " * (runtime.MAX_CACHE_BYTES + 1))
        self.assertEqual(self.check()["hashed"], len(FILES))

    def test_실패하면_캐시를_새로_쓰지_않는다(self):
        self.check()
        cache = os.path.join(self.install, runtime.CACHE_NAME)
        before = read_bytes(cache)
        os.unlink(self.path("python312.dll"))
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check()
        self.assertEqual(read_bytes(cache), before)

    def test_목록이나_서명이_틀리면_믿지_않는다(self):
        with self.assertRaises(runtime.RuntimeIntegrityError):
            runtime.check_installed(self.install, OTHER_PUBLIC, self.files)   # 다른 키
        with open(self.mpath, "ab") as f:
            f.write(b" ")
        with self.assertRaises(runtime.RuntimeIntegrityError):
            self.check()
        with self.assertRaises(runtime.RuntimeIntegrityError):
            runtime.check_installed(self.install, PUBLIC, (os.path.join(self.tmp.name, "none.json"), self.spath))   # 목록 파일이 없다

    def test_윈도우처럼_대소문자를_구분하지_않으면_이름의_대소문자_차이를_낯선_파일로_보지_않는다(self):
        os.rename(self.path("python.exe"), self.path("Python.EXE"))   # 리눅스에서는 다른 파일이 된다
        with mock.patch.object(runtime, "_fold", str.lower):
            r = self.check()
        self.assertEqual(r["removed"], [])
        self.assertTrue(os.path.exists(self.path("Python.EXE")))      # 진짜 파일을 지우지 않았다

    def test_캐시를_쓸_수_없어도_통과한다(self):
        os.makedirs(os.path.join(self.install, runtime.CACHE_NAME + ".tmp"))   # 임시 파일 자리에 폴더가 있다: 쓰기가 실패한다
        self.check()


class EmbeddedTests(unittest.TestCase):
    def test_내장된_목록이_없으면_None(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, "_MEIPASS", tmp, create=True):
            self.assertIsNone(runtime.embedded_files())

    def test_목록은_있는데_서명이_없으면_믿지_않는다(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, "_MEIPASS", tmp, create=True):
            with open(os.path.join(tmp, runtime.MANIFEST_NAME), "w") as f:
                f.write("{}")
            with self.assertRaises(runtime.RuntimeIntegrityError):
                runtime.embedded_files()

    def test_둘_다_있으면_경로를_돌려준다(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, "_MEIPASS", tmp, create=True):
            for name in (runtime.MANIFEST_NAME, runtime.SIG_NAME):
                open(os.path.join(tmp, name), "w").close()
            self.assertEqual(runtime.embedded_files(), (os.path.join(tmp, runtime.MANIFEST_NAME), os.path.join(tmp, runtime.SIG_NAME)))


class CommittedManifestTests(unittest.TestCase):
    """저장소에 커밋된 서명된 runtime 목록(launcher/runtime_manifest.*)이 올바른지: 목록이나 서명을 따로 고치는 실수를 막는다."""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    PACKAGE = os.path.join(ROOT, "launcher")

    def files(self):
        pair = os.path.join(self.PACKAGE, runtime.MANIFEST_NAME), os.path.join(self.PACKAGE, runtime.SIG_NAME)
        if not os.path.isfile(pair[0]) and not os.path.isfile(pair[1]):
            self.skipTest("서명된 runtime 목록이 아직 없다")
        return pair

    def test_둘_다_있고_내장된_공개키로_서명이_맞다(self):
        manifest_path, sig_path = self.files()
        self.assertTrue(os.path.isfile(manifest_path) and os.path.isfile(sig_path), "목록과 서명 중 하나만 커밋됐다")
        with open(manifest_path, "rb") as f:
            data = f.read()
        with open(sig_path, "r", encoding="ascii") as f:
            signature = f.read().strip()
        with open(os.path.join(self.PACKAGE, "update_public_key.txt"), "r", encoding="ascii") as f:
            public = bytes.fromhex(f.read().strip())
        manifest = runtime.parse_verified(data, signature, public)
        self.assertGreater(len(manifest["files"]), 0)

    def test_클라이언트가_만든_서명_전_목록과_같은_바이트다(self):
        manifest_path, _ = self.files()
        unsigned = os.path.join(self.ROOT, "tools", "runtime", "runtime_list.json")
        if not os.path.isfile(unsigned):
            self.skipTest("서명 전 목록이 저장소에 없다")
        with open(manifest_path, "rb") as a, open(unsigned, "rb") as b:
            self.assertEqual(a.read(), b.read(), "tools/runtime/runtime_list.json 이 바뀌었는데 다시 서명하지 않았다(또는 그 반대)")


class MakeRuntimeToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        self.root, self.zip = os.path.join(t, "runtime"), os.path.join(t, "runtime.zip")
        write_tree(self.root, FILES)
        with open(self.zip, "wb") as f:
            f.write(zip_bytes(FILES))
        self.key = os.path.join(t, "k.key")
        self.public = make_update.genkey(self.key)
        self.pubfile = os.path.join(t, "pub.txt")
        with open(self.pubfile, "w") as f:
            f.write(self.public)
        self.list, self.out = os.path.join(t, "list.json"), os.path.join(t, "out")

    def run_tool(self, *argv):
        with mock.patch("sys.stdout", io.StringIO()) as out, mock.patch("sys.stderr", io.StringIO()) as err:
            rc = make_runtime.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_목록_서명_대조의_전체_흐름(self):
        rc, out, _ = self.run_tool("list", self.zip, "--id", "py312-x", "--out", self.list)
        self.assertEqual(rc, 0)
        self.assertIn("py312-x", out)
        self.assertIn(f"{len(FILES)}개 파일", out)
        rc, out, _ = self.run_tool("sign", self.list, "--key", self.key, "--out-dir", self.out)
        self.assertEqual(rc, 0)
        mjson, msig = os.path.join(self.out, runtime.MANIFEST_NAME), os.path.join(self.out, runtime.SIG_NAME)
        self.assertEqual(read_bytes(mjson), read_bytes(self.list))   # 서명한 바이트가 목록 파일 그대로다
        runtime.parse_verified(read_bytes(mjson), read_text(msig).strip(), bytes.fromhex(self.public))
        rc, out, _ = self.run_tool("verify", self.root, "--manifest", mjson, "--public-key-file", self.pubfile)
        self.assertEqual((rc, "같습니다" in out), (0, True))
        os.unlink(os.path.join(self.root, "python.exe"))
        write_tree(self.root, {"evil.py": b"x"})
        with open(os.path.join(self.root, "python312.dll"), "ab") as f:
            f.write(b"!")
        rc, out, _ = self.run_tool("verify", self.root, "--manifest", mjson, "--public-key-file", self.pubfile)
        self.assertEqual(rc, 1)
        self.assertIn("빠진: python.exe", out)
        self.assertIn("바뀐: python312.dll", out)
        self.assertIn("낯선: evil.py", out)

    def test_폴더로_만든_목록도_같은_결과(self):
        self.run_tool("list", self.zip, "--id", "a", "--out", self.list)
        other = os.path.join(self.tmp.name, "list2.json")
        self.run_tool("list", self.root, "--id", "a", "--out", other)
        self.assertEqual(read_bytes(self.list), read_bytes(other))

    def test_규칙에_어긋나면_실패와_이유(self):
        bad = os.path.join(self.tmp.name, "bad.zip")
        with open(bad, "wb") as f:
            f.write(zip_bytes({"python.exe": b"MZ", "Lib/한글.py": b"x"}))
        rc, _, err = self.run_tool("list", bad, "--id", "a", "--out", self.list)
        self.assertEqual(rc, 1)
        self.assertIn("한글", err)
        self.assertFalse(os.path.exists(self.list))

    def test_서명은_표준_형식의_목록만(self):
        self.run_tool("list", self.zip, "--id", "a", "--out", self.list)
        pretty = json.dumps(json.loads(read_text(self.list)), indent=2)
        with open(self.list, "w") as f:
            f.write(pretty)
        with self.assertRaises(SystemExit) as cm:
            self.run_tool("sign", self.list, "--key", self.key, "--out-dir", self.out)
        self.assertIn("표준 형식", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.out, runtime.MANIFEST_NAME)))
        with open(self.list, "w") as f:
            f.write("not json")
        with self.assertRaises(SystemExit):
            self.run_tool("sign", self.list, "--key", self.key, "--out-dir", self.out)

    def test_서명_키가_아니면_거절(self):
        self.run_tool("list", self.zip, "--id", "a", "--out", self.list)
        with self.assertRaises(SystemExit):
            self.run_tool("sign", self.list, "--key", self.list, "--out-dir", self.out)

    def test_root_로_돌리면_결과_파일을_폴더_주인의_것으로_둔다(self):
        self.run_tool("list", self.zip, "--id", "a", "--out", self.list)
        with mock.patch.object(os, "geteuid", return_value=0, create=True), mock.patch.object(os, "chown", create=True) as chown:
            self.run_tool("sign", self.list, "--key", self.key, "--out-dir", self.out)
        st = os.stat(self.out)
        self.assertEqual(sorted(c.args[0] for c in chown.call_args_list), sorted(os.path.join(self.out, n) for n in (runtime.MANIFEST_NAME, runtime.SIG_NAME)))
        self.assertTrue(all(c.args[1:] == (st.st_uid, st.st_gid) for c in chown.call_args_list))

    def test_root_가_아니면_소유자를_바꾸지_않는다(self):
        self.run_tool("list", self.zip, "--id", "a", "--out", self.list)
        with mock.patch.object(os, "geteuid", return_value=1000, create=True), mock.patch.object(os, "chown", create=True) as chown:
            self.run_tool("sign", self.list, "--key", self.key, "--out-dir", self.out)
        chown.assert_not_called()


if __name__ == "__main__":
    unittest.main()
