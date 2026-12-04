"""accounts.py 단위 테스트: 아이디/비밀번호 규칙, 로그인 겸 가입, 저장 방식. 실행: cd server && python3 -m unittest"""
import os
import sqlite3
import stat
import tempfile
import threading
import unittest
import unicodedata

import base64
import hashlib
from unittest import mock

import accounts
from accounts import AccountStore, normalize_id, normalize_password

REAL_COST = (accounts.SCRYPT_N, accounts.SCRYPT_R, accounts.SCRYPT_P)     # 운영 비용(아래에서 시험 속도를 위해 잠깐 낮춘다)
_SAVED = {}


def setUpModule():
    """이 파일의 시험 대부분은 규칙을 보는 것이라 해시를 싸게 한다(운영 비용은 한 시험이 진짜 값으로 따로 확인한다)."""
    _SAVED.update(N=accounts.SCRYPT_N, P=accounts.SCRYPT_P)
    accounts.SCRYPT_N, accounts.SCRYPT_P = 2 ** 10, 2


def tearDownModule():
    accounts.SCRYPT_N, accounts.SCRYPT_P = _SAVED["N"], _SAVED["P"]


class IdRuleTests(unittest.TestCase):
    def test_올바른_아이디(self):
        for raw in ("abc", "abc123", "a_b", "a" * 16, "___", "007"):
            self.assertEqual(normalize_id(raw), raw, raw)

    def test_대문자는_소문자로_바꿔_받는다(self):
        self.assertEqual(normalize_id("AbC_1"), "abc_1")

    def test_잘못된_아이디(self):
        bad = ["", "ab", "a" * 17, "a b", "a-b", "a.b", "가나다", "abc\n", "abc ", " abc", "a\x00b",
               "Kelvin"]  # 켈빈 기호: lower() 하면 'k' 가 되지만 비ASCII 라서 거부해야 한다
        for raw in bad:
            self.assertIsNone(normalize_id(raw), repr(raw))

    def test_문자열이_아니면_거부(self):
        for raw in (None, 123, 1.5, True, ["abc"], {"a": 1}, b"abc"):
            self.assertIsNone(normalize_id(raw), repr(raw))


class PasswordRuleTests(unittest.TestCase):
    def test_올바른_비밀번호(self):
        for raw in ("12345678", "a" * 64, "비밀번호는여덟글자", "with space ok", "!@#$%^&*()"):
            self.assertEqual(normalize_password(raw), unicodedata.normalize("NFC", raw), raw)

    def test_길이_경계(self):
        self.assertIsNone(normalize_password("a" * 7))
        self.assertIsNotNone(normalize_password("a" * 8))
        self.assertIsNotNone(normalize_password("a" * 64))
        self.assertIsNone(normalize_password("a" * 65))

    def test_제어문자_거부(self):
        for raw in ("abcdefg\n", "abc\tdefgh", "abc\x00defgh", "abcdefgh\x7f", "abc\x1bdefgh"):
            self.assertIsNone(normalize_password(raw), repr(raw))

    def test_짝없는_서로게이트_거부(self):
        # JSON "\ud800" 이스케이프로 들어올 수 있다. 통과시키면 해시 계산 때 UnicodeEncodeError 로 서버가 터진다.
        self.assertIsNone(normalize_password("abcdefg\ud800"))

    def test_문자열이_아니면_거부(self):
        for raw in (None, 12345678, ["a" * 8], b"a" * 8):
            self.assertIsNone(normalize_password(raw), repr(raw))

    def test_NFC_NFD가_같은_비밀번호로_취급된다(self):
        composed = "한글비밀번호입니다"
        decomposed = unicodedata.normalize("NFD", composed)
        self.assertNotEqual(composed, decomposed)
        self.assertEqual(normalize_password(composed), normalize_password(decomposed))

    def test_길이는_정규화_후_코드포인트로_센다(self):
        # NFD 로 풀면 글자 수가 늘어나지만, 정규화 후 8자이면 통과해야 한다.
        eight = unicodedata.normalize("NFD", "가나다라마바사아")
        self.assertGreater(len(eight), 8)
        self.assertEqual(len(normalize_password(eight)), 8)


