"""머신무스메 서버 - 연결/로그인 규칙 (소켓과 시계에 의존하지 않는 코어).

프로토콜의 기준 문서는 docs/PROTOCOL.md 이다. 메시지/에러 코드의 의미는 그쪽을 본다.

이 모듈은 소켓을 모른다. 일어난 일(연결, 메시지, 끊김, 시간 경과)을 메서드로 알려 주면,
해야 할 일(Send / Close / LoginJob)의 목록을 돌려준다. 시간은 항상 now 인자(단조 증가하는 초)로 받는다.
그래서 시간을 건너뛰며 타임아웃 규칙을 테스트할 수 있다. (chess-server 의 Lobby 와 같은 구조)

로그인은 느린 해시(scrypt) 때문에 두 단계다:
    on_message(login) -> [LoginJob]   서버 껍데기가 이 작업을 스레드에서 돌린다
    finish_login(job, result)         결과를 알려 주면 login_ok / error 를 돌려준다
Hub 의 모든 메서드는 한 스레드(이벤트 루프)에서만 부른다.
"""
import base64
import collections
import math
import os
import sys
from dataclasses import dataclass
from typing import Any, NamedTuple, Optional

# 저장소 루트를 import 경로에 넣는다: common 패키지(서버와 클라이언트가 같이 쓰는 wire.py)를 쓰려고.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import accounts as accounts_mod  # noqa: E402
from actions import Close, DeleteModelJob, LoginJob, MatchJob, ReadModelJob, RecordJob, Send, UploadJob  # noqa: E402,F401  (재노출: 시험과 껍데기가 hub 에서 가져다 쓴다)
from common import wire  # noqa: E402
from lobby import Lobby  # noqa: E402
from updates import UpdateReadError  # noqa: E402

NEW, LOGGING_IN, READY = "new", "logging_in", "ready"


@dataclass(frozen=True)
class Config:
    login_timeout: float = 10.0      # 연결 후(또는 로그인 실패 후) 이 시간 안에 로그인해야 한다
    idle_timeout: float = 45.0       # 로그인한 뒤 이 시간 동안 아무 메시지가 없으면 닫는다
    ping_interval: float = 15.0      # 클라이언트에게 알려 주는 권장 ping 간격
    max_frame: int = wire.MAX_FRAME
    max_conns: int = 64              # 동시 연결 수
    max_conns_per_addr: int = 8      # 같은 IP 에서의 동시 연결 수
    max_errors: int = 10             # 한 연결에서 에러 응답이 이만큼 쌓이면 끊는다
    fail_limit: int = 5              # 같은 IP 에서 fail_window 초 안에 비밀번호를 이만큼 틀리면
    fail_window: float = 600.0
    block_time: float = 600.0        # block_time 초 동안 그 IP 의 로그인을 막는다
    create_limit: int = 10           # 같은 IP 가 create_window 초 안에 만들 수 있는 새 계정 수
    create_window: float = 86400.0
    max_accounts: int = 200          # 서버 전체 계정 수 상한
    allow_register: bool = True      # False 면 없는 아이디를 만들지 않는다(register_limited). machine_server.py 는 --open-register 를 줄 때만 True 로 한다
    login_job_timeout: float = 30.0  # 로그인 작업(해시 계산)이 이만큼 안 끝나면 연결을 닫는다 (안전장치)
    # 대표 모델 업로드 (메모리: max_uploads x max_bundle_bytes. 로비 서비스의 메모리 한도(2GB) 안에 들어와야 한다)
    max_bundle_bytes: int = 16 * 1024 * 1024   # sdk.bundle.MAX_BUNDLE_BYTES 와 같다
    max_total_model_bytes: int = 4 * 1024 ** 3  # 서버 전체에 저장하는 대표 모델의 합. 계정 200개 x 3칸 x 16MiB 의 최악(9.4GiB)을 디스크(여유 41GB) 안으로 묶는다
    chunk_size: int = 32 * 1024                # 청크의 최대 크기(바이트). base64 로 약 43KiB 라서 프레임 한도(64KiB) 안이다
    max_uploads: int = 4                       # 동시에 받는 업로드 수
    upload_timeout: float = 120.0              # 업로드를 시작해서 끝낼 때까지의 한도
    # 사설 방과 경기
    max_rooms: int = 32
    room_max_members: int = 16
    room_idle: float = 1800.0                  # 열려 있는 방에 이 시간 동안 아무 일이 없으면 닫는다
    max_running_matches: int = 4               # 서버 전체에서 동시에 진행하는 경기 수 (워커의 동시 실행은 따로 2)
    max_matches_kept: int = 20                 # 보관하는 경기 기록(리플레이) 수
    match_ttl: float = 3600.0                  # 경기 기록을 보관하는 시간
    max_replay_bytes: int = 16 * 1024 * 1024   # 이보다 큰 리플레이는 보관하지 않고 실패로 처리한다
    # 클라이언트 업데이트 파일 제공 (로그인 전에도 받는다. 런처는 로그인 정보가 없다)
    update_session: float = 120.0              # 로그인하지 않은 연결이 업데이트를 받는 동안 로그인 제한 시간을 늘려 주는, 연결 후 최대 시간
    update_bytes_per_conn: int = 128 * 1024 * 1024  # 한 연결이 받을 수 있는 업데이트 바이트의 합 (낯선 사람이 대역폭을 쓰지 못하게)
    max_match_bundle_bytes: int = 32 * 1024 * 1024  # 한 경기에 들어가는 모델 크기의 합 (경기마다 메모리에 올리므로 x max_running_matches x 2 가 로비의 메모리 안이어야 한다)
    max_lanes: int = 16                        # 방 옵션 lanes(한 경기의 유닛 수: 사람 모델 + 봇)의 상한. 규칙은 32까지 허락하지만 서버 PC(2코어)에서 한 판이 한도 안에 끝나게 줄였다
    # 훈련 랭킹
    record_limit: int = 10                     # 훈련 랭킹 기록을 한 사용자가 record_window 초 안에 올릴 수 있는 횟수 (클라이언트는 한 번 누를 때 날씨마다 하나씩 최대 3개)
    record_window: float = 60.0


