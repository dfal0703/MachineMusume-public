"""서버와의 연결 하나 (docs/PROTOCOL.md 버전 1). **Qt 를 쓰지 않는다.**

스레드 하나가 접속 -> TLS 지문 확인 -> hello -> login -> ping 을 맡고, 일어난 일을 `events` 큐로 내보낸다.
화면은 큐를 주기적으로 비워 읽으면 된다 (스레드 사이에 주고받는 것은 이 큐와 `stop()`, `send()` 뿐이다).

    conn = Connection(ServerSettings(host="127.0.0.1", port=7979, fingerprint=지문))
    conn.start("alice", "hunter2hunter2")
    ev = conn.events.get()            # Event(kind, data)
    conn.stop()

이벤트 (kind: data):
    connecting  attempt, reconnect              접속을 시작한다
    login_ok    id, created, reconnected        로그인(또는 가입) 성공. created 가 참이면 이번에 계정이 만들어졌다
    pong        latency                         ping 에 대한 응답이 왔다 (초)
    lost        code, message, data, retry_in   로그인한 뒤 연결이 끊겼다. retry_in 초 뒤에 자동으로 다시 접속한다
    failed      code, message, data, phase      더는 시도하지 않는다. phase: "login"(로그인 전) | "online"(로그인한 뒤)
    kicked      reason                          같은 아이디로 다른 곳에서 로그인해서 밀려났다 (자동 재접속 금지)
    message     msg                             이 단계에서 모르는 서버 메시지 (대표 모델, 방 같은 다음 단계용)
    closed                                      stop() 으로 끝났다

규칙 (docs/PROTOCOL.md):
- TLS 접속 이름(SNI)으로 서버 인증서의 지문에서 만든 이름을 보낸다(`common/sniname.py`). 서버가 이름 없는 접속을 받지 않게 하면(인터넷 스캔 서비스가 인증서를 얻지 못하게)
  이 이름이 있어야 접속된다. 이름을 요구하지 않는 서버는 무시한다. 서버를 이름이나 주소로 확인하지는 않는다(아래 지문 고정).
- TLS 는 1.3 만 받는다(1.2 로 내리는 다운그레이드를 막는다).
- TLS 는 지문 고정이다: 접속 직후, **아무것도 보내기 전에** 인증서의 SHA-256 을 설정의 지문과 비교하고 다르면 끊는다. 새 지문을 받아들이지 않는다.
  설정에는 지문이 **여러 개**(주 지문 + 예비 지문) 있을 수 있고, 그중 **하나라도** 같으면 된다. 예비 지문은 서버가 인증서를 예비 것으로 갈 때를 위해 exe 에 미리 넣어 둔 것이다.
  접속 이름(SNI)은 **주 지문**에서 만든다.
- hello 의 버전이 맞는지 **비밀번호를 보내기 전에** 확인한다. 시간 제한 값은 hello 에서 읽는다.
- 로그인한 뒤 ping_interval 마다 ping. 그 간격 안에 pong 이 안 오면 끊긴 것으로 본다.
- 로그인한 뒤 끊기면 1, 2, 4, ... 최대 30초 간격으로 다시 접속하고 저장해 둔 자격으로 다시 로그인한다 (비밀번호는 이 객체의 메모리에만 있고
  디스크에 쓰지 않으며, 끝나면 지운다). kicked, 버전 불일치, 지문 불일치, 클라이언트 버그성 에러, 자격이 거부된 경우에는 다시 접속하지 않는다.
- 로그인하기 전의 실패는 다시 시도하지 않고 failed 로 끝낸다 (사용자가 고쳐서 다시 누르게 한다).
- 비밀번호는 이벤트와 예외 메시지에 넣지 않는다.
"""
import hashlib
import hmac
import queue
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field

from common import addrcode, sniname, wire

