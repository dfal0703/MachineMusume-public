"""화면이 읽는 접속 상태. **Qt 를 쓰지 않는다** (그래서 Qt 없이 시험한다).

연결 계층(connection.py)의 이벤트를 화면 상태와 사용자에게 보여 줄 한국어 문구로 바꾸고, 입력 검사와 설정 저장을 맡는다.
Qt 화면(client/app/controller.py)은 이 객체를 주기적으로 `poll()` 해서 바뀐 값을 그린다.

    s = Session()
    s.login("203.0.113.5:7979", "alice_1", "비밀번호는 8자 이상")     # 입력 검사 -> 연결 시작
    s.poll()                                                         # 이벤트를 반영한다. 화면이 바뀔 값이 있으면 True
    s.state, s.message, s.user_id, s.latency_ms ...

state:
    offline       로그인 화면. message 에 직전 실패의 이유나 안내가 있을 수 있다
    connecting    첫 접속과 로그인 중
    online        로그인함
    reconnecting  로그인한 뒤 연결이 끊겨서 자동으로 다시 접속하는 중 (retry_remaining 초 뒤 시도)
"""
import math
import queue
import time

import os

from .connection import Connection
from .lobby import Lobby
from .messages import describe
from .settings import (ClientConfig, ServerSettings, SettingsError, config_dir, config_path, load_config, normalize_pins, parse_address,
                       save_config)
from .validation import check_id, check_password

OFFLINE, CONNECTING, ONLINE, RECONNECTING = "offline", "connecting", "online", "reconnecting"
RECONNECTED_NOTICE_SECONDS = 6.0