# 에러 코드 -> (연결을 닫는가, 한글 설명). docs/PROTOCOL.md 의 표와 같아야 한다 (test_hub 가 대조한다).
ERRORS = {
    "bad_frame": (True, "메시지 길이가 올바르지 않습니다."),
    "bad_json": (True, "메시지가 올바른 JSON 객체가 아닙니다."),
    "bad_message": (False, "메시지 형식이 올바르지 않습니다."),
    "unsupported_version": (True, "지원하지 않는 프로토콜 버전입니다."),
    "unknown_type": (False, "알 수 없는 메시지 종류입니다."),
    "not_logged_in": (False, "먼저 로그인해야 합니다."),
    "already_logged_in": (False, "이미 로그인했습니다."),
    "busy": (False, "이전 로그인 요청을 처리하는 중입니다."),
    "invalid_id": (False, "아이디는 영문 소문자·숫자·_ 로 3~16자여야 합니다."),
    "invalid_password": (False, "비밀번호는 8~64자여야 하고 제어 문자를 쓸 수 없습니다."),
    "wrong_password": (False, "비밀번호가 틀렸습니다."),
    "too_many_failures": (True, "로그인 실패가 너무 많아 잠시 막혔습니다."),
    "register_limited": (False, "지금은 새 계정을 만들 수 없습니다."),
    "server_busy": (True, "서버에 접속자가 너무 많습니다."),
    "too_many_errors": (True, "잘못된 요청이 너무 많아 연결을 닫습니다."),
    "login_timeout": (True, "로그인 제한 시간이 지났습니다."),
    "idle_timeout": (True, "오랫동안 메시지가 없어 연결을 닫습니다."),
    "internal_error": (True, "서버 내부 오류입니다."),
    # ---- 대표 모델 ----
    "bad_slot": (False, "대표 모델 칸은 1~3 이어야 합니다."),
    "upload_in_progress": (False, "이미 업로드 중입니다."),
    "invalid_size": (False, "번들 크기가 올바르지 않습니다."),
    "storage_full": (False, "서버의 대표 모델 저장 공간이 부족합니다."),
    "uploads_busy": (False, "지금은 업로드를 받을 수 없습니다. 잠시 뒤에 다시 시도하세요."),
    "no_upload": (False, "진행 중인 업로드가 없습니다."),
    "bad_chunk": (False, "업로드 데이터가 올바르지 않아 업로드를 취소했습니다."),
    "checksum_mismatch": (False, "받은 데이터의 SHA-256 이 선언한 값과 다릅니다. 업로드를 취소했습니다."),
    "upload_timeout": (False, "업로드가 너무 오래 걸려 취소했습니다."),
    "worker_unavailable": (False, "경기 워커에 연결할 수 없습니다. 잠시 뒤에 다시 시도하세요."),
    "worker_failed": (False, "경기 워커가 작업을 처리하지 못했습니다."),
    # ---- 사설 방, 경기 ----
    "already_in_room": (False, "이미 방에 들어가 있습니다."),
    "not_in_room": (False, "방에 들어가 있지 않습니다."),
    "no_such_room": (False, "그런 방이 없습니다."),
    "room_full": (False, "방이 가득 찼습니다."),
    "room_running": (False, "경기가 진행 중인 방입니다."),
    "room_limit": (False, "지금은 방을 더 만들 수 없습니다."),
    "not_host": (False, "방장만 할 수 있습니다."),
    "empty_lineup": (False, "출전하는 모델이 하나도 없어 시작할 수 없습니다."),
    "too_many_units": (False, "출전 유닛(모델과 봇)이 라인 수보다 많습니다."),
    "models_too_large": (False, "참가자들의 모델 크기를 합친 것이 한도를 넘어 시작할 수 없습니다."),
    "bad_room_options": (False, "방 옵션이 올바르지 않습니다."),
    "bad_room_kind": (False, "방 종류가 올바르지 않습니다. 서버에는 사설방만 있습니다."),
    "bad_lanes": (False, "라인 수가 올바르지 않습니다."),
    "bad_open": (False, "open 은 참/거짓이어야 합니다."),
    "options_locked": (False, "방 옵션은 방을 만든 뒤에 바꿀 수 없습니다. 새 방을 만드세요."),
    "room_not_open": (False, "열려 있지 않은 방입니다."),
    "bad_models_per_player": (False, "개인당 출전 가능 모델 수가 올바르지 않습니다."),
    "bad_bots": (False, "봇 목록이 올바르지 않습니다."),
    "unknown_bot": (False, "없는 봇입니다."),
    "too_many_models": (False, "이 방에서 낼 수 있는 모델 수를 넘었습니다."),
    "duplicate_entry": (False, "같은 칸의 모델을 두 번 낼 수 없습니다."),
    "no_model_in_slot": (False, "그 칸에 대표 모델이 없습니다."),
    "too_many_matches": (False, "지금 진행 중인 경기가 너무 많습니다. 잠시 뒤에 다시 시도하세요."),
    "no_such_match": (False, "그런 경기 기록이 없습니다."),
    "bad_range": (False, "리플레이(또는 업데이트 파일)의 요청 구간이 올바르지 않습니다."),
    # ---- 훈련 랭킹 ----
    "bad_weather": (False, "알 수 없는 날씨입니다."),
    "bad_record": (False, "기록의 모양이 올바르지 않습니다."),
    "record_conditions": (False, "공식 조건(트랙 길이와 제한 시간이 경기의 기본값)이 아닌 판의 기록은 받지 않습니다."),
    "record_limited": (False, "기록을 너무 자주 올렸습니다. 잠시 뒤에 다시 시도하세요."),
    # ---- 클라이언트 업데이트 (로그인 전에도 받는다) ----
    "no_update": (False, "이 서버는 지금 업데이트 파일을 제공하지 않습니다."),
    "no_such_file": (False, "그런 업데이트 파일이 없습니다."),
    "update_limit": (False, "이 연결로 받을 수 있는 업데이트 용량을 넘었습니다. 다시 접속하세요."),
}


