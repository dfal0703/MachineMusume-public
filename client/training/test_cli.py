"""client/training/cli.py 단위 테스트. 실행: python -m unittest discover -s client/training -t .
numpy, wasmtime, mujoco 가 없으면 건너뛴다."""
import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = all(importlib.util.find_spec(m) is not None for m in ("numpy", "wasmtime", "mujoco"))

if HAVE:
    from client.training import cli, ModelStore
    from client.training.test_store import mlp, mlp2


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "models")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["--root", self.root, *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def write(self, name, blob):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as f:
            f.write(blob)
        return path

    def test_빈_저장소의_목록(self):
        code, out, _ = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertIn("모델이 없습니다", out)

    def test_가져오고_목록에_보인다(self):
        code, out, err = self.run_cli("import", self.write("a.mmb", mlp(1, generation=3)), "--name", "첫 모델")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("m1", out)
        self.assertIn("세대 3", out)
        code, out, _ = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertIn("첫 모델", out)
        self.assertIn("m1", out)

    def test_번들이_아닌_파일과_없는_파일(self):
        code, _, err = self.run_cli("import", self.write("x.mmb", b"nope"))
        self.assertEqual(code, 1)
        self.assertIn("오류", err)
        code, _, err = self.run_cli("import", os.path.join(self.tmp.name, "missing.mmb"))
        self.assertEqual(code, 1)
        self.assertIn("읽을 수 없다", err)

    def test_칸에_두고_비운다(self):
        self.run_cli("import", self.write("a.mmb", mlp(1)))
        code, out, _ = self.run_cli("slot", "2", "m1")
        self.assertEqual(code, 0)
        self.assertIn("2번 칸", out)
        self.assertIn("2번", self.run_cli("list")[1])
        self.assertEqual(self.run_cli("slot", "2", "--clear")[0], 0)
        self.assertNotIn("2번", self.run_cli("list")[1])

    def test_칸_오류(self):
        self.run_cli("import", self.write("a.mmb", mlp(1)))
        code, _, err = self.run_cli("slot", "4", "m1")
        self.assertEqual(code, 1)
        self.assertIn("1~3", err)
        self.assertEqual(self.run_cli("slot", "1", "m9")[0], 1)
        self.assertEqual(self.run_cli("slot", "1")[0], 1)                       # 모델도 --clear 도 없다

    def test_업로드_검사(self):
        self.run_cli("import", self.write("a.mmb", mlp2(1, 64)), "--name", "작은 것")
        self.run_cli("import", self.write("b.mmb", mlp2(2, 300)), "--name", "큰 것")
        self.run_cli("slot", "1", "m1")
        code, out, _ = self.run_cli("upload-check")
        self.assertEqual(code, 0)
        self.assertIn("1번 칸", out)
        self.assertIn("통과", out)
        self.assertIn("비어 있는 칸: 2번, 3번", out)
        self.assertIn("서버로 보내지는 않았습니다", out)
        self.run_cli("slot", "2", "m2")
        code, out, _ = self.run_cli("upload-check")
        self.assertEqual(code, 1)
        self.assertIn("too_heavy", out)
        self.assertIn("2번 칸", out)

    def test_칸이_모두_비어_있다(self):
        code, out, _ = self.run_cli("upload-check")
        self.assertEqual(code, 0)
        self.assertIn("모두 비어", out)

    def test_한_판_달리고_세대가_오른다(self):
        self.run_cli("import", self.write("a.mmb", mlp(1)))
        code, out, err = self.run_cli("play", "m1", "--bots", "stander,lurcher", "--seed", "3", "--duration", "2")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("세대 1", out)
        self.assertIn("stander", out)
        self.assertEqual(ModelStore(self.root).get("m1").generation, 1)
        self.assertIn("1", self.run_cli("episodes", "m1")[1])
        self.run_cli("play", "m1", "--seed", "3", "--duration", "2")
        code, out, _ = self.run_cli("episodes", "m1")
        self.assertIn("합계 2판", out)

    def test_번들이_없는_모델은_달릴_수_없다(self):
        ModelStore(self.root).create("학습 중")
        code, _, err = self.run_cli("play", "m1", "--duration", "1")
        self.assertEqual(code, 1)
        self.assertIn("번들이 없다", err)

    def test_규칙을_어기면_이유를_알려_준다(self):
        self.run_cli("import", self.write("a.mmb", mlp(1)))
        code, _, err = self.run_cli("play", "m1", "m1", "--duration", "1")
        self.assertEqual(code, 1)
        self.assertIn("두 번", err)
        code, _, err = self.run_cli("play", "m1", "--bots", "nope", "--duration", "1")
        self.assertEqual(code, 1)
        self.assertIn("nope", err)

    def test_지우려면_확인이_필요하다(self):
        self.run_cli("import", self.write("a.mmb", mlp(1)))
        code, _, err = self.run_cli("rm", "m1")
        self.assertEqual(code, 1)
        self.assertIn("--yes", err)
        self.assertEqual(len(ModelStore(self.root).models()), 1, "확인 없이는 지우지 않는다")
        self.assertEqual(self.run_cli("rm", "m1", "--yes")[0], 0)
        self.assertEqual(ModelStore(self.root).models(), [])

    def test_한글_이름도_표가_맞는다(self):
        self.run_cli("import", self.write("a.mmb", mlp(1)), "--name", "가나다")
        self.run_cli("import", self.write("b.mmb", mlp(2)), "--name", "abc")
        _, out, _ = self.run_cli("list")
        lines = out.splitlines()
        self.assertEqual(len(lines), 3)
        # 세대 칸("0")이 두 줄에서 같은 표시 폭 위치에서 시작한다 (한글은 두 칸 차지한다)
        self.assertEqual(cli._width(lines[1][:lines[1].index("0")]), cli._width(lines[2][:lines[2].index("0")]))

    def test_사용법_오류는_종료한다(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["--root", self.root])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["--root", self.root, "play", "m1", "--weather", "snow"])


if __name__ == "__main__":
    unittest.main()
