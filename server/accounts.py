"""머신무스메 서버 - 계정 저장소 (sqlite3 + scrypt).

로그인 겸 가입: 없는 아이디면 만들고, 있으면 비밀번호를 검증한다. (별도 가입 절차 없음)
소켓과 시계에 의존하지 않는다. 시각은 now 인자(epoch 초)로 받는다.

- 비밀번호는 평문으로 저장하지 않는다: scrypt(솔트 16바이트) 해시만 저장하고 hmac.compare_digest 로 비교한다.
- 아이디가 없을 때 새로 만드는 경로도 같은 비용의 scrypt 를 계산하므로, 응답 시간으로 계정 존재 여부를 알 수 없다.
- 이 모듈의 login_or_register 는 느리다(**약 0.65초**: scrypt N=2^16, r=8, p=2, OWASP 가 최소(N=2^17, r=8, p=1)와 같은 강도로 인정하는 조합). 이벤트 루프를 막지 않도록
  호출하는 쪽에서 스레드로 돌린다. 내부는 스레드 안전하다(DB 접근은 락, 해시 계산은 락 밖).
- **동시에 도는 해시는 HASH_CONCURRENCY(2)개로 제한한다.** 최악의 메모리는 2 x 약 64MiB = 약 128MiB 로, 서비스의 메모리 한도(2GB) 안이다. 그보다 많은 로그인은 기다린다
  (호출하는 쪽의 스레드가 그동안 묶이지만 접속 수가 적은 서버라 문제가 되지 않는다. 주소별 실패 제한은 hub 가 한다).
- **로그인에 성공했을 때 저장된 해시의 비용이 지금 값보다 낮으면 지금 값으로 다시 저장한다**(rehash-on-login). 저장 형식에 비용이 들어 있어서 옛 계정도 그대로 검증된다.
  아직 옮기지 않은 계정이 비밀번호를 틀리면 응답 시간을 맞추려고 지금 비용의 해시를 한 번 더 계산해서 버린다(그래도 아직 옮기지 않은 계정과 없는 아이디의 시간은 옛 비용만큼 다르다:
  접속자 한 명이 한 번 로그인하면 사라지는 차이다).
"""
import base64
import hashlib
import hmac
import os
import re
import sqlite3
import threading
import unicodedata
from typing import NamedTuple, Optional

# 아이디/비밀번호 규칙 (docs/PROTOCOL.md 와 같아야 한다)
ID_PATTERN = re.compile(r"[a-z0-9_]{3,16}")
PW_MIN = 8
PW_MAX = 64

# scrypt 비용. N=2^16, r=8, p=2: 메모리 약 64MiB, 이 서버 PC 에서 약 0.65초. OWASP Password Storage Cheat Sheet 가 최소 설정(N=2^17, r=8, p=1)과 같은 강도로 인정하는 조합이다.
# 저장 형식에 값이 같이 들어가므로 나중에 올려도 옛 계정이 검증된다(로그인하면 새 값으로 다시 저장한다).
SCRYPT_N = 2 ** 16
SCRYPT_R = 8
SCRYPT_P = 2
SCRYPT_DKLEN = 32
SALT_BYTES = 16
HASH_CONCURRENCY = 2            # 동시에 도는 scrypt 의 수
MAX_STORED_N = 2 ** 18          # 저장된 해시의 N 이 이보다 크면 검증하지 않는다(깨진/악의적인 값이 메모리를 쓰게 하지 않는다)
MAX_STORED_R, MAX_STORED_P = 32, 16
MAX_STORED_MEM = 2 ** 28        # 저장된 해시 하나를 검증할 때 쓰는 메모리(128 x N x r)의 상한 256MiB. N 과 r 의 상한을 따로 두면 곱이 1GiB 까지 된다
_HASH_SLOTS = threading.BoundedSemaphore(HASH_CONCURRENCY)


class AuthResult(NamedTuple):
    ok: bool
    created: bool                # 이번 로그인으로 계정이 새로 만들어졌는가
    user_id: Optional[str]       # 정규화된 아이디 (ok 일 때)
    code: Optional[str]          # 실패 코드: wrong_password | register_limited


def normalize_id(raw):
    """아이디 검증과 정규화. 올바르면 소문자로 바꾼 아이디를, 아니면 None 을 돌려준다.

    영문 소문자/숫자/_ 3~16자. 대문자로 쳐도 받아서 소문자로 바꾼다(대소문자 구분 없음).
    ASCII 만 허용한다: 켈빈 기호(K) 같은 비ASCII 문자가 lower() 로 ASCII 가 되어 들어오는 것도 막는다.
    """
    if not isinstance(raw, str) or not raw.isascii():
        return None
    uid = raw.lower()
    return uid if ID_PATTERN.fullmatch(uid) else None


def normalize_password(raw):
    """비밀번호 검증과 정규화. 올바르면 NFC 로 정규화한 문자열을, 아니면 None 을 돌려준다.

    8~64자(정규화 후, 코드포인트 기준), 제어 문자 금지. 한글을 쓰는 OS 마다 조합 방식(NFC/NFD)이 달라
    같은 비밀번호가 다른 바이트가 되는 것을 막으려고 NFC 로 통일한다.
    UTF-8 로 인코딩할 수 없는 문자(JSON 이스케이프로 들어온 짝 없는 서로게이트)도 거부한다.
    """
    if not isinstance(raw, str):
        return None
    pw = unicodedata.normalize("NFC", raw)
    if not (PW_MIN <= len(pw) <= PW_MAX):
        return None
    if any(unicodedata.category(ch) == "Cc" for ch in pw):
        return None
    try:
        pw.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return pw