class AddrLimiter:
    """IP 별 제한: 비밀번호 실패(무차별 대입 방지)와 새 계정 생성 속도."""

    def __init__(self, cfg):
        self._cfg = cfg
        self._fails = {}      # addr -> [실패 시각]
        self._blocked = {}    # addr -> 막힘이 풀리는 시각
        self._creates = {}    # addr -> [계정 생성 시각]

    def blocked_for(self, addr, now):
        """막혀 있으면 남은 초, 아니면 0."""
        until = self._blocked.get(addr)
        if until is None:
            return 0.0
        if now >= until:
            del self._blocked[addr]
            return 0.0
        return until - now

    def record_failure(self, addr, now):
        recent = [t for t in self._fails.get(addr, []) if now - t < self._cfg.fail_window]
        recent.append(now)
        if len(recent) >= self._cfg.fail_limit:
            self._blocked[addr] = now + self._cfg.block_time
            self._fails.pop(addr, None)  # 막힘이 풀리면 처음부터 다시 센다
        else:
            self._fails[addr] = recent

    def can_create(self, addr, now):
        recent = [t for t in self._creates.get(addr, []) if now - t < self._cfg.create_window]
        return len(recent) < self._cfg.create_limit

    def record_create(self, addr, now):
        recent = [t for t in self._creates.get(addr, []) if now - t < self._cfg.create_window]
        recent.append(now)
        self._creates[addr] = recent

    def prune(self, now):
        """지난 기록을 버려 장부가 끝없이 자라지 않게 한다."""
        for addr in list(self._fails):
            kept = [t for t in self._fails[addr] if now - t < self._cfg.fail_window]
            if kept:
                self._fails[addr] = kept
            else:
                del self._fails[addr]
        for addr in list(self._creates):
            kept = [t for t in self._creates[addr] if now - t < self._cfg.create_window]
            if kept:
                self._creates[addr] = kept
            else:
                del self._creates[addr]
        for addr in list(self._blocked):
            if now >= self._blocked[addr]:
                del self._blocked[addr]

    def size(self):
        return len(self._fails) + len(self._blocked) + len(self._creates)


