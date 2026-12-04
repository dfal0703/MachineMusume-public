"""client/net/validation.py 와 messages.py 단위 테스트. (서버 규칙과 어긋나지 않는지는 tests/test_client_rules.py 가 대조한다)
실행: python3 -m unittest discover -s client/net -t ."""
import unittest

from client.net import messages
from client.net.validation import check_id, check_password


class IdTests(unittest.TestCase):
    def test_올바른_아이디(self):
        for raw, expected in (("alice", "alice"), ("Alice_1", "alice_1"), ("  bob  ", "bob"), ("a_b", "a_b"), ("x" * 16, "x" * 16), ("123", "123")):
            with self.subTest(raw=raw):
                self.assertEqual(check_id(raw), (expected, None))

    def test_틀린_아이디(self):
        for raw in ("", "   ", "ab", "x" * 17, "a b", "a-b", "한글", "ａｌｉｃｅ", "K", "al\nice", None, 5):
            with self.subTest(raw=raw):
                uid, err = check_id(raw)
                self.assertIsNone(uid)
                self.assertTrue(err)


class PasswordTests(unittest.TestCase):
    def test_올바른_비밀번호(self):
        for raw in ("12345678", "a" * 64, "공백 도 되고 한글도 됩니다", "  앞뒤 공백도 포함  ", "p@$$w0rd!#%^&*()"):
            with self.subTest(raw=raw):
                pw, err = check_password(raw)
                self.assertIsNone(err)
                self.assertEqual(pw, __import__("unicodedata").normalize("NFC", raw))

    def test_길이는_NFC로_정규화한_뒤에_센다(self):
        import unicodedata
        decomposed = unicodedata.normalize("NFD", "한글비밀번호")       # 6글자가 16 코드포인트로 풀린 것 (macOS 같은 곳의 입력 방식)
        self.assertEqual(len(decomposed), 16)                            # 합치기 전 길이로만 세면 8자 이상이라 통과해 버린다
        pw, err = check_password(decomposed)
        self.assertIsNone(pw)           # NFC 로 합치면 6자라서 8자 미만이다
        self.assertIn("6자", err)
        self.assertEqual(check_password(unicodedata.normalize("NFD", "한글비밀번호12"))[1], None)    # 합치면 8자

    def test_틀린_비밀번호(self):
        for raw, text in (("", "입력"), (None, "입력"), ("short", "8"), ("a" * 65, "64"), ("line1\nline2 abc", "제어"), ("tab\tpassword", "제어"),
                          ("nul\x00password", "제어"), ("bad\ud800surrogate", "쓸 수 없는")):
            with self.subTest(raw=raw):
                pw, err = check_password(raw)
                self.assertIsNone(pw)
                self.assertIn(text, err)


class MessagesTests(unittest.TestCase):
    def test_코드별_문구(self):
        self.assertIn("비밀번호가 틀렸습니다", messages.describe("wrong_password"))
        self.assertIn("업데이트", messages.describe("unsupported_version"))

    def test_모르는_코드(self):
        self.assertEqual(messages.describe("nope", fallback="서버 문구"), "서버 문구")
        self.assertIn("nope", messages.describe("nope"))

    def test_retry_after_는_올려서_정수_초로(self):
        self.assertIn("600초", messages.describe("too_many_failures", {"retry_after": 600}))
        self.assertIn("541초", messages.describe("too_many_failures", {"retry_after": 540.2}))
        self.assertIn("5초", messages.describe("too_many_failures", {"retry_after": 5.0}))

    def test_필드가_빠진_서버_응답에도_깨지지_않는다(self):
        text = messages.describe("too_many_failures", {})
        self.assertIn("잠시", text)
        self.assertNotIn("{", text)

    def test_연결_실패에는_자세한_이유가_붙는다(self):
        self.assertIn("거부", messages.describe("connect_failed", {"detail": "연결이 거부됨"}))
        self.assertIn("handshake", messages.describe("tls_failed", {"detail": "handshake failure"}))

    def test_서버가_추가_필드를_보내면_문구에_넣는다(self):
        self.assertIn("2번 칸에 대표 모델이 없습니다", messages.describe("no_model_in_slot", {"slot": 2}))
        text = messages.describe("no_model_in_slot", {"slot": 3, "user": "bob_2"})
        self.assertTrue(text.startswith("bob_2 님의 3번 칸"), text)
        self.assertIn("48.0MiB", messages.describe("models_too_large", {"total": 48 * 1024 * 1024, "limit": 32 * 1024 * 1024}))
        self.assertIn("32.0MiB", messages.describe("models_too_large", {"total": 48 * 1024 * 1024, "limit": 32 * 1024 * 1024}))

    def test_추가_필드가_없거나_이상해도_깨지지_않는다(self):
        for data in (None, {}, {"slot": None}, {"slot": "2"}, {"slot": True}, {"slot": -1}, {"user": 5}, {"user": ""}):
            with self.subTest(data=data):
                self.assertIn("대표 모델이 없습니다", messages.describe("no_model_in_slot", data))
        for data in (None, {}, {"total": "x"}, {"total": 5}, {"limit": 5}):
            with self.subTest(data=data):
                text = messages.describe("models_too_large", data)
                self.assertIn("32MiB", text)
                self.assertNotIn("지금", text, "크기가 다 오지 않았으면 크기 안내를 덧붙이지 않는다")

    def test_서버가_보낸_값이_문구_틀을_깨지_못한다(self):
        text = messages.describe("no_model_in_slot", {"slot": 2, "user": "{x}"})
        self.assertIn("{x}", text)

    def test_모든_문구에_자리표시자가_남지_않는다(self):
        for code in messages._TEXT:
            with self.subTest(code=code):
                self.assertNotIn("{", messages.describe(code, {"retry_after": 3, "detail": "d"}))

    def test_문구에_서버가_보낸_값이_코드로_해석되지_않는다(self):
        # 서버가 보낸 값에 { } 가 들어 있어도 문구 틀이 깨지지 않는다 (format 은 틀에만 적용된다)
        text = messages.describe("too_many_failures", {"retry_after": "{evil}"})
        self.assertIn("{evil}", text)


if __name__ == "__main__":
    unittest.main()
