"""실행 환경(runtime) 검증이 클라이언트 창이 runtime 을 푸는 방식(tools/launcher_gui/core.py)과 맞물리는지 본다:
exe 에 넣을 zip 으로 만든 서명된 목록 -> 창이 zip 을 풀어 `.runtime_id` 표식을 쓴다 -> 런처가 목록과 대조한다 -> 망가지면 다시 풀어서 고친다.
실행: python3 -m unittest discover -s tests -p "test_launcher_runtime.py" """
import io
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

import support  # noqa: F401  (저장소 루트를 import 경로에 넣는다)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "tools"))

from launcher import ed25519, make_runtime, runtime  # noqa: E402
from launcher_gui import core  # noqa: E402

SECRET = bytes(range(32))
PUBLIC = ed25519.public_key(SECRET)
FILES = {
    "python.exe": b"MZ" + b"p" * 200, "python312.dll": b"d" * 900, "python312._pth": b"python312.zip\n.\n..\nLib\\site-packages\n",
    "Lib/site-packages/numpy/__init__.py": b"x = 1\n", "Lib/site-packages/numpy/_core/_multiarray_umath.pyd": b"N" * 20000,
    "Lib/site-packages/PySide6/Qt6Core.dll": b"Q" * 30000, "Lib/site-packages/PySide6/__pycache__/__init__.cpython-312.pyc": b"c" * 70,
}


class RuntimeInstallCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        self.zip = os.path.join(t, "runtime.zip")
        with zipfile.ZipFile(self.zip, "w", zipfile.ZIP_DEFLATED) as z:
            for rel, data in FILES.items():
                z.writestr(rel, data)
        self.key = os.path.join(t, "k.key")
        with open(self.key, "w") as f:   # 공개키(PUBLIC)를 알고 있는 시험용 서명 키
            f.write(SECRET.hex() + "\n")
        self.list, self.out = os.path.join(t, "list.json"), os.path.join(t, "out")
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(make_runtime.main(["list", self.zip, "--id", "rt-int", "--out", self.list]), 0)
            self.assertEqual(make_runtime.main(["sign", self.list, "--key", self.key, "--out-dir", self.out]), 0)
        self.files = (os.path.join(self.out, runtime.MANIFEST_NAME), os.path.join(self.out, runtime.SIG_NAME))
        self.install = os.path.join(t, "app")
        self.zip_id = core.file_id(self.zip)

    def test_창이_zip_을_푼_runtime_은_표식_파일이_있어도_목록과_같다(self):
        core.install_runtime(self.zip, self.install, self.zip_id)
        self.assertTrue(os.path.isfile(os.path.join(self.install, "runtime", core.MARK)))   # 표식은 목록에 없다
        r = runtime.check_installed(self.install, PUBLIC, self.files)
        self.assertEqual((r["runtime_id"], r["files"], r["hashed"], r["removed"]), ("rt-int", len(FILES), len(FILES), []))
        self.assertEqual(runtime.check_installed(self.install, PUBLIC, self.files)["removed"], [])   # 두 번째(빠른 확인)도 표식을 낯선 파일로 세지 않는다

    def test_망가진_runtime_은_zip_을_다시_풀면_고쳐진다(self):
        core.install_runtime(self.zip, self.install, self.zip_id)
        rt = os.path.join(self.install, "runtime")
        os.unlink(os.path.join(rt, "python312.dll"))
        with open(os.path.join(rt, "Lib", "site-packages", "numpy", "__init__.py"), "w") as f:
            f.write("import evil\n")
        with self.assertRaises(runtime.RuntimeIntegrityError) as cm:
            runtime.check_installed(self.install, PUBLIC, self.files)
        self.assertIn("다시 풀어야", str(cm.exception))
        core.install_runtime(self.zip, self.install, self.zip_id)   # 창이 종료 코드 6 을 받으면 하는 일
        self.assertEqual(runtime.check_installed(self.install, PUBLIC, self.files)["runtime_id"], "rt-int")

    def test_다른_zip_의_runtime_은_목록과_맞지_않는다(self):
        other = os.path.join(self.tmp.name, "other.zip")
        with zipfile.ZipFile(other, "w") as z:
            for rel, data in dict(FILES, **{"python312.dll": b"D" * 900}).items():   # 한 파일만 다르다
                z.writestr(rel, data)
        core.install_runtime(other, self.install, core.file_id(other))
        with self.assertRaises(runtime.RuntimeIntegrityError) as cm:
            runtime.check_installed(self.install, PUBLIC, self.files)
        self.assertIn("python312.dll", str(cm.exception))

    def test_빠른_확인은_전체_확인보다_훨씬_적게_해시한다(self):
        core.install_runtime(self.zip, self.install, self.zip_id)
        first = runtime.check_installed(self.install, PUBLIC, self.files)
        second = runtime.check_installed(self.install, PUBLIC, self.files)
        self.assertEqual(first["hashed"], len(FILES))
        self.assertLess(second["hashed"], first["hashed"])
        self.assertGreaterEqual(second["hashed"], 4)   # python.exe, python312.dll, ._pth, .py, .pyc 같은 코드 파일은 매번 본다


if __name__ == "__main__":
    unittest.main()