class _Conn:
    __slots__ = ("id", "addr", "state", "user_id", "last_activity", "login_deadline", "job_started", "errors", "connected", "update_bytes")

    def __init__(self, conn_id, addr, now, login_timeout):
        self.id = conn_id
        self.addr = addr
        self.state = NEW
        self.user_id = None
        self.last_activity = now
        self.login_deadline = now + login_timeout
        self.job_started = 0.0
        self.errors = 0
        self.connected = now
        self.update_bytes = 0


def _valid_rid(value):
    if type(value) is int:  # bool 은 제외
        return abs(value) <= 2 ** 53
    return type(value) is str and len(value) <= 64


def error_msg(code, rid=None, message=None, **extra):
    msg = {"type": "error", "code": code, "message": message or ERRORS[code][1]}
    msg.update(extra)
    if rid is not None:
        msg["rid"] = rid
    return msg


class Hub:
    def __init__(self, accounts, config=None, models=None, updates=None, code_updates=None, **lobby_kwargs):
        """models 가 있으면 로비 기능(대표 모델, 사설 방, 경기)이 켜진다. 없으면 로그인과 ping 만 한다.
        updates(updates.UpdateStore)가 있으면 로그인 전에도 클라이언트 업데이트 파일을 내준다(update_info, update_get).
        code_updates 는 같은 것의 런처 코드 채널이다(`channel: "code"`, 없으면 그 채널은 available:false)."""
        self.accounts = accounts
        self.updates = updates
        self.code_updates = code_updates
        self.cfg = config or Config()
        self.limiter = AddrLimiter(self.cfg)
        self._conns = {}    # conn_id -> _Conn
        self._online = {}   # user_id -> conn_id (로그인 완료된 연결)
        self._pending = []  # _drop 이 만든, 다른 사람에게 알릴 일 (공개 메서드가 돌려줄 때 덧붙인다)
        self._now = 0.0     # 마지막으로 알게 된 시각 (disconnect 처럼 now 를 못 받는 곳에서 쓴다)
        self.lobby = Lobby(self.cfg, models, self._lobby_err, self._online.get, **lobby_kwargs) if models is not None else None

    # ---- 바깥에서 부르는 메서드 -------------------------------------------------

    def connect(self, conn_id, addr, now):
        self._now = now
        if conn_id in self._conns:
            raise ValueError(f"이미 있는 연결 번호: {conn_id}")
        same_addr = sum(1 for c in self._conns.values() if c.addr == addr)
        if same_addr >= self.cfg.max_conns_per_addr:
            return [Send(conn_id, error_msg("server_busy")), Close(conn_id)]
        actions = []
        if len(self._conns) >= self.cfg.max_conns:
            victim = self._waiting_to_drop(addr)
            if victim is None:
                return [Send(conn_id, error_msg("server_busy")), Close(conn_id)]
            actions = [Send(victim, error_msg("server_busy")), Close(victim)]
            self._drop(victim)
        self._conns[conn_id] = _Conn(conn_id, addr, now, self.cfg.login_timeout)
        return self._flush(actions + [Send(conn_id, {
            "type": "hello",
            "v": wire.PROTOCOL_VERSION,
            "max_frame": self.cfg.max_frame,
            "login_timeout": self.cfg.login_timeout,
            "idle_timeout": self.cfg.idle_timeout,
            "ping_interval": self.cfg.ping_interval,
        })])

    def _waiting_to_drop(self, addr):
        """자리가 다 찼을 때 addr 의 새 연결에게 내줄 로그인 전 연결의 번호(없으면 None). 로그인 전 연결을 addr 보다 많이 쥔 주소 가운데
        가장 많이 쥔 곳의 가장 오래된 것이다. 로그인한 연결은 건드리지 않는다. 몇 개의 주소가 로그인하지 않고 자리를 모두 붙잡지 못하게 한다."""
        waiting = [c for c in self._conns.values() if c.state == NEW]  # 연결한 순서
        held = collections.Counter(c.addr for c in waiting)
        if not held:
            return None
        top_addr, top = held.most_common(1)[0]
        if top <= held[addr]:
            return None
        return next(c.id for c in waiting if c.addr == top_addr)

    def disconnect(self, conn_id):
        """상대가 끊었거나 우리가 닫은 연결을 정리한다. 이미 잊은 연결이면 아무 일도 없다.
        그 사람이 방에 있었다면 남은 사람에게 알릴 액션을 돌려준다."""
        self._drop(conn_id)
        return self._flush([])

    def protocol_error(self, conn_id, code):
        """프레임/JSON 규칙 위반(bad_frame, bad_json). 껍데기가 wire.FrameError 를 받았을 때 부른다."""
        conn = self._conns.get(conn_id)
        return self._flush(self._err(conn, code) if conn else [])

    def on_message(self, conn_id, msg, now):
        self._now = now
        return self._flush(self._on_message(conn_id, msg, now))

    def _on_message(self, conn_id, msg, now):
        conn = self._conns.get(conn_id)
        if conn is None:  # 이미 닫은 연결에서 늦게 온 메시지
            return []
        conn.last_activity = now

        rid = None
        if "rid" in msg:
            if not _valid_rid(msg["rid"]):
                return self._err(conn, "bad_message", message="rid 는 정수 또는 64자 이하 문자열이어야 합니다.")
            rid = msg["rid"]

        mtype = msg.get("type")
        if not isinstance(mtype, str):
            return self._err(conn, "bad_message", rid, message="type 이 문자열이 아닙니다.")
        if mtype == "ping":
            pong = {"type": "pong"}
            if rid is not None:
                pong["rid"] = rid
            return [Send(conn_id, pong)]
        if mtype == "login":
            return self._on_login(conn, msg, rid, now)
        if mtype in ("update_info", "update_get"):  # 런처는 로그인 정보가 없어서 로그인 전에도 받는다
            return self._on_update(conn, mtype, msg, rid, now)
        if conn.state != READY:
            return self._err(conn, "not_logged_in", rid)
        if self.lobby is not None:
            handled = self.lobby.handle(conn.id, conn.user_id, mtype, msg, rid, now)
            if handled is not None:
                return handled
        return self._err(conn, "unknown_type", rid)

    def _on_update(self, conn, mtype, msg, rid, now):
        """업데이트 파일 제공. update_info: 새 버전 정보(없으면 available:false). update_get: 파일(또는 "manifest")의 구간.
        로그인 전 연결은 받는 동안 로그인 제한 시간을 늘려 주되, 연결 후 update_session 초까지만이다.
        선택 필드 `channel`("client" 기본, "code")이 저장소를 고른다. 기본 채널의 응답에는 `channel` 을 더하지 않는다(옛 런처와 똑같다)."""
        if conn.state == NEW and now - conn.connected < self.cfg.update_session:
            conn.login_deadline = max(conn.login_deadline, now + self.cfg.login_timeout)
        channel = msg.get("channel", "client")
        if channel not in ("client", "code") or not isinstance(channel, str):
            return self._err(conn, "bad_message", rid, "channel 은 'client' 또는 'code' 여야 합니다.")
        store = self.updates if channel == "client" else self.code_updates
        echo = {} if channel == "client" else {"channel": channel}
        if mtype == "update_info":
            info = store.info() if store is not None else {"available": False}
            return [Send(conn.id, {"type": "update_info", **info, **echo, **({"rid": rid} if rid is not None else {}), "chunk_size": self.cfg.chunk_size})]
        if store is None:
            return self._err(conn, "no_update", rid)
        name, offset, length = msg.get("name"), msg.get("offset", 0), msg.get("length", self.cfg.chunk_size)
        if not isinstance(name, str) or type(offset) is not int or type(length) is not int or offset < 0 or not (1 <= length <= self.cfg.chunk_size):
            return self._err(conn, "bad_message", rid, "name(문자열), offset(0 이상 정수), length(1~%d 정수)가 필요합니다." % self.cfg.chunk_size)
        try:
            data, total = store.read(name, offset, length)
        except UpdateReadError as e:
            extra = {"total": e.total} if e.total is not None else {}
            return self._err(conn, e.code, rid, **extra)
        if conn.update_bytes + len(data) > self.cfg.update_bytes_per_conn:
            return self._err(conn, "update_limit", rid)
        conn.update_bytes += len(data)
        reply = {"type": "update_chunk", **echo, "name": name, "offset": offset, "total": total, "eof": offset + len(data) >= total,
                 "data": base64.b64encode(data).decode("ascii")}
        if rid is not None:
            reply["rid"] = rid
        return [Send(conn.id, reply)]

    def finish_upload(self, job, outcome, now):
        """UploadJob 의 결과를 알려 준다 (actions.UploadJob 에 outcome 모양이 있다)."""
        self._now = now
        return self._flush(self.lobby.finish_upload(job, outcome, now) if self.lobby else [])

    def finish_delete(self, job, existed, now):
        self._now = now
        return self._flush(self.lobby.finish_delete(job, existed, now) if self.lobby else [])

    def finish_model_read(self, job, result, now):
        self._now = now
        return self._flush(self.lobby.finish_model_read(job, result, now) if self.lobby else [])

    def finish_record(self, job, result, now):
        self._now = now
        return self._flush(self.lobby.finish_record(job, result, now) if self.lobby else [])

    def finish_match(self, job, outcome, now):
        """MatchJob 의 결과를 알려 준다 (actions.MatchJob 에 outcome 모양이 있다)."""
        self._now = now
        return self._flush(self.lobby.finish_match(job, outcome, now) if self.lobby else [])

    def finish_login(self, job, result, now):
        self._now = now
        return self._flush(self._finish_login(job, result, now))

    def _finish_login(self, job, result, now):
        """LoginJob 의 결과(accounts.AuthResult)를 알려 준다."""
        # 연결이 그 사이 끊겼어도 기록은 남긴다. (해시 계산 중에 끊고 다시 시도해 실패 횟수를 피하는 우회 방지)
        if result.created:
            self.limiter.record_create(job.addr, now)
        if not result.ok and result.code == "wrong_password":
            self.limiter.record_failure(job.addr, now)

        conn = self._conns.get(job.conn_id)
        if conn is None or conn.state != LOGGING_IN:
            return []

        if result.ok:
            actions = []
            old_id = self._online.get(result.user_id)
            if old_id is not None and old_id != conn.id:
                # 같은 아이디가 이미 접속 중이면 새 연결이 이긴다. (끊긴 줄 모르는 옛 연결이 재접속을 막는 일을 피한다)
                actions += [Send(old_id, {"type": "kicked", "reason": "login_elsewhere"}), Close(old_id)]
                self._drop(old_id)
            conn.state = READY
            conn.user_id = result.user_id
            self._online[result.user_id] = conn.id
            ok = {"type": "login_ok", "v": wire.PROTOCOL_VERSION, "id": result.user_id, "created": result.created}
            if job.rid is not None:
                ok["rid"] = job.rid
            actions.append(Send(conn.id, ok))
            return actions

        conn.state = NEW
        conn.login_deadline = now + self.cfg.login_timeout  # 틀린 뒤에 다시 칠 시간을 준다
        if result.code == "wrong_password":
            retry = self.limiter.blocked_for(job.addr, now)
            if retry > 0:
                return self._err(conn, "too_many_failures", job.rid, retry_after=math.ceil(retry))
            return self._err(conn, "wrong_password", job.rid)
        if result.code == "register_limited":
            return self._err(conn, "register_limited", job.rid)
        return self._err(conn, "internal_error", job.rid)

    def tick(self, now):
        self._now = now
        return self._flush(self._tick(now))

    def _tick(self, now):
        """시간이 흘렀을 때 부른다(1초마다 정도). 로그인/유휴 시간 초과 연결을 닫고 오래된 기록을 정리한다."""
        actions = []
        for conn in list(self._conns.values()):
            if conn.state == NEW and now >= conn.login_deadline:
                code = "login_timeout"
            elif conn.state == READY and now - conn.last_activity > self.cfg.idle_timeout:
                code = "idle_timeout"
            elif conn.state == LOGGING_IN and now - conn.job_started > self.cfg.login_job_timeout:
                code = "internal_error"
            else:
                continue
            actions += [Send(conn.id, error_msg(code)), Close(conn.id)]
            self._drop(conn.id)
        self.limiter.prune(now)
        if self.lobby is not None:
            actions += self.lobby.tick(now)
        return actions

    # ---- 안쪽 -----------------------------------------------------------------

    def _on_login(self, conn, msg, rid, now):
        if conn.state == READY:
            return self._err(conn, "already_logged_in", rid)
        if conn.state == LOGGING_IN:
            return self._err(conn, "busy", rid)

        version = msg.get("v")
        if type(version) is not int:
            return self._err(conn, "bad_message", rid, message="v(프로토콜 버전)는 정수여야 합니다.")
        if version != wire.PROTOCOL_VERSION:
            return self._err(conn, "unsupported_version", rid, supported=[wire.PROTOCOL_VERSION])

        retry = self.limiter.blocked_for(conn.addr, now)
        if retry > 0:
            return self._err(conn, "too_many_failures", rid, retry_after=math.ceil(retry))

        user_id = accounts_mod.normalize_id(msg.get("id"))
        if user_id is None:
            return self._err(conn, "invalid_id", rid)
        password = accounts_mod.normalize_password(msg.get("password"))
        if password is None:
            return self._err(conn, "invalid_password", rid)

        allow_create = (self.cfg.allow_register and self.limiter.can_create(conn.addr, now)
                        and self.accounts.count() < self.cfg.max_accounts)
        conn.state = LOGGING_IN
        conn.job_started = now
        return [LoginJob(conn.id, conn.addr, user_id, password, allow_create, rid)]

    def _err(self, conn, code, rid=None, message=None, **extra):
        """에러 응답을 만든다. 치명적인 에러이거나 한 연결의 에러가 너무 쌓이면 연결도 닫는다."""
        conn.errors += 1
        actions = [Send(conn.id, error_msg(code, rid, message, **extra))]
        fatal = ERRORS[code][0]
        if not fatal and conn.errors >= self.cfg.max_errors:
            actions.append(Send(conn.id, error_msg("too_many_errors")))
            fatal = True
        if fatal:
            actions.append(Close(conn.id))
            self._drop(conn.id)
        return actions

    def _drop(self, conn_id):
        conn = self._conns.pop(conn_id, None)
        if conn is None:
            return
        current = conn.user_id is not None and self._online.get(conn.user_id) == conn_id
        if current:
            del self._online[conn.user_id]
        if self.lobby is not None:
            # 방에 있던 사람이 사라지면 남은 사람에게 알린다. 그 알림은 공개 메서드가 돌려줄 때 덧붙는다.
            self._pending += self.lobby.conn_gone(conn_id, conn.user_id if current else None, self._now)

    def _flush(self, actions):
        if self._pending:
            actions, self._pending = actions + self._pending, []
        return actions

    def _lobby_err(self, conn_id, code, rid=None, message=None, **extra):
        conn = self._conns.get(conn_id)
        return self._err(conn, code, rid, message, **extra) if conn is not None else []

    # ---- 점검/진단 --------------------------------------------------------------

    def conn_count(self):
        return len(self._conns)

    def online_users(self):
        return sorted(self._online)

    def check_invariants(self):
        """장부가 서로 어긋나지 않았는지 검사한다(테스트용). 어긋나면 AssertionError."""
        for uid, cid in self._online.items():
            conn = self._conns.get(cid)
            assert conn is not None, f"{uid} 의 연결 {cid} 이 장부에 없음"
            assert conn.state == READY and conn.user_id == uid, f"{uid} 의 연결 상태가 어긋남"
        for conn in self._conns.values():
            if conn.state == READY:
                assert conn.user_id is not None and self._online.get(conn.user_id) == conn.id, f"연결 {conn.id} 가 online 에 없음"
            else:
                assert conn.user_id is None, f"로그인 전 연결 {conn.id} 에 user_id 가 있음"
        assert len(self._online) == sum(1 for c in self._conns.values() if c.state == READY)
        if self.lobby is not None:
            self.lobby.check_invariants(set(self._online), set(self._conns))
