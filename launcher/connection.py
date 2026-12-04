"""런처의 서버 연결: TLS(인증서 지문 고정)로 접속해서 업데이트 메시지를 주고받는다. 표준 라이브러리와 common/wire.py 만 쓴다.

런처는 로그인하지 않는다(로그인 정보가 없다). `hello` 를 받은 뒤 바로 `update_info`, `update_get` 만 쓴다(docs/PROTOCOL.md "클라이언트 업데이트").
인증서 지문이 설정과 다르면 **아무것도 보내지 않고** 끊는다. 지문은 런처에 내장된 값(또는 사용자가 믿고 설정한 값)이다.

연결은 서버가 정한 시간 제한(로그인 전 연결은 업데이트를 받는 동안 연결한 지 120초까지만 연장)으로 끊길 수 있어서, 끊기면 다시 접속해서 하던 요청을 이어 간다.
"""
import base64
import hashlib
import socket
import ssl

from . import _paths  # noqa: F401  (저장소 루트를 import 경로에 넣는다: common 패키지)
from common import wire
from . import pins as pinsmod
from . import sniname  # common/sniname.py 의 복사본 (런처 코드 갱신은 common/ 을 싣지 않는다)

CHANNEL_CLIENT, CHANNEL_CODE = "client", "code"   # 업데이트 채널: 클라이언트 프로그램 파일(기본), 런처 자신의 코드 (docs/PROTOCOL.md "채널")
DEFAULT_TIMEOUT = 15.0
MAX_FILE_BYTES = 64 * 1024 * 1024    # 파일 하나가 이보다 크다고 하면 받지 않는다 (서버 제공 한도와 같다)
RETRIES = 3


class LauncherError(Exception):
    """런처가 계속할 수 없는 문제. message 는 사용자에게 보여 줄 한국어 설명이다."""


class PinMismatch(LauncherError):
    """서버 인증서의 지문이 설정과 다르다. 중간자 공격이거나 서버 인증서가 바뀐 것이다."""


class ChannelUnsupported(LauncherError):
    """서버가 이 채널을 모르거나(옛 서버: channel 을 무시하고 다른 채널의 정보를 준다) 제공하지 않는다. 런처 코드 갱신에서는 조용히 건너뛴다."""


class ServerError(LauncherError):
    """서버가 error 메시지로 답했다. code 는 PROTOCOL.md 의 에러 코드."""

    def __init__(self, code, message=""):
        super().__init__(f"서버가 거절했다: {code} {message}".strip())
        self.code = code


class IntegrityError(LauncherError):
    """받은 내용이 목록(서명된 매니페스트)과 맞지 않다: 크기나 해시가 다르거나 응답이 이상하다."""