SUPPORTED_VERSIONS = (1,)
CONNECT_TIMEOUT = 5.0           # TCP 연결과 TLS 핸드셰이크
HELLO_TIMEOUT = 10.0            # 서버가 hello 를 보낼 때까지 (PROTOCOL.md 의 login_timeout 과 같은 규모)
LOGIN_RESPONSE_TIMEOUT = 40.0   # 서버의 로그인 처리 한도(30초)보다 길게
RECV_POLL = 0.2                 # 이 간격마다 멈춤 요청, ping 시각, 보낼 메시지를 살핀다
MIN_PING_INTERVAL = 1.0         # 서버가 이보다 짧은 ping_interval 을 알려 줘도 이 밑으로는 보내지 않는다 (서버를 두드리지 않으려는 안전장치)
BACKOFF_FIRST = 1.0
BACKOFF_MAX = 30.0
SERVER_BUSY_MIN_WAIT = 5.0      # PROTOCOL.md: server_busy 는 5초 이상 기다렸다가
MAX_FRAME_LIMIT = 1 << 20       # hello 가 알려 주는 max_frame 에 두는 상한 (이상한 서버가 거대한 값을 말해도)

# 다시 접속하지 않고 사용자에게 알리는 코드 (PROTOCOL.md "재접속 규칙")
NO_RECONNECT = frozenset({"pin_mismatch", "unsupported_version", "bad_frame", "bad_json", "bad_message",
                          "unknown_type", "already_logged_in", "too_many_errors", "not_logged_in",
                          "protocol_error", "client_error"})
# 저장한 자격으로는 더 로그인할 수 없다는 뜻의 코드. 다시 접속하지 않고 로그인 화면으로 돌려보낸다.
CREDENTIAL_ERRORS = frozenset({"invalid_id", "invalid_password", "wrong_password", "register_limited"})
# 서버가 에러를 보낸 뒤 연결을 닫는 코드 (PROTOCOL.md 의 에러 코드 표에서 연결이 "닫음"인 것). 곧 연결 끊김으로 이어지므로 따로 알리지 않는다.
CLOSING_ERRORS = frozenset({"bad_frame", "bad_json", "unsupported_version", "too_many_failures", "server_busy", "too_many_errors",
                            "login_timeout", "idle_timeout", "internal_error"})


@dataclass(frozen=True)
class Event:
    kind: str
    data: dict = field(default_factory=dict)

    def get(self, key, default=None):
        return self.data.get(key, default)


class _Fail(Exception):
    """이번 연결을 끝내야 하는 일. code 는 서버의 에러 코드이거나 이 모듈이 만든 코드(messages.py 참고)다."""

    def __init__(self, code, message="", **data):
        super().__init__(f"{code}: {message}" if message else code)
        self.code, self.message, self.data = code, message, data


class _Stop(Exception):
    pass


