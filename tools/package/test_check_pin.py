"""tools/package/check_pin.py 시험. 임시 폴더만 쓴다(인증서를 만들려면 openssl 이 필요하다). 실행: python -m unittest discover -s tools/package"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "server"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import check_pin  # noqa: E402
import tlsutil  # noqa: E402

HAVE_OPENSSL = bool(tlsutil._find_openssl())
OTHER = "ab" * 32
OTHER2 = "cd" * 32


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = check_pin.main(["check_pin.py", *argv])
    return code, out.getvalue(), err.getvalue()


@unittest.skipUnless(HAVE_OPENSSL, "인증서를 만들려면 openssl 이 필요함")
class CheckPinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="checkpin_")
        cls.cert = os.path.join(cls.tmp, "server.crt")
        tlsutil.generate_cert(cls.cert, os.path.join(cls.tmp, "server.key"))
        cls.fp = tlsutil.fingerprint_of_pem_file(cls.cert)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_예비_자리에_있으면_통과(self):
        for pins in (f"{OTHER},{self.fp}", f"{OTHER},{OTHER2},{self.fp.upper()}"):
            with self.subTest(pins=pins):
                code, out, _ = run(self.cert, pins)
                self.assertEqual(code, 0)
                self.assertIn("OK", out)

    def test_주_지문_자리에_있으면_거절(self):
        code, out, _ = run(self.cert, f"{self.fp},{OTHER}")
        self.assertEqual(code, 1)
        self.assertIn("주 지문", out)

    def test_목록에_없으면_거절하고_지문을_찍지_않는다(self):
        code, out, err = run(self.cert, f"{OTHER},{OTHER2}")
        self.assertEqual(code, 1)
        self.assertNotIn(self.fp, out + err)
        self.assertNotIn(OTHER, out + err)

    def test_잘못된_입력(self):
        self.assertEqual(run(self.cert, "zz")[0], 2)
        self.assertEqual(run(os.path.join(self.tmp, "none.crt"), f"{OTHER},{self.fp}")[0], 2)
        self.assertEqual(run(self.cert)[0], 2)


if __name__ == "__main__":
    unittest.main()
