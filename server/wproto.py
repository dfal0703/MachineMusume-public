"""로비 서버 <-> 경기 워커 통신 틀. 표준 라이브러리만 쓰고, 소켓 없이도 시험할 수 있다.

메시지 하나 = JSON 헤더 프레임 + 이진 덩어리(blob) 여러 개.

    헤더 프레임   4바이트 big-endian 길이 + UTF-8 JSON 객체   (common/wire.py 와 같은 프레임, 최대 MAX_HEADER)
    blob          헤더의 "blobs": [길이, ...] 에 미리 선언한 길이만큼의 바이트가 차례로 이어진다 (구분자 없음)

번들(최대 16MiB)이나 리플레이처럼 큰 데이터는 JSON 에 넣지 않고 blob 으로 보낸다. 선언한 길이의 합이 한도를 넘으면
본문을 읽기 전에 거부하므로, 상대가 큰 길이를 선언해도 메모리를 잡지 못한다.
(클라이언트 <-> 로비 서버의 프로토콜(docs/PROTOCOL.md)과는 별개의, 서버 안쪽 통신이다)
"""
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트 (common 패키지)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from common import wire  # noqa: E402

MAX_HEADER = 256 * 1024
MAX_BLOBS = 32
DEFAULT_MAX_TOTAL = 64 * 1024 * 1024


class ProtocolError(Exception):
    """통신 규칙 위반. code: bad_frame | bad_json | bad_blobs | too_large | closed"""

    def __init__(self, code, message=""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


def encode(header, blobs=()):
    """(header dict, blob 바이트 목록) -> 보낼 바이트. header 의 "blobs" 는 자동으로 채워진다."""
    blobs = [bytes(b) for b in blobs]
    if len(blobs) > MAX_BLOBS:
        raise ValueError(f"blob 은 {MAX_BLOBS}개까지다")
    head = dict(header)
    head["blobs"] = [len(b) for b in blobs]
    return b"".join([wire.encode(head, MAX_HEADER), *blobs])


def _declared_sizes(header, max_total):
    sizes = header.get("blobs", [])
    if not isinstance(sizes, list) or len(sizes) > MAX_BLOBS or any(type(n) is not int or n < 0 for n in sizes):
        raise ProtocolError("bad_blobs", "blobs 는 0 이상의 정수 목록이어야 한다")
    if sum(sizes) > max_total:
        raise ProtocolError("too_large", f"blob 합계가 {max_total:,}바이트를 넘는다")
    return sizes


def _parse_header_frame(length_bytes):
    try:
        return wire.parse_header(length_bytes, MAX_HEADER)
    except wire.FrameError as e:
        raise ProtocolError("bad_frame", e.detail) from None


def _decode_header(body):
    try:
        return wire.decode_body(body)
    except wire.FrameError as e:
        raise ProtocolError("bad_json", e.detail) from None


async def read_message(reader, max_total=DEFAULT_MAX_TOTAL):
    """asyncio StreamReader 에서 메시지 하나를 읽어 (header, [blob...]) 을 돌려준다.
    메시지 경계에서 상대가 깨끗이 닫았으면 None. 읽는 도중에 닫히면 ProtocolError('closed')."""
    try:
        length_bytes = await reader.readexactly(wire.HEADER_SIZE)
    except asyncio.IncompleteReadError as e:
        if not e.partial:
            return None
        raise ProtocolError("closed", "헤더를 읽다가 연결이 닫혔다") from None
    try:
        header = _decode_header(await reader.readexactly(_parse_header_frame(length_bytes)))
        sizes = _declared_sizes(header, max_total)
        return header, [await reader.readexactly(n) for n in sizes]
    except asyncio.IncompleteReadError:
        raise ProtocolError("closed", "메시지를 읽다가 연결이 닫혔다") from None


def _read_exact(f, n):
    chunks, remaining = [], n
    while remaining:
        chunk = f.read(remaining)
        if not chunk:
            raise ProtocolError("closed", "메시지를 읽다가 입력이 끝났다")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_message_file(f, max_total=DEFAULT_MAX_TOTAL):
    """read_message 의 동기 버전(파일 객체, 자식 프로세스의 표준 입력용)."""
    first = f.read(wire.HEADER_SIZE)
    if not first:
        return None
    if len(first) < wire.HEADER_SIZE:
        first += _read_exact(f, wire.HEADER_SIZE - len(first))
    header = _decode_header(_read_exact(f, _parse_header_frame(first)))
    sizes = _declared_sizes(header, max_total)
    return header, [_read_exact(f, n) for n in sizes]


def write_message_file(f, header, blobs=()):
    f.write(encode(header, blobs))
    f.flush()