class HashTests(unittest.TestCase):
    def test_같은_비밀번호도_솔트가_달라_해시가_다르다(self):
        a = accounts.hash_password("password1")
        b = accounts.hash_password("password1")
        self.assertNotEqual(a, b)
        self.assertTrue(accounts.verify_password("password1", a))
        self.assertTrue(accounts.verify_password("password1", b))

    def test_틀린_비밀번호는_거부(self):
        h = accounts.hash_password("password1")
        self.assertFalse(accounts.verify_password("password2", h))
        self.assertFalse(accounts.verify_password("", h))

    def test_저장_형식이_이상하면_False(self):
        for stored in ("", "x", "scrypt$1$2", "md5$1$1$1$AA$AA", "scrypt$a$b$c$AA$AA", "scrypt$16384$8$1$!!$!!"):
            self.assertFalse(accounts.verify_password("password1", stored), stored)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "accounts.sqlite3")
        self.store = AccountStore(self.path)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.store.close()
        except sqlite3.ProgrammingError:
            pass

    def test_없는_아이디는_만들어지고_이후엔_로그인(self):
        r = self.store.login_or_register("alice", "password1", now=100.0)
        self.assertEqual(r, accounts.AuthResult(True, True, "alice", None))
        r = self.store.login_or_register("alice", "password1", now=200.0)
        self.assertEqual(r, accounts.AuthResult(True, False, "alice", None))
        self.assertEqual(self.store.count(), 1)

    def test_틀린_비밀번호는_거절되고_계정은_그대로(self):
        self.store.login_or_register("alice", "password1", now=1.0)
        r = self.store.login_or_register("alice", "password2", now=2.0)
        self.assertEqual(r, accounts.AuthResult(False, False, None, "wrong_password"))
        self.assertTrue(self.store.login_or_register("alice", "password1", now=3.0).ok)
        self.assertEqual(self.store.count(), 1)

    def test_가입이_막혀_있으면_없는_아이디는_만들지_않는다(self):
        r = self.store.login_or_register("bob", "password1", now=1.0, allow_create=False)
        self.assertEqual(r, accounts.AuthResult(False, False, None, "register_limited"))
        self.assertEqual(self.store.count(), 0)

    def test_가입이_막혀_있어도_있는_아이디의_로그인은_된다(self):
        self.store.login_or_register("bob", "password1", now=1.0)
        r = self.store.login_or_register("bob", "password1", now=2.0, allow_create=False)
        self.assertTrue(r.ok and not r.created)

    def test_정규화되지_않은_입력은_예외(self):
        with self.assertRaises(ValueError):
            self.store.login_or_register("Alice", "password1", now=1.0)  # 대문자
        with self.assertRaises(ValueError):
            self.store.login_or_register("alice", "short", now=1.0)

    def test_다시_열어도_계정이_남아_있다(self):
        self.store.login_or_register("alice", "password1", now=1.0)
        self.store.close()
        store2 = AccountStore(self.path)
        self.addCleanup(store2.close)
        self.assertTrue(store2.login_or_register("alice", "password1", now=2.0).ok)
        self.assertFalse(store2.login_or_register("alice", "wrongpass1", now=3.0).ok)

    def test_DB에_평문_비밀번호가_없다(self):
        secret = "아주-특별한-비밀번호-XYZ-12345"
        self.store.login_or_register("alice", secret, now=1.0)
        self.store.close()
        with open(self.path, "rb") as f:
            raw = f.read()
        self.assertNotIn(secret.encode("utf-8"), raw)
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        (stored,) = db.execute("SELECT pw_hash FROM accounts WHERE id = 'alice'").fetchone()
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertNotIn(secret, stored)

    @unittest.skipIf(os.name == "nt", "Windows 는 POSIX 파일 권한 비트를 쓰지 않는다")
    def test_DB_파일은_소유자만_읽는다(self):
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        self.assertEqual(mode, 0o600, oct(mode))

    def test_마지막_로그인_시각이_갱신된다(self):
        self.store.login_or_register("alice", "password1", now=100.0)
        self.store.login_or_register("alice", "password1", now=250.0)
        self.store.close()
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        created, last = db.execute("SELECT created_at, last_login FROM accounts").fetchone()
        self.assertEqual((created, last), (100.0, 250.0))

    def test_같은_아이디를_동시에_만들려_해도_계정은_하나(self):
        # 여러 스레드가 동시에 "없는 아이디"로 로그인 겸 가입을 시도한다. 한 명만 created=True 여야 하고 나머지는 같은 계정으로 검증된다.
        results = []
        barrier = threading.Barrier(6)

        def worker():
            barrier.wait()
            results.append(self.store.login_or_register("racer", "password1", now=1.0))

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 6)
        self.assertTrue(all(r.ok for r in results))
        self.assertEqual(sum(1 for r in results if r.created), 1)
        self.assertEqual(self.store.count(), 1)

    def test_동시_생성_경쟁에서_진_쪽의_틀린_비밀번호는_거절된다(self):
        results = []
        barrier = threading.Barrier(2)

        def worker(pw):
            barrier.wait()
            results.append((pw, self.store.login_or_register("racer", pw, now=1.0)))

        threads = [threading.Thread(target=worker, args=(pw,)) for pw in ("password-A", "password-B")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        winners = [pw for pw, r in results if r.ok]
        self.assertEqual(len(winners), 1)  # 한쪽만 성공, 다른 쪽은 wrong_password
        loser = [r for pw, r in results if not r.ok][0]
        self.assertEqual(loser.code, "wrong_password")
        self.assertTrue(self.store.login_or_register("racer", winners[0], now=2.0).ok)


def stored_with(password, n, r, p):
    """옛 비용으로 저장된 해시(운영 코드와 같은 형식)를 만든다."""
    salt = b"s" * 16
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=128 * r * (n + p + 2) + (1 << 20), dklen=32)
    return "$".join(["scrypt", str(n), str(r), str(p), base64.b64encode(salt).decode(), base64.b64encode(digest).decode()])


