"""common/addrcode.py 단위 테스트. 실행: python -m unittest discover -s common -t ."""
import os
import unittest

from common import addrcode


class EncodeTests(unittest.TestCase):
    def test_되돌릴_수_있다(self):
        for text in ("203.0.113.5", "203.0.113.5:7979", "example.com:7979", "[2001:db8::1]:7979", "a", "내서버.example.com", "x" * 250):
            with self.subTest(text=text):
                token = addrcode.encode(text)
                self.assertTrue(token.startswith("mm1."))
                self.assertEqual(addrcode.decode(token), text)

    def test_토큰에서_주소가_그대로_보이지_않는다(self):
        for text in ("203.0.113.5:7979", "example.com:7979"):
            token = addrcode.encode(text)
            self.assertNotIn(text, token)
            self.assertNotIn(text.split(":")[0], token)

    def test_같은_주소는_같은_토큰이다(self):
        self.assertEqual(addrcode.encode("203.0.113.5:7979"), addrcode.encode(" 203.0.113.5:7979 "))

    def test_다른_주소는_다른_토큰이다(self):
        self.assertNotEqual(addrcode.encode("203.0.113.5"), addrcode.encode("203.0.113.6"))

    def test_빈_값과_너무_긴_값은_거절한다(self):
        for bad in ("", "   ", None, 5, "x" * (addrcode.MAX_TEXT + 1)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                addrcode.encode(bad)

    def test_토큰이_아니거나_깨졌으면_거절한다(self):
        for bad in ("203.0.113.5", "", None, "mm1.", "mm1.!!!", "mm2.abcd", 5, "mm1." + "A" * 5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                addrcode.decode(bad)

    def test_UTF8이_아닌_바이트로_풀리면_거절한다(self):
        import base64
        token = addrcode.PREFIX + base64.urlsafe_b64encode(bytes([0xff, 0xfe, 0xfd, 0xfc])).decode().rstrip("=")
        # 키 스트림과 섞어도 UTF-8 이 아닐 수 있다. 어떤 경우든 ValueError 이거나 문자열이어야 하고 예외가 새지 않는다.
        try:
            self.assertIsInstance(addrcode.decode(token), str)
        except ValueError:
            pass

    def test_is_encoded(self):
        self.assertTrue(addrcode.is_encoded(addrcode.encode("a.b")))
        for no in ("", "203.0.113.5", None, "mm1.", 3):
            self.assertFalse(addrcode.is_encoded(no))

    def test_plain_or_decoded(self):
        self.assertEqual(addrcode.plain_or_decoded("203.0.113.5:1"), "203.0.113.5:1", "옛 설정(평문)은 그대로")
        self.assertEqual(addrcode.plain_or_decoded(addrcode.encode("203.0.113.5:1")), "203.0.113.5:1")
        with self.assertRaises(ValueError):
            addrcode.plain_or_decoded("mm1.%%%")


class MaskTests(unittest.TestCase):
    def test_알고_있는_주소는_어떤_표기든_가린다(self):
        text = "서버 203.0.113.5:7979 에서 확인합니다. 203.0.113.5 에 연결"
        out = addrcode.mask_text(text, "203.0.113.5:7979")
        self.assertNotIn("203.0.113.5", out)
        self.assertEqual(out.count(addrcode.MASK), 2)

    def test_도메인도_가린다(self):
        out = addrcode.mask_text("example.com:7979 에 연결할 수 없습니다 (Example.COM)", "example.com:7979")
        self.assertNotIn("xample", out)

    def test_IPv6_대괄호_표기(self):
        out = addrcode.mask_text("서버 [2001:db8::1]:7979 접속, 2001:db8::1 응답", "[2001:db8::1]:7979")
        self.assertNotIn("2001:db8", out)

    def test_모르는_IPv4도_가린다(self):
        self.assertEqual(addrcode.mask_text("연결 198.51.100.7:7979 실패"), f"연결 {addrcode.MASK} 실패")
        self.assertEqual(addrcode.mask_text("원격 198.51.100.7"), f"원격 {addrcode.MASK}")

    def test_루프백과_버전_숫자는_가리지_않는다(self):
        for keep in ("서버 127.0.0.1:7979 에 연결", "버전 v0.7.1 -> v0.7.2", "Python 3.12.3", "0.0.0.0 에서 듣는다", "localhost:7979"):
            with self.subTest(keep=keep):
                self.assertEqual(addrcode.mask_text(keep, "127.0.0.1:7979"), keep)

    def test_주소가_아닌_글은_그대로다(self):
        self.assertEqual(addrcode.mask_text("업데이트했습니다: v0.7.1 (파일 78개)"), "업데이트했습니다: v0.7.1 (파일 78개)")

    def test_다른_낱말_안의_글자는_가리지_않는다(self):
        self.assertEqual(addrcode.mask_text("server 와 observer", "server"), "server 와 observer".replace("server 와", f"{addrcode.MASK} 와"))
        self.assertEqual(addrcode.mask_text("observer", "server"), "observer")

    def test_빈_주소는_무시한다(self):
        self.assertEqual(addrcode.mask_text("그대로", "", None), "그대로")

    def test_variants(self):
        self.assertEqual(set(addrcode.variants("203.0.113.5:7979")), {"203.0.113.5:7979", "203.0.113.5", "[203.0.113.5]:7979"})
        self.assertIn("[2001:db8::1]", addrcode.variants("[2001:db8::1]:7979"))
        self.assertEqual(addrcode.variants(""), [])


@unittest.skipUnless(os.name == "nt", "DPAPI 는 윈도우에만 있다")
class LocalTokenTests(unittest.TestCase):
    """`mm2.`: 이 윈도우 사용자 계정에 묶은 가림 (DPAPI). 진짜 윈도우 API 로 시험한다."""

    def test_왕복(self):
        for text in ("203.0.113.5:7979", "example.com", "[2001:db8::1]:7979", "내서버.example.com:1"):
            with self.subTest(text=text):
                token = addrcode.encode_local(text)
                self.assertTrue(token.startswith(addrcode.PREFIX_LOCAL), token[:6])
                self.assertEqual(addrcode.decode(token), text)

    def test_토큰에_주소가_보이지_않고_부를_때마다_다르다(self):
        a, b = addrcode.encode_local("203.0.113.5:7979"), addrcode.encode_local("203.0.113.5:7979")
        self.assertNotEqual(a, b, "DPAPI 가 무작위 값을 섞는다")
        self.assertNotIn("203.0.113.5", a)
        self.assertEqual(addrcode.decode(a), addrcode.decode(b))

    def test_변조하면_풀리지_않는다(self):
        token = addrcode.encode_local("203.0.113.5:7979")
        body = token[len(addrcode.PREFIX_LOCAL):]
        for bad in (addrcode.PREFIX_LOCAL + body[:-8] + "AAAAAAAA", addrcode.PREFIX_LOCAL + body[10:], addrcode.PREFIX_LOCAL + "AAAA", addrcode.PREFIX_LOCAL + "!!!"):
            with self.subTest(bad=bad[:20]), self.assertRaises(ValueError):
                addrcode.decode(bad)

    def test_다른_PC의_것이거나_옛_mm1_토큰도_모양은_토큰이다(self):
        self.assertTrue(addrcode.is_encoded(addrcode.encode_local("a.b")))
        self.assertTrue(addrcode.is_encoded(addrcode.encode("a.b")))
        self.assertEqual(addrcode.plain_or_decoded(addrcode.encode_local("203.0.113.5")), "203.0.113.5")

    def test_이_계정에_묶이지_않은_토큰과_섞이지_않는다(self):
        """mm1 은 어디서든 풀리고 mm2 는 이 계정에서만 풀린다. 같은 주소의 두 토큰은 다르다."""
        self.assertNotEqual(addrcode.encode("203.0.113.5"), addrcode.encode_local("203.0.113.5"))


class LocalFallbackTests(unittest.TestCase):
    def test_DPAPI_를_쓸_수_없으면_mm1_로_가린다(self):
        from unittest import mock
        with mock.patch.object(addrcode, "_dpapi", side_effect=OSError("없음")):
            token = addrcode.encode_local("203.0.113.5:7979")
        self.assertTrue(token.startswith(addrcode.PREFIX))
        self.assertFalse(token.startswith(addrcode.PREFIX_LOCAL))
        self.assertEqual(addrcode.decode(token), "203.0.113.5:7979")

    def test_mm2_토큰을_이_환경에서_풀_수_없으면_ValueError(self):
        from unittest import mock
        with mock.patch.object(addrcode, "_dpapi", side_effect=OSError("다른 계정")):
            with self.assertRaises(ValueError) as cm:
                addrcode.decode(addrcode.PREFIX_LOCAL + "QUJDREVGRw")
        self.assertIn("다른 PC", str(cm.exception))

    def test_입력_검사는_그대로다(self):
        for bad in ("", "   ", None, "x" * 400):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                addrcode.encode_local(bad)

    def test_윈도우가_아니면_DPAPI_를_부르지_않는다(self):
        from unittest import mock
        with mock.patch.object(addrcode.os, "name", "posix"):
            self.assertTrue(addrcode.encode_local("a.b").startswith(addrcode.PREFIX))
            with self.assertRaises(ValueError):
                addrcode.decode(addrcode.PREFIX_LOCAL + "QUJDREVGRw")

    def test_ctypes_wintypes_를_쓰지_않는다(self):
        """이미 나간 exe 에 없을 수 있다 (런처 코드로 이 파일이 옛 exe 에 간다)."""
        with open(addrcode.__file__, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("wintypes", text.replace("ctypes.wintypes 도 쓰지 않는다", "").replace("ctypes.wintypes`", ""))


class CopyTests(unittest.TestCase):
    """런처 코드 갱신은 common/ 을 싣지 않아서 런처 창은 복사본(tools/launcher_gui/addrcode.py)을 쓴다. 둘이 어긋나면 클라이언트가 런처가 넘긴 주소를 풀지 못한다."""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def read(self, *parts):
        with open(os.path.join(self.ROOT, *parts), "rb") as f:
            return f.read().replace(b"\r\n", b"\n")

    def test_런처_쪽_복사본과_내용이_같다(self):
        self.assertEqual(self.read("common", "addrcode.py"), self.read("tools", "launcher_gui", "addrcode.py"),
                         "common/addrcode.py 를 고쳤으면 tools/launcher_gui/addrcode.py 도 같은 내용으로 맞춘다")

    def test_두_쪽의_토큰이_서로_풀린다(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("launcher_gui_addrcode_copy", os.path.join(self.ROOT, "tools", "launcher_gui", "addrcode.py"))
        copy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(copy)
        for text in ("203.0.113.5:7979", "example.com", "[2001:db8::1]:7979"):
            self.assertEqual(copy.encode(text), addrcode.encode(text))
            self.assertEqual(addrcode.decode(copy.encode(text)), text)
            self.assertEqual(copy.decode(addrcode.encode(text)), text)


if __name__ == "__main__":
    unittest.main()
