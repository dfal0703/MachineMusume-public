"""클라이언트가 서버 규칙을 복제해 둔 곳이 서버와 어긋나지 않는지 대조한다.

클라이언트의 아이디/비밀번호 사전 검사(client/net/validation.py)와 에러 코드 분류(client/net/connection.py, messages.py)는
서버(server/accounts.py, server/hub.py)가 정한 규칙을 옮겨 둔 것이다. 서버 PC 가 규칙을 바꾸면 이 시험이 실패해서 알려 준다.

실행: python3 -m unittest discover -s tests
"""
import random
import unittest

import support  # noqa: F401  (경로 설정)
import accounts
import hub

from client.net import connection, messages
from client.net.validation import check_id, check_password


def corpus_ids():
    rng = random.Random(1)
    fixed = ["alice", "Alice_1", "ab", "a" * 3, "a" * 16, "a" * 17, "a b", "a-b", "한글", "ＡＢＣ", "K", "x\n", "", "_", "___", "AbC_123",
             "ǅ", "İstanbul", "ß"]
    alphabet = "abcXYZ019_-. 한글éΩ\n\tK"
    for _ in range(300):
        fixed.append("".join(rng.choice(alphabet) for _ in range(rng.randint(0, 20))))
    return fixed


def corpus_passwords():
    rng = random.Random(2)
    fixed = ["", "short", "12345678", "a" * 64, "a" * 65, "  spaced  ", "한글비밀번호12", "line1\nline2 abc", "tab\tpassword", "nul\x00passw",
             "bad\ud800surrogate", "éééééééé", "한" * 3, "ǅǅǅǅǅǅǅǅ", "\x7fdelete!!", "​zero width"]
    alphabet = "abcXYZ019 !@#한글éΩ\n\t\x00\x7f́ᅡᆫ​\ud800"
    for _ in range(400):
        fixed.append("".join(rng.choice(alphabet) for _ in range(rng.randint(0, 80))))
    return fixed


class ValidationAgreesWithServerTests(unittest.TestCase):
    def test_아이디_규칙이_서버와_같다(self):
        for raw in corpus_ids():
            with self.subTest(raw=raw):
                # 클라이언트는 앞뒤 공백을 지워 주고(편의), 그 밖에는 서버와 같아야 한다
                self.assertEqual(check_id(raw)[0], accounts.normalize_id(raw.strip()))

    def test_비밀번호_규칙이_서버와_같다(self):
        for raw in corpus_passwords():
            with self.subTest(raw=raw):
                self.assertEqual(check_password(raw)[0], accounts.normalize_password(raw))

    def test_규칙_상수가_같다(self):
        from client.net import validation
        self.assertEqual(validation.ID_PATTERN.pattern, accounts.ID_PATTERN.pattern)
        self.assertEqual((validation.PW_MIN, validation.PW_MAX), (accounts.PW_MIN, accounts.PW_MAX))


class ErrorCodesAgreeWithServerTests(unittest.TestCase):
    def test_서버의_모든_에러_코드에_클라이언트_문구가_있다(self):
        missing = sorted(set(hub.ERRORS) - set(messages._TEXT))
        self.assertEqual(missing, [], f"서버가 새 에러 코드를 만들었다. client/net/messages.py 에 문구를 더해야 한다: {missing}")

    def test_연결을_닫는_에러의_분류가_서버의_표와_같다(self):
        server_closing = {code for code, (closes, _) in hub.ERRORS.items() if closes}
        self.assertEqual(set(connection.CLOSING_ERRORS), server_closing)

    def test_재접속_분류에_서버가_모르는_코드가_없다(self):
        client_only = {"pin_mismatch", "protocol_error", "client_error"}        # 연결 계층이 만드는 코드
        unknown = (set(connection.NO_RECONNECT) | set(connection.CREDENTIAL_ERRORS)) - set(hub.ERRORS) - client_only
        self.assertEqual(unknown, set())

    def test_서버의_프로토콜_버전을_클라이언트가_지원한다(self):
        from common import wire
        self.assertIn(wire.PROTOCOL_VERSION, connection.SUPPORTED_VERSIONS)

    def test_서버의_기본_시간_제한과_클라이언트의_ping_하한이_맞는다(self):
        cfg = hub.Config()
        self.assertLessEqual(1.0, cfg.ping_interval)
        self.assertLess(cfg.ping_interval * 2, cfg.idle_timeout, "ping 을 한 번 놓쳐도 유휴 제한에 걸리지 않아야 한다")


if __name__ == "__main__":
    unittest.main()
