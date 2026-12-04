"""common/wire.py 단위 테스트: 프레이밍과 JSON 규칙. 실행: python3 -m unittest discover -s common"""
import json
import os
import struct
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from common import wire  # noqa: E402


def frame(body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + body


class HeaderTests(unittest.TestCase):
    def test_정상_길이(self):
        self.assertEqual(wire.parse_header(struct.pack(">I", 1)), 1)
        self.assertEqual(wire.parse_header(struct.pack(">I", wire.MAX_FRAME)), wire.MAX_FRAME)

    def test_길이_0은_거부(self):
        with self.assertRaises(wire.FrameError) as cm:
            wire.parse_header(struct.pack(">I", 0))
        self.assertEqual(cm.exception.code, "bad_frame")

    def test_최대_크기_초과는_본문을_읽기_전에_거부(self):
        for n in (wire.MAX_FRAME + 1, 2 ** 31, 2 ** 32 - 1):
            with self.assertRaises(wire.FrameError) as cm:
                wire.parse_header(struct.pack(">I", n))
            self.assertEqual(cm.exception.code, "bad_frame")

    def test_헤더가_4바이트가_아니면_거부(self):
        for h in (b"", b"\x00\x00\x00", b"\x00\x00\x00\x00\x01"):
            with self.assertRaises(wire.FrameError):
                wire.parse_header(h)

    def test_big_endian(self):
        self.assertEqual(wire.parse_header(b"\x00\x00\x01\x00"), 256)
        self.assertEqual(wire.parse_header(b"\x00\x01\x00\x00"), 65536)  # 리틀엔디언으로 읽으면 256 이 아님


class DecodeTests(unittest.TestCase):
    def test_정상_객체(self):
        self.assertEqual(wire.decode_body(b'{"type":"ping","rid":1}'), {"type": "ping", "rid": 1})

    def test_한글_UTF8(self):
        self.assertEqual(wire.decode_body('{"a":"가나다"}'.encode("utf-8")), {"a": "가나다"})

    def test_잘못된_것들은_전부_bad_json(self):
        cases = {
            "UTF-8 아님": b'{"a":"\xff\xfe"}',
            "JSON 아님": b"not json",
            "비어 있는 객체 뒤 쓰레기": b"{} x",
            "배열": b"[1,2]",
            "문자열": b'"hi"',
            "숫자": b"5",
            "null": b"null",
            "NaN": b'{"a":NaN}',
            "Infinity": b'{"a":Infinity}',
            "너무 긴 정수": b'{"a":' + b"9" * 5000 + b"}",
        }
        for name, body in cases.items():
            with self.subTest(name):
                with self.assertRaises(wire.FrameError) as cm:
                    wire.decode_body(body)
                self.assertEqual(cm.exception.code, "bad_json")

    def test_프레임_한도_안의_가장_깊은_중첩에도_서버가_죽지_않는다(self):
        # 한 프레임(64KiB)에 넣을 수 있는 가장 깊은 중첩. 파이썬 버전에 따라 파싱되기도 하고 RecursionError 가 나기도 한다.
        # 어느 쪽이든 dict 를 돌려주거나 FrameError('bad_json') 여야 하고, 다른 예외로 새면 안 된다.
        depth = (wire.MAX_FRAME - 8) // 2
        body = b'{"a":' + b"[" * depth + b"]" * depth + b"}"
        self.assertLessEqual(len(body), wire.MAX_FRAME)
        try:
            self.assertIsInstance(wire.decode_body(body), dict)
        except wire.FrameError as e:
            self.assertEqual(e.code, "bad_json")

    def test_RecursionError_도_bad_json_으로_바뀐다(self):
        # 3.14 는 이 깊이를 그냥 파싱해서 실제로 안 나므로, 예외가 났을 때의 처리를 직접 시험한다.
        from unittest import mock
        with mock.patch.object(wire.json, "loads", side_effect=RecursionError):
            with self.assertRaises(wire.FrameError) as cm:
                wire.decode_body(b"{}")
        self.assertEqual(cm.exception.code, "bad_json")

    def test_짝없는_서로게이트_이스케이프는_받아들이되_다시_내보낼_수_있다(self):
        # JSON 이스케이프 \ud800 은 파이썬 str 에 짝 없는 서로게이트로 들어온다. 이걸 UTF-8 로 변환하면 터진다.
        msg = wire.decode_body(b'{"rid":"\\ud800"}')
        out = wire.encode(msg)  # ensure_ascii 덕분에 터지지 않아야 한다
        self.assertIn(b"\\ud800", out)


class EncodeTests(unittest.TestCase):
    def test_왕복(self):
        msg = {"type": "login_ok", "id": "abc", "created": True, "note": "한글"}
        data = wire.encode(msg)
        n = wire.parse_header(data[:4])
        self.assertEqual(n, len(data) - 4)
        self.assertEqual(wire.decode_body(data[4:]), msg)

    def test_본문은_ASCII_JSON(self):
        data = wire.encode({"m": "한글"})
        data[4:].decode("ascii")  # 예외가 없어야 한다
        self.assertEqual(json.loads(data[4:])["m"], "한글")

    def test_너무_큰_메시지는_보내지_않는다(self):
        with self.assertRaises(ValueError):
            wire.encode({"x": "a" * wire.MAX_FRAME})

    def test_NaN은_보내지_않는다(self):
        with self.assertRaises(ValueError):
            wire.encode({"x": float("nan")})


if __name__ == "__main__":
    unittest.main()
