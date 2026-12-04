"""Ed25519 서명과 검증 (RFC 8032). 표준 라이브러리(hashlib)만 쓴다.

런처는 사용자 PC 에서 파이썬이 설치되지 않은 채 exe 로 돈다. 외부 암호 라이브러리를 더하면 그만큼 배포와 검증이 복잡해지고,
업데이트 목록에 서명 하나를 검증하는 데는 순수 파이썬 구현으로 충분하다(검증 한 번에 수십 밀리초).

    public = public_key(secret)               # secret: 32바이트 시드, public: 32바이트
    sig = sign(secret, message)               # 64바이트
    verify(public, message, sig)              # True / False (예외를 내지 않는다)

주의: 상수 시간 구현이 아니다(파이썬 정수 연산). 서명은 서버 PC 에서 릴리스 때 한 번 하고, 서명 개인키는 root 만 읽는 파일에 둔다.
이 구현이 표준과 같은지는 test_ed25519.py 가 RFC 8032 의 시험 벡터와 OpenSSL(서명과 검증을 서로 교차)로 확인한다.
"""
import hashlib

_P = 2 ** 255 - 19
_Q = 2 ** 252 + 27742317777372353535851937790883648493


def _sha512(data):
    return hashlib.sha512(data).digest()


def _inv(x):
    return pow(x, _P - 2, _P)


_D = -121665 * _inv(121666) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _recover_x(y, sign):
    if y >= _P:
        return None
    x2 = (y * y - 1) * _inv(_D * y * y + 1)
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * _inv(5) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)
_ZERO = (0, 1, 1, 0)


def _add(a, b):
    """확장 좌표의 점 덧셈."""
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    D = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _mul(s, point):
    q = _ZERO
    while s > 0:
        if s & 1:
            q = _add(q, point)
        point = _add(point, point)
        s >>= 1
    return q


def _equal(a, b):
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _compress(point):
    zinv = _inv(point[2])
    x, y = point[0] * zinv % _P, point[1] * zinv % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decompress(data):
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


def _expand(secret):
    if len(secret) != 32:
        raise ValueError("비밀키(시드)는 32바이트여야 한다")
    h = _sha512(secret)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def _hash_q(data):
    return int.from_bytes(_sha512(data), "little") % _Q


def public_key(secret):
    """32바이트 시드에서 32바이트 공개키를 만든다."""
    a, _ = _expand(bytes(secret))
    return _compress(_mul(a, _G))


def sign(secret, message):
    """message 에 대한 64바이트 서명."""
    secret, message = bytes(secret), bytes(message)
    a, prefix = _expand(secret)
    A = _compress(_mul(a, _G))
    r = _hash_q(prefix + message)
    R = _compress(_mul(r, _G))
    h = _hash_q(R + A + message)
    s = (r + h * a) % _Q
    return R + int.to_bytes(s, 32, "little")


def verify(public, message, signature):
    """서명이 맞으면 True. 길이나 형식이 이상해도 예외 없이 False."""
    try:
        public, message, signature = bytes(public), bytes(message), bytes(signature)
    except (TypeError, ValueError):
        return False
    if len(public) != 32 or len(signature) != 64:
        return False
    A = _decompress(public)
    R = _decompress(signature[:32])
    if A is None or R is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _Q:
        return False
    h = _hash_q(signature[:32] + public + message)
    return _equal(_mul(s, _G), _add(R, _mul(h, A)))


def verify_any(public, message, signature):
    """`public` 이 키 하나(bytes)면 verify 와 같다. 키 여러 개(튜플, 리스트: 지금 키와 예비 키)면 **하나라도** 서명이 맞으면 참이다."""
    if isinstance(public, (bytes, bytearray)):
        return verify(bytes(public), message, signature)
    return any(verify(bytes(k), message, signature) for k in public)