class _Kicked(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _reason(e):
    if isinstance(e, TimeoutError):
        return "시간이 초과됨"
    return (getattr(e, "strerror", None) or str(e) or type(e).__name__)[:120]


def _close(sock):
    try:
        sock.close()
    except OSError:
        pass


class _Reader:
    """소켓에서 프레임을 읽는다. 시간이 지나도 한 프레임이 다 오지 않으면 None 을 돌려주고, 읽은 조각은 버리지 않는다."""

    def __init__(self, sock, clock):
        self.sock, self.clock = sock, clock
        self.buf = bytearray()
        self.max_frame = wire.MAX_FRAME

    def _parse(self):
        if len(self.buf) < wire.HEADER_SIZE:
            return None
        try:
            length = wire.parse_header(bytes(self.buf[:wire.HEADER_SIZE]), self.max_frame)
            if len(self.buf) < wire.HEADER_SIZE + length:
                return None
            body = bytes(self.buf[wire.HEADER_SIZE:wire.HEADER_SIZE + length])
            msg = wire.decode_body(body)
        except wire.FrameError as e:
            raise _Fail(e.code, e.detail) from None
        del self.buf[:wire.HEADER_SIZE + length]
        return msg

    def read(self, timeout):
        """메시지 하나. timeout 초 안에 다 오지 않으면 None. 연결이 닫혔으면 _Fail("connection_closed")."""
        end = self.clock() + timeout
        while True:
            msg = self._parse()
            if msg is not None:
                return msg
            remaining = end - self.clock()
            if remaining <= 0:
                return None
            self.sock.settimeout(max(remaining, 0.001))
            try:
                chunk = self.sock.recv(65536)
            except TimeoutError:        # socket.timeout 과 같다. ssl.SSLSocket 의 읽기 시간 초과도 이것이다
                return None
            except (ssl.SSLError, OSError) as e:
                raise _Fail("connection_closed", detail=_reason(e)) from None
            if not chunk:
                raise _Fail("connection_closed")
            self.buf += chunk


class Connection:
    def __init__(self, settings, *, connect_timeout=CONNECT_TIMEOUT, hello_timeout=HELLO_TIMEOUT,
                 backoff_first=BACKOFF_FIRST, backoff_max=BACKOFF_MAX, min_ping_interval=MIN_PING_INTERVAL,
                 poll_interval=RECV_POLL, clock=time.monotonic):
        """시간 값들은 시험에서 기다림을 줄이려고 바꿀 수 있게 열어 둔 것이다. 실제 사용에서는 기본값을 쓴다."""
        self.settings = settings
        self.events = queue.Queue()
        self.connect_timeout, self.hello_timeout = connect_timeout, hello_timeout
        self.backoff_first, self.backoff_max = backoff_first, backoff_max
        self.min_ping_interval = min_ping_interval
        self.poll_interval = poll_interval
        self._clock = clock
        self._stop = threading.Event()
        self._outbox = queue.Queue()
        self._thread = None
        self._creds = None
        self._rid = 0
        self._ever_online = False
        self._backoff_reset = False
        self._is_online = threading.Event()     # 로그인한 연결이 열려 있는 동안만 참

    # ---------- 바깥에서 부르는 것 ----------

    def start(self, user_id, password):
        """접속을 시작한다 (스레드를 띄운다). 한 객체로 한 번만 시작할 수 있다."""
        if self._thread is not None:
            raise RuntimeError("이미 시작했다")
        self._creds = (user_id, password)
        self._thread = threading.Thread(target=self._run, name="mm-connection", daemon=True)
        self._thread.start()

    def stop(self, wait=0.0):
        """연결을 끝내라고 요청한다. wait 초까지 스레드가 끝나길 기다린다 (0 이면 기다리지 않는다)."""
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(wait)

    def send(self, msg):
        """로그인한 뒤 서버로 메시지를 보낸다 (다음 단계의 메시지용). 로그인한 연결이 없으면 보내지 않고 버리고 False 를 돌려준다."""
        if not self._is_online.is_set():
            return False
        self._outbox.put(msg)
        return True

    @property
    def alive(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def pending_outgoing(self):
        """아직 서버로 내보내지 못한 메시지 수. 큰 업로드가 큐를 한꺼번에 채우지 않게 보내는 쪽이 이 값을 보고 속도를 맞춘다."""
        return self._outbox.qsize()

    # ---------- 스레드 ----------

    def _mask(self, text):
        """글 속의 서버 주소(와 모르는 IPv4)를 가린다. 운영체제의 오류 글에 주소가 들어 있을 수 있다."""
        return addrcode.mask_text(text, f"{self.settings.host}:{self.settings.port}") if isinstance(text, str) else text

    def _emit(self, kind, **data):
        if kind in ("failed", "lost"):                      # 화면에 보이는 오류 글(message 와 data 의 detail)
            data = {**data, "message": self._mask(data.get("message", "")),
                    "data": {k: self._mask(v) for k, v in (data.get("data") or {}).items()}}
        self.events.put(Event(kind, data))

    def _next_rid(self):
        self._rid += 1
        return self._rid

    def _run(self):
        delay = self.backoff_first
        attempt = 0
        try:
            while True:
                attempt += 1
                self._emit("connecting", attempt=attempt, reconnect=self._ever_online)
                try:
                    self._connect_once()
                except _Stop:
                    self._emit("closed")
                    return
                except _Kicked as k:
                    self._emit("kicked", reason=k.reason)
                    return
                except _Fail as f:
                    if self._stop.is_set():
                        self._emit("closed")
                        return
                    online = self._ever_online
                    if not online or f.code in NO_RECONNECT or f.code in CREDENTIAL_ERRORS:
                        self._emit("failed", code=f.code, message=f.message, data=f.data, phase="online" if online else "login")
                        return
                    if self._backoff_reset:
                        delay, self._backoff_reset = self.backoff_first, False
                    wait = delay
                    if f.code == "server_busy":
                        wait = max(wait, SERVER_BUSY_MIN_WAIT)
                    elif f.code == "too_many_failures":
                        wait = max(wait, _number(f.data.get("retry_after")))
                    self._emit("lost", code=f.code, message=f.message, data=f.data, retry_in=wait)
                    if self._stop.wait(wait):
                        self._emit("closed")
                        return
                    delay = min(delay * 2, self.backoff_max)
        except Exception as e:  # 이 스레드가 말없이 죽으면 화면이 영원히 "접속 중"으로 남는다
            self._emit("failed", code="client_error", message=type(e).__name__, data={}, phase="online" if self._ever_online else "login")
        finally:
            self._creds = None      # 비밀번호를 더 들고 있지 않는다

    def _check_stop(self):
        if self._stop.is_set():
            raise _Stop()

    def _open(self):
        s = self.settings
        if not s.host:
            raise _Fail("connect_failed", detail="서버 주소가 비어 있음")
        try:
            raw = socket.create_connection((s.host, s.port), timeout=self.connect_timeout)
        except OSError as e:
            raise _Fail("connect_failed", detail=_reason(e)) from None
        try:
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        if not s.tls:
            return raw
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3    # 1.3 만 받는다: 중간에서 1.2 로 내리자고 해도(다운그레이드) 응답하지 않는다. 1.3 에서는 서버 인증서도 암호화되어 오간다
        ctx.check_hostname = False          # 주소로 확인하지 않는다. 대신 아래에서 지문을 확인한다 (PROTOCOL.md "암호화")
        ctx.verify_mode = ssl.CERT_NONE     # 자체 서명 인증서라 CA 검증은 불가능하다
        pins = s.pins                       # 첫 번째가 주 지문, 나머지는 예비(서버가 인증서를 갈아도 exe 를 다시 나눠 주지 않으려고 미리 넣어 둔 것)
        try:
            name = sniname.sni_for(pins[0])  # 접속 이름은 주 지문에서 만든다 (서버가 인증서를 갈아도 이 이름은 그대로다)
        except ValueError:
            name = None                     # 지문이 이상하면 이름 없이 접속한다(지문 확인에서 어차피 막힌다)
        try:
            sock = ctx.wrap_socket(raw, server_hostname=name)
        except (ssl.SSLError, OSError) as e:
            _close(raw)
            raise _Fail("tls_failed", detail=_reason(e)) from None
        actual = hashlib.sha256(sock.getpeercert(binary_form=True) or b"").hexdigest()
        if not any([hmac.compare_digest(actual, pin) for pin in pins]):
            _close(sock)
            raise _Fail("pin_mismatch", expected=pins[0], actual=actual)
        return sock

    def _send(self, sock, msg):
        try:
            data = wire.encode(msg)
        except ValueError as e:
            raise _Fail("client_error", f"보낼 메시지가 올바르지 않다: {e}") from None
        try:
            sock.settimeout(self.connect_timeout)
            sock.sendall(data)
        except (ssl.SSLError, OSError) as e:
            raise _Fail("connection_closed", detail=_reason(e)) from None

    def _wait_for(self, reader, timeout, timeout_code):
        """메시지 하나를 기다린다. 멈춤 요청을 살피고, 시간이 지나면 timeout_code 로 실패한다."""
        end = self._clock() + timeout
        while True:
            self._check_stop()
            msg = reader.read(min(self.poll_interval, max(end - self._clock(), 0.001)))
            if msg is not None:
                return msg
            if self._clock() >= end:
                raise _Fail(timeout_code)

    @staticmethod
    def _error_fail(msg):
        extras = {k: v for k, v in msg.items() if k not in ("type", "code", "message", "rid")}
        return _Fail(str(msg.get("code", "unknown")), str(msg.get("message", "")), **extras)

    def _connect_once(self):
        sock = self._open()
        try:
            reader = _Reader(sock, self._clock)
            hello = self._wait_for(reader, self.hello_timeout, "hello_timeout")
            if hello.get("type") == "error":        # server_busy 처럼 hello 대신 에러로 거절하는 경우
                raise self._error_fail(hello)
            if hello.get("type") != "hello":
                raise _Fail("protocol_error", f"hello 가 아닌 메시지 {hello.get('type')!r} 를 받았다")
            version = hello.get("v")
            if isinstance(version, bool) or version not in SUPPORTED_VERSIONS:
                # 비밀번호를 보내기 전에 막는다
                raise _Fail("unsupported_version", "서버의 프로토콜 버전을 지원하지 않는다", server_version=version, supported=list(SUPPORTED_VERSIONS))
            max_frame = hello.get("max_frame")
            if isinstance(max_frame, int) and not isinstance(max_frame, bool) and 1 <= max_frame <= MAX_FRAME_LIMIT:
                reader.max_frame = max_frame
            ping_interval = _number(hello.get("ping_interval"), default=15.0)
            ping_interval = min(max(ping_interval, self.min_ping_interval), 120.0)

            user_id, password = self._creds
            rid = self._next_rid()
            self._send(sock, {"type": "login", "v": wire.PROTOCOL_VERSION, "id": user_id, "password": password, "rid": rid})
            while True:
                resp = self._wait_for(reader, LOGIN_RESPONSE_TIMEOUT, "response_timeout")
                kind = resp.get("type")
                if kind == "login_ok":
                    break
                if kind == "error":
                    raise self._error_fail(resp)
                # 그 밖의 메시지(로그인 전에는 오지 않아야 한다)는 무시한다

            reconnected = self._ever_online
            self._ever_online = True
            self._backoff_reset = True
            self._emit("login_ok", id=str(resp.get("id", user_id)), created=resp.get("created") is True,
                       reconnected=reconnected, ping_interval=ping_interval)
            while not self._outbox.empty():         # 이전 연결에서 보내지 못한 메시지는 버린다
                self._outbox.get_nowait()
            self._is_online.set()
            self._online(sock, reader, ping_interval)
        finally:
            self._is_online.clear()
            _close(sock)

    def _online(self, sock, reader, ping_interval):
        """로그인한 뒤: ping 을 보내고, 서버 메시지를 이벤트로 내보낸다. 예외로만 끝난다."""
        clock = self._clock
        next_ping = clock() + ping_interval
        outstanding = None          # (rid, 보낸 시각)
        last_error = None
        while True:
            self._check_stop()
            try:
                while True:
                    self._send(sock, self._outbox.get_nowait())
            except queue.Empty:
                pass
            now = clock()
            if outstanding is not None and now - outstanding[1] > ping_interval:
                raise _Fail("ping_timeout")
            if outstanding is None and now >= next_ping:
                outstanding = (self._next_rid(), now)
                self._send(sock, {"type": "ping", "rid": outstanding[0]})
                next_ping = now + ping_interval
            try:
                msg = reader.read(self.poll_interval)
            except _Fail as f:
                if f.code == "connection_closed" and last_error is not None:
                    raise last_error from None      # 서버가 에러를 보내고 닫았다: 그 에러가 이유다
                raise
            if msg is None:
                continue
            kind = msg.get("type")
            if kind == "pong":
                if outstanding is not None and msg.get("rid") == outstanding[0]:
                    self._emit("pong", latency=clock() - outstanding[1])
                    outstanding = None
            elif kind == "kicked":
                raise _Kicked(str(msg.get("reason", "")))
            elif kind == "error":
                last_error = self._error_fail(msg)
                if last_error.code in NO_RECONNECT or last_error.code in CREDENTIAL_ERRORS:
                    raise last_error
                if last_error.code not in CLOSING_ERRORS:
                    self._emit("message", msg=msg)      # 연결이 유지되는 에러: 다음 단계의 요청에 대한 응답일 수 있다 (rid)
                # 닫히는 에러는 곧 이어질 연결 끊김의 이유가 된다 (위의 last_error)
            else:
                self._emit("message", msg=msg)


def _number(v, default=0.0):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return default
    return float(v)
