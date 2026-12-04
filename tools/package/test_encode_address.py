"""tools/package/encode_address.py 시험. 실행: python -m unittest discover -s tools/package"""
import contextlib
import io
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import encode_address  # noqa: E402
from common import addrcode  # noqa: E402

FP = "ab" * 32
FP2 = "cd" * 32


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = encode_address.main(["encode_address.py", *argv])
    return code, out.getvalue().strip(), err.getvalue()


class FingerprintTests(unittest.TestCase):
    def test_지문_하나(self):
        code, token, _ = run("--fingerprint", FP.upper())
        self.assertEqual(code, 0)
        self.assertEqual(addrcode.decode(token), FP)

    def test_예비_지문을_쉼표로_이으면_순서를_지켜_하나의_토큰으로_가린다(self):
        code, token, _ = run("--fingerprint", f"{FP.upper()},{FP2}")
        self.assertEqual(code, 0)
        self.assertEqual(addrcode.decode(token), f"{FP},{FP2}")
        self.assertNotIn(FP, token)
        self.assertNotIn(FP2, token)

    def test_중복은_합친다(self):
        code, token, _ = run("--fingerprint", f"{FP},{FP2},{FP}")
        self.assertEqual((code, addrcode.decode(token)), (0, f"{FP},{FP2}"))

    def test_틀리면_거절하고_값을_다시_찍지_않는다(self):
        five = ",".join(c * 64 for c in "abcde")                       # 서로 다른 지문 5개: 최대 4개를 넘는다
        for bad in ("", "abc", f"{FP},zz", five):
            with self.subTest(bad=bad):
                code, out, err = run("--fingerprint", bad)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("16진수 64자", err)
                if bad:
                    self.assertNotIn(bad, err)

    def test_주소는_그대로다(self):
        code, token, _ = run("example.com:1234")
        self.assertEqual((code, addrcode.decode(token)), (0, "example.com:1234"))
        self.assertEqual(run("not a host")[0], 2)


if __name__ == "__main__":
    unittest.main()
