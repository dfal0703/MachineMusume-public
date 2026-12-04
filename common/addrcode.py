"""서버 주소를 화면, 파일, 로그에 **그대로 드러내지 않기 위한 가림막**. 표준 라이브러리만 쓴다 (런처 exe 와 클라이언트가 같이 쓴다).

**이것은 암호화가 아니다.** 주소를 읽어야 접속할 수 있는 프로그램이 주소를 풀 수 있어야 하므로, 이 코드를 가진 사람은 풀 수 있다.
막는 것은 "눈에 띄는 노출"이다: 로그인 화면, 런처 창, 로그, 설정 파일을 열어 보거나 exe 에서 글자열을 찾는 것(`strings`)으로는 주소가 보이지 않게 한다.
**접속하는 순간의 주소**(`netstat`, 작업 관리자의 리소스 모니터, 패킷 캡처)는 어떤 방법으로도 숨길 수 없다. 진짜로 서버의 IP 를 숨기려면
사용자와 서버 사이에 중계(터널, 프록시)를 두어야 한다.

    token = encode("203.0.113.5:7979")        # "mm1.xxxxxxxx" 설정 파일에 쓴다
    decode(token)                             # "203.0.113.5:7979"
    mask_text("서버 203.0.113.5:7979 에 접속", "203.0.113.5")      # "서버 (서버 주소) 에 접속"

형식은 둘이다:
- `mm1.` + base64url(주소 바이트 XOR 키 스트림). 키 스트림은 고정 문구에서 SHA-256 으로 이어 만든다. 같은 주소는 항상 같은 토큰이다. **어느 PC에서든 풀린다**:
  exe 에 넣는 `defaults.json`, 런처가 클라이언트에 넘기는 환경변수(`MM_SERVER_ENC`)처럼 **PC 를 넘나드는 곳**에 쓴다.
- `mm2.` + base64url(윈도우 DPAPI 로 이 **사용자 계정에 묶은** 값). `encode_local` 이 만든다. **다른 PC나 다른 계정으로 파일을 복사하면 풀리지 않는다**:
  `client.json` 의 `host_enc`, 런처의 `server.mm` 처럼 **이 PC에 남는 파일**에 쓴다. 설정 폴더를 압축해 문제를 알릴 때 주소가 같이 새는 것을 막는다.
  윈도우가 아니거나 DPAPI 를 쓸 수 없으면 `mm1.` 로 가린다. 같은 계정에서는 누구나(이 프로그램의 코드로) 풀 수 있다: 막는 것은 파일이 **밖으로 나갔을 때**의 노출이다.

**이 파일은 두 곳에 같은 내용으로 있다**: `common/addrcode.py`(클라이언트와 빌드 스크립트가 쓴다)와 `tools/launcher_gui/addrcode.py`(런처 창이 쓴다).
런처 코드 갱신은 `launcher/` 와 `launcher_gui/` 만 싣고 `common/` 은 싣지 않으며, 이미 나간 exe 안의 `common/` 에는 이 파일이 없어서 런처 쪽에 복사본을 둔다.
한쪽을 고치면 다른 쪽도 똑같이 고친다(`common/test_addrcode.py` 가 두 파일이 같은지 본다).
"""
import base64
import binascii
import hashlib
import os
import re

PREFIX = "mm1."
PREFIX_LOCAL = "mm2."
MASK = "(서버 주소)"
LOOPBACK = ("localhost", "127.0.0.1", "::1")
_SALT = b"machinemusume/addrcode/v1"
_ENTROPY = b"machinemusume/addrcode/dpapi/v1"        # DPAPI 의 추가 비밀(다른 프로그램이 만든 DPAPI 값과 섞이지 않게 한다)
_IPV4 = re.compile(r"(?<![\w.])(?!127\.)(?!0\.)(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?![\w.])")
MAX_TEXT = 300


def _stream(n):
    out, counter = bytearray(), 0
    while len(out) < n:
        out += hashlib.sha256(_SALT + counter.to_bytes(4, "big")).digest()
        counter += 1
    return bytes(out[:n])


def _xor(data):
    return bytes(a ^ b for a, b in zip(data, _stream(len(data))))


def is_encoded(text):
    """`encode` 가 만든 토큰의 모양인가 (풀 수 있는지는 `decode` 가 가린다)."""
    return isinstance(text, str) and text.startswith((PREFIX, PREFIX_LOCAL)) and len(text) > len(PREFIX)


