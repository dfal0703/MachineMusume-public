"""tools/package/check_exposure.py 시험. 임시 폴더만 쓴다. 실행: python -m unittest discover -s tools/package"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
import zlib

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import check_exposure as ce  # noqa: E402
from common import addrcode  # noqa: E402

HOST = "203.0.113.5:7979"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def put(self, name, data):
        path = os.path.join(self.root, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def run_check(self, server=HOST, paths=None):
        lines = []
        hits = ce.check(server, paths or [self.root], out=lines.append)
        return hits, lines


class FindTests(Base):
    def test_평문을_찾는다(self):
        self.put("launcher.json", '{"server": "203.0.113.5:7979"}')
        hits, lines = self.run_check()
        self.assertEqual([(os.path.basename(p), k) for p, k in hits], [("launcher.json", ["평문 UTF-8"])])
        self.assertTrue(any("평문 주소가 1곳" in l for l in lines))

    def test_포트_없는_표기도_찾는다(self):
        self.put("a.log", "서버 203.0.113.5 에 접속")
        self.assertEqual(len(self.run_check()[0]), 1)

    def test_UTF16_도_찾는다(self):
        self.put("w.dat", "x".encode("utf-16-le") + HOST.encode("utf-16-le"))
        hits, _ = self.run_check()
        self.assertEqual(hits[0][1], ["평문 UTF-16"])

    def test_가린_토큰은_나오지_않는다(self):
        self.put("client.json", '{"server": {"host_enc": "%s"}}' % addrcode.encode(HOST))
        self.put("server.mm", addrcode.encode_local(HOST))
        self.put("defaults.json", '{"server_enc": "%s"}' % addrcode.encode(HOST))
        hits, lines = self.run_check()
        self.assertEqual(hits, [])
        self.assertIn("평문 주소는 나오지 않았습니다", lines[-1])

    def test_다른_주소는_나오지_않는다(self):
        self.put("a.txt", "서버 198.51.100.7:7979")
        self.assertEqual(self.run_check()[0], [])

    def test_압축_안의_주소는_exe_에서만_찾는다(self):
        blob = b"\x00" * 100 + zlib.compress(b"padding " * 50 + HOST.encode() + b" more") + b"\x01" * 100
        self.put("MachineMusume.exe", blob)
        self.put("notes.txt", blob)
        hits, _ = self.run_check()
        self.assertEqual([(os.path.basename(p), k) for p, k in hits], [("MachineMusume.exe", ["압축 안"])])

    def test_압축_안에도_없으면_나오지_않는다(self):
        self.put("MachineMusume.exe", b"MZ" + zlib.compress("그냥 데이터 ".encode("utf-8") * 200) + os.urandom(2000))
        self.assertEqual(self.run_check()[0], [])

    def test_깨진_압축_머리는_무시한다(self):
        self.put("a.exe", b"\x78\x9c" + b"\xff" * 50 + b"\x78\xda" + b"\x00" * 20)
        self.assertEqual(self.run_check()[0], [])


class WalkTests(Base):
    def test_runtime_과_pycache_는_건너뛴다(self):
        self.put("app/runtime/Lib/x.py", HOST)
        self.put("app/client/__pycache__/x.pyc", HOST)
        self.put("app/client/real.py", "no address")
        self.assertEqual(self.run_check()[0], [])

    def test_하위_폴더와_파일_경로를_모두_본다(self):
        self.put("a/b/c/log.txt", HOST)
        single = self.put("single.json", HOST)
        hits, _ = self.run_check(paths=[os.path.join(self.root, "a"), single])
        self.assertEqual(sorted(os.path.basename(p) for p, _ in hits), ["log.txt", "single.json"])

    def test_링크는_따라가지_않는다(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        with open(os.path.join(outside, "x.txt"), "w") as f:
            f.write(HOST)
        try:
            os.symlink(outside, os.path.join(self.root, "link"), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("이 환경에서는 심볼릭 링크를 만들 수 없다")
        self.assertEqual(self.run_check()[0], [])

    def test_없는_경로는_조용히_건너뛴다(self):
        hits, lines = self.run_check(paths=[os.path.join(self.root, "none")])
        self.assertEqual(hits, [])
        self.assertIn("검사한 파일 0개", lines[-1])


class OutputTests(Base):
    def test_출력에_주소가_나오지_않는다(self):
        self.put("launcher.json", '{"server": "203.0.113.5:7979"}')
        self.put("big.exe", zlib.compress(HOST.encode() * 3))
        _, lines = self.run_check()
        text = "\n".join(lines)
        self.assertNotIn("203.0.113.5", text)
        self.assertNotIn("7979", text)

    def test_main_종료_코드와_출력(self):
        self.put("a.txt", HOST)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(ce.main([HOST, self.root]), 1)
            self.assertEqual(ce.main([HOST, os.path.join(self.root, "none")]), 0)
        self.assertNotIn("203.0.113.5", buf.getvalue())

    def test_인자가_없거나_주소가_짧으면_2(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ce.main([]), 2)
            self.assertEqual(ce.main(["ab", self.root]), 2)

    def test_기본_경로는_환경변수에서_온다(self):
        env = {"LOCALAPPDATA": r"C:\x\Local", "APPDATA": r"C:\x\Roaming"}
        old = {k: os.environ.get(k) for k in (*env, "MACHINEMUSUME_CONFIG_DIR")}
        try:
            os.environ.update(env)
            os.environ.pop("MACHINEMUSUME_CONFIG_DIR", None)
            self.assertEqual(ce.default_paths(), [os.path.join(r"C:\x\Local", "MM"), os.path.join(r"C:\x\Roaming", "MachineMusume")])
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