class HardeningTests(unittest.TestCase):
    """비밀번호 해시 강화(C-49 B): 운영 비용, 동시 수 제한, 로그인하면 새 비용으로 다시 저장, 응답 시간을 맞추는 계산."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "accounts.sqlite3")
        self.store = AccountStore(self.path)
        self.addCleanup(self.store.close)

    def stored(self, user_id):
        return self.store._get_hash(user_id)

    def put(self, user_id, stored):
        with self.store._lock, self.store._db:
            self.store._db.execute("INSERT INTO accounts (id, pw_hash, created_at, last_login) VALUES (?, ?, 1, 1)", (user_id, stored))

    def test_운영_비용은_OWASP_가_인정하는_조합이다(self):
        n, r, p = REAL_COST
        self.assertEqual(r, 8)
        self.assertIn((n, p), {(2 ** 17, 1), (2 ** 16, 2), (2 ** 15, 3), (2 ** 14, 5), (2 ** 13, 10)})   # Password Storage Cheat Sheet 의 scrypt 항목

    def test_진짜_운영_비용으로_해시하고_검증한다(self):
        with mock.patch.object(accounts, "SCRYPT_N", REAL_COST[0]), mock.patch.object(accounts, "SCRYPT_P", REAL_COST[2]):
            stored = accounts.hash_password("password1")
            self.assertTrue(stored.startswith(f"scrypt${REAL_COST[0]}${REAL_COST[1]}${REAL_COST[2]}$"))
            self.assertTrue(accounts.verify_password("password1", stored))
            self.assertFalse(accounts.verify_password("password2", stored))

    def test_옛_비용으로_저장된_해시도_그대로_검증된다(self):
        stored = stored_with("password1", 2 ** 14, 8, 1)               # 이전 운영 비용(메모리 16MiB)
        self.assertTrue(accounts.verify_password("password1", stored))
        self.assertFalse(accounts.verify_password("password2", stored))
        self.assertTrue(accounts.needs_rehash(stored))

    def test_더_낮지_않은_비용은_다시_저장할_필요가_없다(self):
        current = accounts.hash_password("password1")
        self.assertFalse(accounts.needs_rehash(current))
        self.assertFalse(accounts.needs_rehash(stored_with("password1", 2 ** 11, 8, 2)))     # 지금(2^10)보다 높다
        self.assertFalse(accounts.needs_rehash("이상한 값"))

    def test_저장된_비용이_상한을_넘거나_이상하면_계산하지_않고_거부한다(self):
        for stored in ("scrypt$1073741824$8$1$AA==$AA==", "scrypt$1000$8$1$AA==$AA==", "scrypt$1024$8$999$AA==$AA==", "scrypt$1024$0$1$AA==$AA==", "scrypt$262144$32$1$AA==$AA=="):
            with mock.patch.object(accounts.hashlib, "scrypt") as fake:
                self.assertFalse(accounts.verify_password("password1", stored), stored)
                fake.assert_not_called()

    def test_성공한_로그인은_옛_비용의_해시를_지금_비용으로_다시_저장한다(self):
        self.put("alice", stored_with("password1", 2 ** 8, 8, 1))
        self.assertTrue(self.store.login_or_register("alice", "password1", now=5.0).ok)
        after = self.stored("alice")
        self.assertTrue(after.startswith(f"scrypt${accounts.SCRYPT_N}${accounts.SCRYPT_R}${accounts.SCRYPT_P}$"), after)
        self.assertFalse(accounts.needs_rehash(after))
        self.assertTrue(self.store.login_or_register("alice", "password1", now=6.0).ok)        # 새 해시로도 로그인된다
        self.assertEqual(self.stored("alice"), after)                                           # 이미 지금 비용이면 다시 쓰지 않는다

    def test_틀린_비밀번호는_해시를_바꾸지_않는다(self):
        old = stored_with("password1", 2 ** 8, 8, 1)
        self.put("alice", old)
        self.assertFalse(self.store.login_or_register("alice", "password2", now=5.0).ok)
        self.assertEqual(self.stored("alice"), old)

    def test_그_사이_해시가_바뀌었으면_덮어쓰지_않는다(self):
        old = stored_with("password1", 2 ** 8, 8, 1)
        self.put("alice", old)
        other = stored_with("password1", 2 ** 9, 8, 1)
        original = accounts.hash_password
        def hash_then_change(password, salt=None):
            with self.store._lock, self.store._db:
                self.store._db.execute("UPDATE accounts SET pw_hash = ? WHERE id = 'alice'", (other,))
            return original(password, salt)
        with mock.patch.object(accounts, "hash_password", hash_then_change):
            self.assertTrue(self.store.login_or_register("alice", "password1", now=5.0).ok)
        self.assertEqual(self.stored("alice"), other)

    def test_계산_횟수와_비용이_없는_아이디와_틀린_비밀번호에서_같다(self):
        calls = []
        real = accounts._scrypt
        def spy(password, salt, n, r, p, dklen):
            calls.append((n, r, p))
            return real(password, salt, n, r, p, dklen)
        current = (accounts.SCRYPT_N, accounts.SCRYPT_R, accounts.SCRYPT_P)
        self.store.login_or_register("alice", "password1", now=1.0)                  # 지금 비용으로 저장
        self.put("bob", stored_with("password1", 2 ** 8, 8, 1))                      # 옛 비용으로 저장
        with mock.patch.object(accounts, "_scrypt", spy):
            self.store.login_or_register("nobody", "password1", now=2.0)             # 없는 아이디(가입)
            unknown = list(calls); calls.clear()
            self.store.login_or_register("alice", "wrongpass1", now=3.0)             # 있는 아이디, 틀린 비밀번호
            wrong_new = list(calls); calls.clear()
            self.store.login_or_register("bob", "wrongpass1", now=4.0)               # 옛 비용의 계정, 틀린 비밀번호
            wrong_old = list(calls); calls.clear()
        self.assertEqual(unknown, [current])
        self.assertEqual(wrong_new, [current])                                         # 같은 비용 하나: 응답 시간이 같다
        self.assertEqual(wrong_old, [(2 ** 8, 8, 1), current])                         # 옛 비용 검증 + 지금 비용을 버림 계산(시간을 맞춘다)

    def test_동시에_도는_해시는_제한_수를_넘지_않는다(self):
        running, peak = [0], [0]
        lock = threading.Lock()
        def slow(*args, **kwargs):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            threading.Event().wait(0.05)
            with lock:
                running[0] -= 1
            return b"x" * 32
        with mock.patch.object(accounts.hashlib, "scrypt", slow):
            threads = [threading.Thread(target=accounts.hash_password, args=("password1",)) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertGreaterEqual(peak[0], 1)
        self.assertLessEqual(peak[0], accounts.HASH_CONCURRENCY)


if __name__ == "__main__":
    unittest.main()