class UpdateConnection:
    def __init__(self, host, port, fingerprint, tls=True, timeout=DEFAULT_TIMEOUT, channel=CHANNEL_CLIENT):
        self.host, self.port, self.fingerprint, self.tls, self.timeout = host, int(port), (fingerprint or "").lower(), tls, timeout
        try:    # 지문은 `주,예비,...` 목록일 수 있다(launcher/pins.py). 올바르지 않으면 어떤 인증서도 맞지 않아서 접속은 지문 불일치로 끝난다(옛 동작 그대로)
            self.pins = pinsmod.parse_pins(self.fingerprint)
        except ValueError:
            self.pins = ()
        self.channel = channel
        self.retries = RETRIES
        self.sock = None
        self.chunk_size = 32768
        self._rid = 0

    # ---- 연결 ----

    def connect(self):
        self.close()
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        try:
            if self.tls:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx.minimum_version = ssl.TLSVersion.TLSv1_3   # 서버가 1.2 를 받아도 런처는 1.3 만 맺는다(1.2 로 내리는 중간자 공격을 막는다)
                ctx.check_hostname = False       # 주소로 확인하지 않는다. 대신 아래에서 지문을 확인한다.
                ctx.verify_mode = ssl.CERT_NONE  # 자체 서명 인증서라 CA 검증은 불가능하다.
                try:  # 서버가 접속 이름(SNI)을 요구해도 접속되도록 (첫 번째, 주) 지문에서 만든 이름을 보낸다. 서버를 이름으로 확인하지는 않는다(지문 고정 그대로)
                    server_name = sniname.sni_for(self.pins[0]) if self.pins else None
                except ValueError:
                    server_name = None   # 지문이 이상하면 이름 없이 접속한다 (아래에서 지문 불일치로 끊긴다)
                sock = ctx.wrap_socket(raw, server_hostname=server_name)
                raw = sock
                if hashlib.sha256(sock.getpeercert(binary_form=True)).hexdigest() not in self.pins:     # 목록 중 하나라도 같으면 통과
                    raise PinMismatch("서버 인증서의 지문이 다릅니다. 연결하지 않습니다. (주소가 맞는지, 서버 인증서가 바뀌었는지 확인하세요)")
            self.sock = raw
            hello = self._recv()
        except BaseException:
            raw.close()
            self.sock = None
            raise
        if hello.get("type") == "error":  # 접속자가 가득 차면 hello 대신 server_busy 가 온다
            self.close()
            raise ServerError(hello.get("code", "?"), hello.get("message", ""))
        if hello.get("type") != "hello" or hello.get("v") != wire.PROTOCOL_VERSION:
            self.close()
            raise LauncherError("서버의 프로토콜 버전이 맞지 않습니다. 런처를 업데이트해야 합니다.")
        return self

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def __enter__(self):
        return self.connect()

    def __exit__(self, *exc):
        self.close()

    # ---- 프레임 ----

    def _read_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("연결이 닫힘")
            buf += chunk
        return buf

    def _recv(self):
        self.sock.settimeout(self.timeout)
        try:
            length = wire.parse_header(self._read_exact(wire.HEADER_SIZE))
            return wire.decode_body(self._read_exact(length))
        except wire.FrameError as e:
            raise LauncherError(f"서버의 응답 형식이 올바르지 않습니다 ({e.code})") from None

    def _request_once(self, msg):
        self._rid += 1
        rid = self._rid
        self.sock.sendall(wire.encode({**msg, "rid": rid}))
        for _ in range(8):  # 서버가 먼저 보낸 알림이 끼어 있으면 건너뛴다
            reply = self._recv()
            if reply.get("rid") == rid:
                if reply.get("type") == "error":
                    raise ServerError(reply.get("code", "?"), reply.get("message", ""))
                return reply
        raise LauncherError("서버가 요청에 답하지 않았습니다")

    def request(self, msg):
        """요청 하나를 보내고 응답을 돌려준다. 연결이 끊겼거나 시간이 지났으면 다시 접속해서 최대 RETRIES 번까지 되풀이한다."""
        last = None
        for attempt in range(self.retries):
            try:
                if self.sock is None:
                    self.connect()
                return self._request_once(msg)
            except (OSError, EOFError) as e:  # 연결 문제(시간 초과 포함): 서버의 시간 제한으로 끊겼을 수 있다
                last = e
                self.close()
            except ServerError as e:
                if e.code == "update_limit":  # 이 연결로 받을 수 있는 양을 넘었다: 다시 접속하면 된다
                    last = e
                    self.close()
                else:
                    raise
        raise LauncherError(f"서버와 통신하지 못했습니다: {last}")

    # ---- 업데이트 ----

    def _channel_field(self):
        """기본 채널은 아무것도 더하지 않는다(옛 서버와 똑같은 요청). 다른 채널은 `channel` 을 더한다."""
        return {} if self.channel == CHANNEL_CLIENT else {"channel": self.channel}

    def info(self):
        reply = self.request({"type": "update_info", **self._channel_field()})
        if self.channel != CHANNEL_CLIENT and reply.get("channel") != self.channel:
            raise ChannelUnsupported(f"서버가 '{self.channel}' 업데이트 채널을 모릅니다")  # 옛 서버는 channel 을 무시하고 클라이언트 목록 정보를 준다
        self.chunk_size = reply.get("chunk_size") if type(reply.get("chunk_size")) is int and 1 <= reply["chunk_size"] <= wire.MAX_FRAME else 32768
        return reply

    def fetch(self, name, size, sha256=None, progress=None):
        """name("manifest" 또는 매니페스트의 경로)의 내용을 받아서 돌려준다. size 는 기대하는 크기(서명된 목록의 값)이다.
        받은 크기가 다르거나 sha256 이 주어졌는데 다르면 IntegrityError. 서버가 말하는 크기를 믿지 않고 기대값과 대조한다."""
        if type(size) is not int or not (0 <= size <= MAX_FILE_BYTES):
            raise IntegrityError(f"{name}: 크기가 올바르지 않습니다 ({size!r})")
        data = bytearray()
        while True:
            reply = self.request({"type": "update_get", "name": name, "offset": len(data), "length": self.chunk_size, **self._channel_field()})
            if (reply.get("type") != "update_chunk" or reply.get("name") != name or reply.get("offset") != len(data)
                    or (self.channel != CHANNEL_CLIENT and reply.get("channel") != self.channel)
                    or reply.get("total") != size or not isinstance(reply.get("eof"), bool) or not isinstance(reply.get("data"), str)):
                raise IntegrityError(f"{name}: 서버의 응답이 요청과 다릅니다")
            try:
                chunk = base64.b64decode(reply["data"], validate=True)
            except ValueError:
                raise IntegrityError(f"{name}: 받은 데이터가 base64 가 아닙니다") from None
            if len(chunk) > self.chunk_size or len(data) + len(chunk) > size or (not chunk and size > 0):
                raise IntegrityError(f"{name}: 받은 조각의 크기가 이상합니다")
            data += chunk
            if progress:
                progress(len(chunk))
            if len(data) == size:
                if not reply["eof"]:
                    raise IntegrityError(f"{name}: 다 받았는데 서버가 끝이 아니라고 합니다")
                break
            if reply["eof"]:
                raise IntegrityError(f"{name}: 서버가 크기보다 일찍 끝냈습니다 ({len(data)} / {size})")
        return check_content(name, bytes(data), size, sha256)


def check_content(name, data, size, sha256=None):
    """받은 내용이 기대한 크기와 SHA-256 인지 본다. 맞으면 data 를 그대로, 아니면 IntegrityError."""
    if len(data) != size:
        raise IntegrityError(f"{name}: 크기가 목록과 다릅니다 ({len(data)} / {size})")
    if sha256 is not None and hashlib.sha256(data).hexdigest() != sha256:
        raise IntegrityError(f"{name}: 내용의 SHA-256 이 목록과 다릅니다")
    return data
