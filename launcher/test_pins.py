"""pins.py 시험(서버 인증서 지문 목록). 규칙이 클라이언트(client/net/settings.py 의 parse_pins)와 같은지도 본다. 실행: python3 -m unittest discover -s launcher"""
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import pins  # noqa: E402
from launcher.connection import UpdateConnection  # noqa: E402

A, B, C, D, E = ("a" * 64, "b" * 64, "c" * 64, "d" * 64, "e" * 64)


class ParsePinsTests(unittest.TestCase):
    def test_하나면_지금과_같다(self):
        self.assertEqual(pins.parse_pins(A), (A,))
        self.assertEqual(pins.normalize_pins(A), A)

    def test_목록은_순서를_지키고_중복은_합친다(self):
        self.assertEqual(pins.parse_pins(f"{A},{B},{A}"), (A, B))
        self.assertEqual(pins.normalize_pins(f" {B} , {A} ,, "), f"{B},{A}")

    def test_대문자_콜론_공백을_받아_준다(self):
        spaced = ":".join(A[i:i + 2] for i in range(0, 64, 2)).upper()
        self.assertEqual(pins.parse_pins(spaced), (A,))
        self.assertEqual(pins.parse_pins(f" {A.upper()}  ,\t{B}"), (A, B))

    def test_최대_4개(self):
        self.assertEqual(len(pins.parse_pins(",".join([A, B, C, D]))), 4)
        with self.assertRaises(ValueError):
            pins.parse_pins(",".join([A, B, C, D, E]))
        self.assertEqual(len(pins.parse_pins(",".join([A, B, C, D, D, A]))), 4)      # 중복은 개수에 넣지 않는다

    def test_틀리면_ValueError(self):
        for bad in ("", ",", " , ", "zz", "a" * 63, "a" * 65, "g" * 64, f"{A},zz", f"{A};{B}", None, 5, b"aa"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pins.parse_pins(bad)

    def test_클라이언트의_parse_pins_와_같은_결과(self):
        try:
            from client.net import settings
        except Exception as e:        # 클라이언트 코드를 불러올 수 없는 환경(드문 경우)
            self.skipTest(f"client.net.settings 를 불러올 수 없다: {e}")
        samples = [A, f"{A},{B}", f"{A},{B},{A}", f" {B.upper()} , {A}", ",".join([A, B, C, D]), ",".join([A, B, C, D, E]), "", ",", "zz", "a" * 63, f"{A},zz",
                   ":".join(A[i:i + 2] for i in range(0, 64, 2))]
        for text in samples:
            with self.subTest(text=text[:30]):
                try:
                    want = settings.parse_pins(text)
                except ValueError:                      # SettingsError 는 ValueError 의 하위
                    with self.assertRaises(ValueError):
                        pins.parse_pins(text)
                else:
                    self.assertEqual(pins.parse_pins(text), want)


class ConnectionPinsTests(unittest.TestCase):
    def test_연결은_지문_목록을_읽는다(self):
        self.assertEqual(UpdateConnection("h", 1, f"{A},{B}").pins, (A, B))
        self.assertEqual(UpdateConnection("h", 1, A.upper()).pins, (A,))
        self.assertEqual(UpdateConnection("h", 1, A).fingerprint, A)                    # 옛 속성은 그대로

    def test_올바르지_않거나_없는_지문은_어떤_인증서도_맞지_않는다(self):
        for bad in (None, "", "zz", f"{A},zz", ",".join([A, B, C, D, E])):
            self.assertEqual(UpdateConnection("h", 1, bad).pins, (), bad)


if __name__ == "__main__":
    unittest.main()
