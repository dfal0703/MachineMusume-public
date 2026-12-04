"""common/sniname.py 시험. 실행: python -m unittest common.test_sniname  (저장소 루트에서)"""
import os
import re
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from common import sniname  # noqa: E402

FP = "ab" * 32                  # 시험용 가짜 지문 (실제 서버의 지문을 시험 파일에 더 적지 않는다)
OTHER = "f" * 63 + "e"
HOSTNAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


class SniNameTests(unittest.TestCase):
    def test_모양(self):
        name = sniname.sni_for(FP)
        self.assertRegex(name, r"^mm-[0-9a-f]{32}\.invalid$")
        self.assertRegex(name, HOSTNAME, "TLS 접속 이름으로 쓸 수 있는 모양이다")
        self.assertLessEqual(len(name), 253)

    def test_같은_지문은_늘_같은_이름(self):
        self.assertEqual(sniname.sni_for(FP), sniname.sni_for(FP))

    def test_지문이_다르면_이름도_다르다(self):
        self.assertNotEqual(sniname.sni_for(FP), sniname.sni_for(OTHER))

    def test_이름에서_지문이_드러나지_않는다(self):
        name = sniname.sni_for(FP)
        self.assertNotIn(FP[:12], name)
        self.assertNotIn(FP[-12:], name)

    def test_대소문자와_앞뒤_공백은_가리지_않는다(self):
        self.assertEqual(sniname.sni_for(FP.upper()), sniname.sni_for(FP))
        self.assertEqual(sniname.sni_for("  " + FP + "\n"), sniname.sni_for(FP))

    def test_고정된_값(self):
        """이 값이 바뀌면 이미 나간 클라이언트와 런처의 이름이 서버와 어긋난다. 의도한 변경이 아니면 알고리즘을 건드린 것이다."""
        self.assertEqual(sniname.sni_for(FP), "mm-2a641475d83e855a67f50bc6cbee2525.invalid")
        self.assertEqual(sniname.sni_for("0" * 64), "mm-da126a445f93059d474620e779f89abe.invalid")

    def test_올바르지_않은_지문은_ValueError(self):
        for bad in ("", "abc", FP[:-1], FP + "0", "g" * 64, FP[:10] + ":" + FP[11:], None, 5, b"x" * 64):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    sniname.sni_for(bad)


class LauncherCopyTests(unittest.TestCase):
    """런처 쪽 복사본(`launcher/sniname.py`, 서버 PC 담당)이 있으면 같은 이름을 만들어야 한다. 아직 없으면 건너뛴다."""

    def test_복사본이_있으면_같은_결과(self):
        path = os.path.join(_ROOT, "launcher", "sniname.py")
        if not os.path.isfile(path):
            self.skipTest("launcher/sniname.py 가 아직 없다 (서버 PC 몫, docs/collab/client-to-server.md C-36)")
        with open(path, "rb") as a, open(os.path.join(_ROOT, "common", "sniname.py"), "rb") as b:
            self.assertEqual(a.read().replace(b"\r\n", b"\n"), b.read().replace(b"\r\n", b"\n"), "두 파일은 같은 내용이어야 한다")


if __name__ == "__main__":
    unittest.main()