class Session:
    def __init__(self, config=None, path=None, connection_factory=Connection, clock=time.monotonic):
        self._path = path
        self.config = config if config is not None else load_config(path)
        self._factory = connection_factory
        self._clock = clock
        self._conn = None
        self._pending = None                            # 로그인을 시도 중인 (서버 설정, 아이디)
        self._retry_at = None
        self._countdown = None
        self._lobby_changed = False
        self._message_until = None                      # 이 시각이 지나면 안내 문구를 지운다 (다시 연결했다는 안내처럼 잠깐 보일 것)
        self.problems = list(self.config.problems)      # 설정 파일을 읽다가 무시한 것 (화면에 알린다)
        self.on_message = None                          # 서버 메시지를 따로 보고 싶을 때 f(msg) (로비가 먼저 처리한다)
        # 로비(대표 모델 업로드, 사설방, 경기, 리플레이). 리플레이는 설정 파일과 같은 폴더의 replays/ 에 저장한다
        replay_dir = os.path.join(os.path.dirname(path) if path else config_dir(), "replays")
        self.lobby = Lobby(send=self._send, pending=self._pending_outgoing, replay_dir=replay_dir, clock=clock)
        self.state = OFFLINE
        self.user_id = ""
        self.message = ""
        self.message_kind = ""                          # "" | "info" | "error"
        self.latency_ms = None
        self.created = False                            # 이번 로그인으로 계정이 새로 만들어졌다

    # ---------- 화면이 읽는 값 ----------

    @property
    def server(self):
        return self.config.server

    @property
    def last_id(self):
        return self.config.last_id

    @property
    def busy(self):
        return self.state in (CONNECTING, RECONNECTING)

    @property
    def retry_remaining(self):
        """다시 접속하기까지 남은 초 (올림). 기다리는 중이 아니면 0."""
        if self._retry_at is None:
            return 0
        return max(0, math.ceil(self._retry_at - self._clock()))

    # ---------- 화면이 부르는 것 ----------

    def login(self, address, user_id, password, fingerprint=""):
        """입력을 검사하고 접속을 시작한다. 검사에 실패하면 message 에 이유를 두고 False (네트워크를 쓰지 않는다)."""
        if self.state != OFFLINE:
            return False
        uid, err = check_id(user_id)
        if err is None:
            _, err = check_password(password)
        settings = None
        if err is None:
            try:
                settings = self._settings(address, fingerprint)
            except SettingsError as e:
                err = str(e)
        if err is not None:
            self._set(OFFLINE, err, "error")
            return False
        self._pending = (settings, uid)
        self._conn = self._factory(settings)
        self._set(CONNECTING, "", "")
        self.created = False
        self._conn.start(uid, password)
        return True

    def logout(self):
        """연결을 끊고 로그인 화면으로 돌아간다."""
        if self._conn is not None:
            self._conn.stop()
            self._conn = None
        self.lobby.disconnected()
        self.lobby.reset()
        self._retry_at = None
        self.latency_ms = None
        self.user_id = ""
        self.created = False
        self._set(OFFLINE, "", "")

    def poll(self):
        """연결 이벤트를 모두 반영한다. 화면이 바꿔 그릴 값이 있으면 True."""
        changed = False
        conn = self._conn
        if conn is not None:
            while True:
                try:
                    ev = conn.events.get_nowait()
                except queue.Empty:
                    break
                changed |= self._apply(ev)
        if self._message_until is not None and self._clock() >= self._message_until:
            self._message_until = None
            self.message, self.message_kind = "", ""
            changed = True
        if self.lobby.poll():
            changed = True
            self._lobby_changed = True
        countdown = self.retry_remaining if self._retry_at is not None else None
        if countdown != self._countdown:
            self._countdown = countdown
            changed = True
        return changed

    def clear_message(self):
        """화면의 안내 문구를 지운다 (사용자가 닫았을 때)."""
        self._message_until = None
        self.message, self.message_kind = "", ""

    def take_lobby_changed(self):
        """poll() 이후 로비의 값이 바뀌었는가 (읽으면 지운다). 화면이 로비 목록처럼 다시 만들기 비싼 것만 골라서 갱신하는 데 쓴다."""
        changed, self._lobby_changed = self._lobby_changed, False
        return changed

    # ---------- 안쪽 ----------

    def _settings(self, address, fingerprint):
        if not (isinstance(address, str) and address.strip()) and self.server.host:
            host, port = self.server.host, self.server.port     # 주소를 입력하지 않으면 저장된(화면에 보이지 않는) 서버로 접속한다
        else:
            host, port = parse_address(address)
        fp = self.server.fingerprint
        if isinstance(fingerprint, str) and fingerprint.strip():
            fp = normalize_pins(fingerprint)
        return ServerSettings(host=host, port=port, fingerprint=fp, tls=self.server.tls)

    def _set(self, state, message, kind, ttl=None):
        self.state, self.message, self.message_kind = state, message, kind
        self._message_until = None if ttl is None else self._clock() + ttl

    def _send(self, msg):
        """로비가 서버로 메시지를 보낸다. 로그인한 연결이 없으면 버리고 False."""
        return self._conn is not None and self.state == ONLINE and bool(self._conn.send(msg))

    def _pending_outgoing(self):
        return getattr(self._conn, "pending_outgoing", 0) if self._conn is not None else 0

    def _finish_connection(self):
        self._conn = None
        self._retry_at = None
        self.latency_ms = None
        self.lobby.disconnected()

    def _apply(self, ev):
        k = ev.kind
        if k == "connecting":
            if ev.get("reconnect"):
                self._set(RECONNECTING, "서버에 다시 접속하는 중입니다…", "info")
                self._retry_at = None
            return True
        if k == "login_ok":
            self._retry_at = None
            self.user_id = ev.get("id", "")
            self.created = bool(ev.get("created"))
            if ev.get("reconnected"):
                self._set(ONLINE, "서버에 다시 연결했습니다", "info", ttl=RECONNECTED_NOTICE_SECONDS)
            else:
                msg = f"새 계정이 만들어졌습니다 (아이디 {self.user_id}). 비밀번호를 잊으면 복구할 수 없으니 기억해 두세요" if self.created else ""
                self._set(ONLINE, msg, "info" if msg else "")
                self._remember(self.user_id)
            self.lobby.connected(reconnected=bool(ev.get("reconnected")))      # 상태가 ONLINE 이 된 뒤여야 요청을 보낼 수 있다
            return True
        if k == "pong":
            ms = round(ev.get("latency", 0.0) * 1000)
            if ms != self.latency_ms:
                self.latency_ms = ms
                return True
            return False
        if k == "lost":
            self.latency_ms = None
            self.lobby.disconnected(ev.get("code") or "connection_closed")      # 서버는 연결이 끊긴 사람을 방에서 빼고 업로드를 버린다
            self._retry_at = self._clock() + ev.get("retry_in", 0.0)
            # 화면의 상태 줄이 "연결이 끊겼습니다 · N초 뒤 다시 접속합니다"를 따로 보여 주므로, 여기에는 이유만 적는다
            self._set(RECONNECTING, describe(ev.get("code"), ev.get("data"), ev.get("message")), "error")
            return True
        if k == "failed":
            self._finish_connection()
            reason = describe(ev.get("code"), ev.get("data"), ev.get("message"))
            if ev.get("phase") == "online":
                reason += "\n다시 로그인해 주세요"
            self.user_id = ""
            self._set(OFFLINE, reason, "error")
            return True
        if k == "kicked":
            self._finish_connection()
            self.user_id = ""
            self._set(OFFLINE, "같은 아이디로 다른 곳에서 로그인해서 이 연결이 끊겼습니다. 다시 접속하려면 로그인하세요", "error")
            return True
        if k == "closed":
            self._finish_connection()
            return False
        if k == "message":
            msg = ev.get("msg")
            if isinstance(msg, dict):
                self.lobby.handle(msg)
                if self.on_message is not None:
                    self.on_message(msg)
            return False                        # 로비가 바뀐 것은 poll() 이 lobby.poll() 로 알린다
        return False

    def _remember(self, user_id):
        """로그인에 성공한 서버 설정과 아이디를 저장한다 (비밀번호는 저장하지 않는다)."""
        settings, _ = self._pending
        self.config = ClientConfig(server=settings, last_id=user_id, problems=())
        try:
            save_config(self.config, self._path)
        except OSError as e:
            self.problems.append(f"설정을 저장하지 못했습니다: {type(e).__name__}")
