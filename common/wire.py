"""머신무스메 서버 - 메시지 프레이밍과 JSON 규칙 (바이트 수준).

프로토콜의 기준 문서는 docs/PROTOCOL.md 이다. 여기에는 요약만 둔다.

    프레임 = 4바이트 big-endian 길이 N + N바이트 UTF-8 JSON (최상위는 JSON 객체)
    N 은 1 이상 MAX_FRAME 이하. 범위를 벗어나면 본문을 읽지 않고 연결을 닫는다.

이 모듈은 소켓에 의존하지 않는다. 바이트를 넣으면 메시지가 나오고, 메시지를 넣으면 바이트가 나온다.
"""
import json
import struct

PROTOCOL_VERSION = 1
MAX_FRAME = 64 * 1024  # 한 메시지의 최대 크기(본문 바이트). 큰 파일(모델)은 다음 단계에서 따로 다룬다.
HEADER_SIZE = 4

_HEADER = struct.Struct(">I")


class FrameError(Exception):
    """프레임/JSON 규칙 위반. code 는 PROTOCOL.md 의 에러 코드(bad_frame | bad_json)."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def parse_header(header, max_frame=MAX_FRAME):
    """4바이트 헤더에서 본문 길이를 꺼낸다. 0 이거나 max_frame 보다 크면 FrameError('bad_frame')."""
    if len(header) != HEADER_SIZE:
        raise FrameError("bad_frame", "헤더 길이가 4바이트가 아님")
    (length,) = _HEADER.unpack(header)
    if length == 0:
        raise FrameError("bad_frame", "빈 프레임")
    if length > max_frame:
        raise FrameError("bad_frame", f"프레임이 너무 큼: {length} > {max_frame}")
    return length


def _reject_constant(name):
    # NaN, Infinity 는 JSON 표준이 아니다.
    raise ValueError(f"허용되지 않는 값: {name}")


def decode_body(body):
    """본문 바이트 -> dict. UTF-8 이 아니거나, JSON 이 아니거나, 최상위가 객체가 아니면 FrameError('bad_json')."""
    try:
        text = body.decode("utf-8")  # strict: 잘못된 UTF-8 은 예외
        msg = json.loads(text, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        # json.JSONDecodeError, 너무 긴 정수, 너무 깊은 중첩(RecursionError)도 여기로 온다.
        raise FrameError("bad_json", type(e).__name__) from None
    if not isinstance(msg, dict):
        raise FrameError("bad_json", "최상위가 JSON 객체가 아님")
    return msg


def encode(msg, max_frame=MAX_FRAME):
    """dict -> 프레임 바이트(헤더 + 본문).

    ensure_ascii=True 로 비ASCII 문자를 \\uXXXX 로 내보낸다. 어떤 JSON 파서든 그대로 읽고,
    (JSON 이스케이프로 들어올 수 있는) 짝 없는 서로게이트가 있어도 UTF-8 변환에서 터지지 않는다.
    """
    body = json.dumps(msg, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    if len(body) > max_frame:
        raise ValueError(f"보낼 메시지가 너무 큼: {len(body)} > {max_frame}")
    return _HEADER.pack(len(body)) + body