def _scrypt(password, salt, n, r, p, dklen):
    """scrypt 한 번. 동시에 HASH_CONCURRENCY 개까지만 돈다. hashlib 의 기본 메모리 한도(32MiB)로는 N=2^16 이상이 안 돼서 필요한 만큼(+여유 1MiB)을 준다."""
    maxmem = 128 * r * (n + p + 2) + (1 << 20)
    with _HASH_SLOTS:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=maxmem, dklen=dklen)


def hash_password(password, salt=None):
    """정규화된 비밀번호 -> 'scrypt$N$r$p$솔트(b64)$해시(b64)'."""
    salt = os.urandom(SALT_BYTES) if salt is None else salt
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_DKLEN)
    return "$".join(["scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P),
                     base64.b64encode(salt).decode("ascii"), base64.b64encode(digest).decode("ascii")])


def _parse_stored(stored):
    """저장된 해시 -> (n, r, p, salt, expected). 형식이 이상하거나 비용이 상한을 넘으면 ValueError."""
    scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
    if scheme != "scrypt":
        raise ValueError("scrypt 가 아니다")
    n, r, p = int(n), int(r), int(p)
    if not (2 <= n <= MAX_STORED_N and n & (n - 1) == 0 and 1 <= r <= MAX_STORED_R and 1 <= p <= MAX_STORED_P
            and 128 * n * r <= MAX_STORED_MEM):
        raise ValueError("비용이 범위를 벗어났다")
    return n, r, p, base64.b64decode(salt_b64), base64.b64decode(hash_b64)


def verify_password(password, stored):
    """정규화된 비밀번호가 저장된 해시와 맞는가. 형식이 이상하면 False."""
    try:
        n, r, p, salt, expected = _parse_stored(stored)
        digest = _scrypt(password, salt, n, r, p, len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


def needs_rehash(stored):
    """저장된 해시의 비용이 지금 값(SCRYPT_N, R, P)보다 낮은가(더 높은 것은 그대로 둔다). 형식이 이상하면 False."""
    try:
        n, r, p, _, _ = _parse_stored(stored)
    except (ValueError, TypeError):
        return False
    return n < SCRYPT_N or r < SCRYPT_R or p < SCRYPT_P


class AccountStore:
    def __init__(self, path):
        """path 의 sqlite 파일을 연다(없으면 만든다). 파일 권한은 600 으로 맞춘다."""
        self._lock = threading.Lock()
        # 파일이 만들어지는 순간부터 소유자만 읽도록 umask 를 잠깐 조인다.
        old = os.umask(0o077)
        try:
            self._db = sqlite3.connect(path, check_same_thread=False)
        finally:
            os.umask(old)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        with self._lock, self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS accounts ("
                " id TEXT PRIMARY KEY,"
                " pw_hash TEXT NOT NULL,"
                " created_at REAL NOT NULL,"
                " last_login REAL NOT NULL)"
            )

    def close(self):
        with self._lock:
            self._db.close()

    def count(self):
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]

    def _get_hash(self, user_id):
        with self._lock:
            row = self._db.execute("SELECT pw_hash FROM accounts WHERE id = ?", (user_id,)).fetchone()
        return row[0] if row else None

    def _touch_login(self, user_id, now, rehash=None):
        """last_login 을 갱신한다. rehash=(옛 해시, 새 해시)가 있으면 그 사이에 해시가 바뀌지 않았을 때만 새 해시로 바꾼다."""
        with self._lock, self._db:
            self._db.execute("UPDATE accounts SET last_login = ? WHERE id = ?", (now, user_id))
            if rehash is not None:
                self._db.execute("UPDATE accounts SET pw_hash = ? WHERE id = ? AND pw_hash = ?", (rehash[1], user_id, rehash[0]))

    def login_or_register(self, user_id, password, now, allow_create=True):
        """로그인 겸 가입. user_id, password 는 normalize_id/normalize_password 를 거친 값이어야 한다.

        allow_create 가 False 이면 없는 아이디를 만들지 않고 register_limited 로 실패시킨다.
        (가입 속도 제한은 호출하는 쪽이 판단해서 넘긴다.)
        """
        if normalize_id(user_id) != user_id or normalize_password(password) != password:
            raise ValueError("정규화되지 않은 아이디/비밀번호")

        stored = self._get_hash(user_id)
        if stored is None:
            if not allow_create:
                return AuthResult(False, False, None, "register_limited")
            new_hash = hash_password(password)  # 락 밖: 느린 계산
            try:
                with self._lock, self._db:
                    self._db.execute(
                        "INSERT INTO accounts (id, pw_hash, created_at, last_login) VALUES (?, ?, ?, ?)",
                        (user_id, new_hash, now, now),
                    )
                return AuthResult(True, True, user_id, None)
            except sqlite3.IntegrityError:
                # 동시에 같은 아이디를 만들려던 다른 요청이 먼저 이겼다. 그쪽 계정으로 검증한다.
                stored = self._get_hash(user_id)
                if stored is None:  # 일어날 수 없지만 방어
                    return AuthResult(False, False, None, "wrong_password")

        outdated = needs_rehash(stored)
        if verify_password(password, stored):
            rehash = (stored, hash_password(password)) if outdated else None   # 락 밖: 느린 계산. 옛 비용으로 저장된 계정을 지금 비용으로 옮긴다
            self._touch_login(user_id, now, rehash)
            return AuthResult(True, False, user_id, None)
        if outdated:
            hash_password(password)    # 옮기지 않은 계정도 틀렸을 때 지금 비용만큼 걸리게 한다(응답 시간으로 계정을 알아내지 못하게). 결과는 버린다
        return AuthResult(False, False, None, "wrong_password")