def encode(text):
    """주소 글자열을 토큰으로 가린다. 비어 있거나 너무 길면 ValueError."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError("가릴 주소가 올바르지 않습니다")
    raw = text.strip().encode("utf-8")
    return PREFIX + base64.urlsafe_b64encode(_xor(raw)).decode("ascii").rstrip("=")


def _dpapi(data, protect):
    """윈도우 DPAPI(CryptProtectData/CryptUnprotectData)로 이 사용자 계정에 묶어 가리거나 푼다. ctypes 만 쓴다(ctypes.wintypes 도 쓰지 않는다:
    이미 나간 exe 에 없을 수 있다). 실패하면 OSError, 윈도우가 아니면 OSError."""
    import ctypes
    if os.name != "nt":
        raise OSError("DPAPI 는 윈도우에만 있다")

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
    fn.restype = ctypes.c_int
    data_buf = ctypes.create_string_buffer(bytes(data), len(data))
    entropy_buf = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
    src = Blob(len(data), ctypes.cast(data_buf, ctypes.POINTER(ctypes.c_char)))
    entropy = Blob(len(_ENTROPY), ctypes.cast(entropy_buf, ctypes.POINTER(ctypes.c_char)))
    out = Blob()
    if not fn(ctypes.byref(src), None, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(out)):      # 0x1: 화면에 묻지 않는다(CRYPTPROTECT_UI_FORBIDDEN)
        raise OSError(ctypes.get_last_error() or 1, "DPAPI 호출이 실패했다")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def encode_local(text):
    """`encode` 와 같지만 가능하면 이 **윈도우 사용자 계정에 묶어서**(`mm2.`) 가린다. 다른 PC나 다른 계정에서는 풀 수 없다. 묶을 수 없으면 `encode` 의 값(`mm1.`).
    같은 주소도 부를 때마다 다른 토큰이 나온다(DPAPI 가 무작위 값을 섞는다). 비어 있거나 너무 길면 ValueError."""
    token = encode(text)                                         # 입력 검사
    try:
        blob = _dpapi(text.strip().encode("utf-8"), protect=True)
    except (OSError, ImportError, AttributeError, ValueError):
        return token
    return PREFIX_LOCAL + base64.urlsafe_b64encode(blob).decode("ascii").rstrip("=")


def _decode_local(token):
    body = token[len(PREFIX_LOCAL):]
    try:
        blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        text = _dpapi(blob, protect=False).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError, OSError, ImportError, AttributeError):
        raise ValueError("이 PC의 이 계정에서는 가려진 주소를 풀 수 없습니다 (다른 PC나 다른 계정에서 복사한 파일이거나 깨졌습니다)") from None
    if not text or len(text) > MAX_TEXT:
        raise ValueError("가려진 주소가 깨졌습니다")
    return text


def decode(token):
    """`encode` 와 `encode_local` 의 반대. 토큰이 아니거나 깨졌거나(`mm2.` 는 다른 PC나 다른 계정의 것이면) ValueError."""
    if not is_encoded(token):
        raise ValueError("가려진 주소 형식이 아닙니다")
    if token.startswith(PREFIX_LOCAL):
        return _decode_local(token)
    body = token[len(PREFIX):]
    try:
        mixed = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        text = _xor(mixed).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise ValueError("가려진 주소가 깨졌습니다") from None
    if not text or len(text) > MAX_TEXT:
        raise ValueError("가려진 주소가 깨졌습니다")
    return text


def plain_or_decoded(text):
    """설정에 적힌 값이 토큰이면 풀고, 아니면(옛 설정, 개발용) 그대로 돌려준다. 토큰인데 깨졌으면 ValueError."""
    return decode(text) if is_encoded(text) else text


def split_server(server):
    """`host`, `host:port`, `[host]`, `[host]:port` -> (host, port). 포트가 없으면 ""."""
    server = (server or "").strip()
    host, port = server, ""
    if server.startswith("[") and "]" in server:
        host, _, rest = server[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
    elif server.count(":") == 1:
        host, _, port = server.partition(":")
    return host, port


def variants(server):
    """주소 하나의 여러 표기: `host:port`, `host`, `[host]:port`, `[host]`. 로그에서 찾아 가릴 글자열들 (긴 것부터)."""
    server = (server or "").strip()
    if not server:
        return []
    host, port = split_server(server)
    found = {server, host}
    if port:
        found.add(f"{host}:{port}")
        found.add(f"[{host}]:{port}")
    if ":" in host:
        found.add(f"[{host}]")
    return sorted((v for v in found if v), key=len, reverse=True)


def mask_text(text, *servers):
    """글 속의 서버 주소를 가린다: 알고 있는 주소(`servers`: `host:port` 같은 표기)와 일반적인 IPv4 주소(루프백 제외)를 `(서버 주소)` 로 바꾼다."""
    text = str(text)
    for server in servers:
        if split_server(server)[0].lower() in LOOPBACK:         # 같은 PC 의 개발용 서버는 숨길 것이 없다
            continue
        for v in variants(server):
            if v:
                text = re.sub(r"(?<![\w.\-])" + re.escape(v) + r"(?![\w\-])", MASK, text, flags=re.IGNORECASE)
    return _IPV4.sub(MASK, text)
