"""로비 기능: 대표 모델 업로드, 사설 방, 경기, 리플레이 전송. 소켓, 시계, 디스크를 모르는 순수 코어다.

Hub 가 로그인한 사용자의 메시지를 여기로 넘긴다(handle). 느린 일(워커 호출, 디스크)은 직접 하지 않고 작업(actions.py)을 돌려주면
껍데기가 하고 결과를 finish_* 로 알려 준다. 시간은 항상 now 인자(단조 증가하는 초)로 받는다.
프로토콜의 기준 문서는 docs/PROTOCOL.md ("대표 모델", "사설 방", "경기와 리플레이").

설계:
- 대표 모델: 사용자마다 **칸 1~3**. 번들을 청크(JSON 안의 base64)로 받아 크기와 SHA-256 을 확인하고, 워커가 검증한 것만 그 칸에 저장한다
  (같은 칸에 다시 올리면 그 칸만 덮어쓴다). 내 대표 모델은 `model_get` 으로 구간마다 되받을 수 있다. 메모리는 동시 업로드 수(max_uploads) x 번들 최대 크기로, 디스크는 전체 용량 상한으로 제한된다.
- 사설 방: 방장이 만들고 6자리 코드로 입장한다(**열린 방**만 입장할 수 있고, 열린 방은 목록으로도 볼 수 있다). 서버에는 사설방만 있다
  (훈련장은 클라이언트가 로컬에서 한다: C-9). 방 옵션(종류, 개인당 출전 가능 모델 수, 라인 수, 봇, 열기)은 **만들 때 한 번 정하고 바꿀 수 없다**
  (C-10). 경기 설정(날씨, 시간, 트랙 길이)은 방장이 바꿀 수 있다. 참가자는 자기 칸 중에서 낼 모델을 고른다(출전 목록). **같은 모델도 여러 번 낼 수 있다**
  (사용자 결정, C-32: 같은 칸을 두 번 내는 것만 안 된다). 방장만 시작할 수 있다. 경기는 워커가 계산한다.
  라인 번호는 출전 목록의 순서(방에 들어온 순서, 그 안에서는 칸 순서)이고 봇이 그 뒤에 온다. 방과 경기 기록은 메모리에만 있다.
- 방 규칙의 진짜 검사는 sim.rules 가 한다(워커가 run_room_race 로). 로비는 numpy/mujoco 가 없는 환경이라 sim 을 불러오지 못하므로 같은 규칙을
  **미리** 검사해서 이유를 바로 알려 준다. sim 과 어긋나면 안 되는 값(날씨, 봇 목록, 칸 수)은 test_protocol_doc 가 sim 의 소스와 대조한다.
- 리플레이: 경기 기록은 참가자만 받을 수 있고, 구간 단위로 전송한다(프레임 한도 64KiB 때문에).
- 훈련 랭킹: 사용자가 훈련장에서 세운 날씨별 최고 기록을 받아(record_submit) 순위표를 낸다(ranking_get). 서버가 판을 다시 달리지는 않는다(records.py).
  records(RecordStore)가 없으면 이 두 메시지는 모르는 종류(unknown_type)다.
"""
import base64
import binascii
import hashlib
import math
import re
import secrets
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Optional

import records as recordsmod
from actions import DeleteModelJob, MatchJob, ReadModelJob, RecordJob, Send, UploadJob
from models import SLOTS

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 헷갈리는 I, O, 0, 1 을 뺀다
CODE_LENGTH = 6
_HEX64 = re.compile(r"[0-9a-f]{64}")

# sim 이 정한 값 중 로비가 알아야 하는 것. 소스(sim/arena.py 의 WEATHERS, sim/bots.py 의 BOTS, sim/rules.py 의 상수)와 같아야 하고,
# test_protocol_doc.py 가 대조한다. (sim 은 numpy/mujoco 가 필요해서 로비가 불러오지 못한다)
KNOWN_WEATHERS = ("clear", "dust", "rain")
KNOWN_BOTS = ("lurcher", "stander", "folder", "flailer", "limp")
ROOM_KINDS = ("private",)     # 서버가 만드는 방 종류. sim.rules 에는 "training"(훈련장)도 있지만 그것은 클라이언트가 로컬에서 한다
MODELS_PER_PLAYER = (1, 3)    # 개인당 출전 가능 모델 수의 범위
DEFAULT_LANES = 8             # 방 옵션 lanes 의 기본값 (서버가 허락하는 상한은 Config.max_lanes)

# 방장이 고를 수 있는 경기 설정. 값의 범위는 서버가 정한다 (경기 규칙의 진짜 상한은 sim 이 한 번 더 막는다). docs/PROTOCOL.md 의 표와 같아야 한다.
CONFIG_RANGES = {"duration": (5, 60), "track_length": (20, 500)}   # 초, 미터
CONFIG_KEYS = ("weather", *CONFIG_RANGES)
OPTION_KEYS = ("kind", "models_per_player", "lanes", "bots", "open")
DEFAULT_OPTIONS = {"kind": "private", "models_per_player": 1, "lanes": DEFAULT_LANES, "bots": [], "open": False}


@dataclass
class _Upload:
    slot: int
    size: int
    sha256: str
    started: float
    buf: bytearray = field(default_factory=bytearray)
    hasher: object = field(default_factory=hashlib.sha256)
    next_seq: int = 0
    validating: bool = False


@dataclass
class _Room:
    code: str
    host: str
    members: list
    config: dict
    options: dict
    entries: dict                # 사용자 -> 낼 칸 번호 목록(오름차순). 방 사람마다 있다
    created: float
    last_activity: float
    state: str = "open"          # open | running
    match_id: Optional[str] = None


@dataclass
class _Match:
    match_id: str
    room: str
    users: tuple
    ended: float                 # 단조 시각 (보관 기간 계산용)
    wall: float                  # 벽시계 시각 (사용자에게 보이는 값)
    summary: dict                # 사용자에게 보낸 match_result 본문
    winner: Optional[str]        # 1등 라인의 이름 (경기 목록에 보인다)
    replay: bytes


class Lobby:
    def __init__(self, cfg, models, err, conn_of, rng=None, new_match_id=None, new_seed=None, records=None):
        """cfg: hub.Config. models: ModelStore 처럼 has/info 가 있는 것(디스크를 건드리지 않는다).
        err(conn_id, code, rid, message, **extra) -> 액션 목록 (Hub 의 에러 응답). conn_of(user) -> 연결 번호 또는 None.
        records: RecordStore 처럼 ranking() 이 있는 것(순위표는 메모리에서 읽는다). 없으면 훈련 랭킹 메시지는 unknown_type 이다."""
        self.cfg = cfg
        self.models = models
        self.records = records
        self._record_times = {}         # 사용자 -> 최근에 record_submit 을 보낸 시각들 (record_limited 용)
        self._err = err
        self._conn_of = conn_of
        self._choice = rng or secrets.choice
        self._new_match_id = new_match_id or (lambda: secrets.token_hex(4))
        self._new_seed = new_seed or (lambda: secrets.randbelow(2 ** 31))
        self.uploads = {}               # conn_id -> _Upload
        self.rooms = {}                 # code -> _Room
        self.user_room = {}             # user -> code
        self.running = {}               # match_id -> MatchJob
        self.matches = OrderedDict()    # match_id -> _Match (오래된 것이 앞)
        self._handlers = {
            "model_upload_begin": self._upload_begin, "model_upload_chunk": self._upload_chunk,
            "model_upload_end": self._upload_end, "model_upload_cancel": self._upload_cancel,
            "model_info": self._model_info, "model_delete": self._model_delete, "model_get": self._model_get,
            "room_create": self._room_create, "room_join": self._room_join, "room_leave": self._room_leave,
            "room_set": self._room_set, "room_entry": self._room_entry, "room_start": self._room_start, "room_list": self._room_list,
            "match_list": self._match_list, "match_info": self._match_info, "replay_get": self._replay_get,
        }
        if records is not None:
            self._handlers.update({"record_submit": self._record_submit, "ranking_get": self._ranking_get})

    # ---- 바깥에서 부르는 메서드 -------------------------------------------------

    def handle(self, conn_id, user, mtype, msg, rid, now):
        """로비 메시지면 처리해서 액션 목록을, 아니면 None 을 돌려준다."""
        handler = self._handlers.get(mtype)
        return None if handler is None else handler(conn_id, user, msg, rid, now)

    def conn_gone(self, conn_id, user, now):
        """연결이 사라졌다(user 는 그 연결의 사용자, 로그인 전이면 None)."""
        self.uploads.pop(conn_id, None)
        return self._leave(user, now) if user is not None else []

    def tick(self, now):
        actions = []
        for conn_id, up in list(self.uploads.items()):
            if not up.validating and now - up.started > self.cfg.upload_timeout:
                del self.uploads[conn_id]
                actions += self._err(conn_id, "upload_timeout", None, None)
        for room in list(self.rooms.values()):
            if room.state == "open" and now - room.last_activity > self.cfg.room_idle:
                actions += self._close_room(room, "idle")
        for user in [u for u, times in self._record_times.items() if all(now - t >= self.cfg.record_window for t in times)]:
            del self._record_times[user]
        while self.matches:
            oldest = next(iter(self.matches.values()))
            if now - oldest.ended > self.cfg.match_ttl or len(self.matches) > self.cfg.max_matches_kept:
                self.matches.popitem(last=False)
            else:
                break
        return actions

    # ---- 보내기 도우미 -------------------------------------------------------------

    def _reply(self, conn_id, rid, mtype, /, **fields):
        msg = {"type": mtype, **fields}
        if rid is not None:
            msg["rid"] = rid
        return [Send(conn_id, msg)]

    def _push(self, targets, mtype, /, **fields):
        """targets 의 접속 중인 사람에게 보낸다. (fields 에 users 같은 이름이 들어오므로 앞의 인자는 위치 전용)"""
        out = []
        for u in targets:
            cid = self._conn_of(u)
            if cid is not None:
                out.append(Send(cid, {"type": mtype, **fields}))
        return out

    # ---- 대표 모델 ----------------------------------------------------------------------

    def _slot_error(self, conn_id, rid, slot):
        return self._err(conn_id, "bad_slot", rid, f"대표 모델 칸은 {list(SLOTS)} 중 하나여야 합니다 (받은 값: {slot!r}).")

    def _upload_begin(self, conn_id, user, msg, rid, now):
        if conn_id in self.uploads:
            return self._err(conn_id, "upload_in_progress", rid, None)
        slot, size, digest = msg.get("slot"), msg.get("size"), msg.get("sha256")
        if type(slot) is not int or slot not in SLOTS:
            return self._slot_error(conn_id, rid, slot)
        if type(size) is not int or not (1 <= size <= self.cfg.max_bundle_bytes):
            return self._err(conn_id, "invalid_size", rid, f"size 는 1~{self.cfg.max_bundle_bytes:,} 의 정수여야 합니다.")
        if not isinstance(digest, str) or not _HEX64.fullmatch(digest.lower()):
            return self._err(conn_id, "bad_message", rid, "sha256 은 16진수 64자여야 합니다.")
        if len(self.uploads) >= self.cfg.max_uploads:
            return self._err(conn_id, "uploads_busy", rid, None)
        old = self.models.info(user, slot)
        reserved = sum(up.size for up in self.uploads.values())  # 받는 중인 것도 자리를 잡았다고 본다
        if self.models.total_bytes() - (old["size"] if old else 0) + reserved + size > self.cfg.max_total_model_bytes:
            return self._err(conn_id, "storage_full", rid, None)
        self.uploads[conn_id] = _Upload(slot=slot, size=size, sha256=digest.lower(), started=now)
        return self._reply(conn_id, rid, "model_upload_ready", slot=slot, chunk_size=self.cfg.chunk_size)

    def _drop_upload(self, conn_id, code, rid, message=None):
        self.uploads.pop(conn_id, None)
        return self._err(conn_id, code, rid, message)

    def _upload_chunk(self, conn_id, user, msg, rid, now):
        up = self.uploads.get(conn_id)
        if up is None or up.validating:
            return self._err(conn_id, "no_upload", rid, None)
        seq, data = msg.get("seq"), msg.get("data")
        if type(seq) is not int or seq != up.next_seq:
            return self._drop_upload(conn_id, "bad_chunk", rid, f"seq 가 맞지 않습니다 (기대 {up.next_seq}). 업로드를 취소했습니다.")
        try:
            raw = base64.b64decode(data, validate=True) if isinstance(data, str) else None
        except (binascii.Error, ValueError):
            raw = None
        if not raw or len(raw) > self.cfg.chunk_size:
            return self._drop_upload(conn_id, "bad_chunk", rid, f"data 는 1~{self.cfg.chunk_size} 바이트의 base64 여야 합니다. 업로드를 취소했습니다.")
        if len(up.buf) + len(raw) > up.size:
            return self._drop_upload(conn_id, "bad_chunk", rid, "선언한 크기보다 많이 보냈습니다. 업로드를 취소했습니다.")
        up.buf += raw
        up.hasher.update(raw)
        up.next_seq += 1
        return []  # 청크마다 응답하지 않는다 (끝에서 한 번 알려 준다)

    def _upload_end(self, conn_id, user, msg, rid, now):
        up = self.uploads.get(conn_id)
        if up is None or up.validating:
            return self._err(conn_id, "no_upload", rid, None)
        if len(up.buf) != up.size:
            return self._drop_upload(conn_id, "bad_chunk", rid, f"선언한 크기({up.size:,})만큼 받지 못했습니다 ({len(up.buf):,}). 업로드를 취소했습니다.")
        if up.hasher.hexdigest() != up.sha256:
            return self._drop_upload(conn_id, "checksum_mismatch", rid, None)
        up.validating = True
        blob, up.buf = bytes(up.buf), bytearray()  # 검증 중에는 작업이 들고 있다
        return [UploadJob(conn_id, user, up.slot, blob, up.sha256, rid)]

    def _upload_cancel(self, conn_id, user, msg, rid, now):
        up = self.uploads.get(conn_id)
        if up is None or up.validating:
            return self._err(conn_id, "no_upload", rid, None)
        del self.uploads[conn_id]
        return self._reply(conn_id, rid, "model_upload_cancelled")

    def finish_upload(self, job, outcome, now):
        self.uploads.pop(job.conn_id, None)
        if self._conn_of(job.user) != job.conn_id:  # 그 사이 연결이 바뀌었거나 끊겼다
            return []
        kind = outcome["kind"]
        if kind == "stored":
            actions = self._reply(job.conn_id, job.rid, "model_stored", slot=job.slot, replaced=outcome["replaced"], **outcome["info"])
            room = self._room_of(job.user)
            if room is not None and not outcome["replaced"]:  # 새 칸에 처음 올린 것이면 방에 보이는 보유 칸이 바뀐다
                actions += self._push(room.members, "room_state", **self._room_view(room))
            return actions
        if kind == "rejected":
            return self._reply(job.conn_id, job.rid, "model_rejected", slot=job.slot, **outcome["error"])
        if kind == "unavailable":
            return self._err(job.conn_id, "worker_unavailable", job.rid, outcome.get("message"))
        return self._err(job.conn_id, "worker_failed", job.rid, outcome.get("message"), worker_code=outcome.get("code"))

    def _model_info(self, conn_id, user, msg, rid, now):
        return self._reply(conn_id, rid, "model_info", slots=list(SLOTS), models=self.models.infos(user))

    def _model_get(self, conn_id, user, msg, rid, now):
        """내 대표 모델(번들 바이트 그대로)의 한 구간을 돌려준다. replay_get 과 같은 방식. 남의 모델은 받을 수 없다(칸은 항상 내 것)."""
        slot = msg.get("slot")
        if type(slot) is not int or slot not in SLOTS:
            return self._slot_error(conn_id, rid, slot)
        info = self.models.info(user, slot)
        if info is None:
            return self._err(conn_id, "no_model_in_slot", rid, f"{slot}번 칸에 대표 모델이 없습니다.", slot=slot)
        offset, length = msg.get("offset", 0), msg.get("length", self.cfg.chunk_size)
        total = info["size"]
        if type(offset) is not int or type(length) is not int or not (0 <= offset < total) or not (1 <= length <= self.cfg.chunk_size):
            return self._err(conn_id, "bad_range", rid, f"offset 은 0~{total - 1}, length 는 1~{self.cfg.chunk_size} 의 정수여야 합니다.", total=total)
        return [ReadModelJob(conn_id, user, slot, offset, length, rid)]

    def finish_model_read(self, job, result, now):
        """result: actions.ReadModelJob 에 모양이 있다."""
        if self._conn_of(job.user) != job.conn_id:
            return []
        if result is False:
            return self._err(job.conn_id, "internal_error", job.rid, "대표 모델을 읽지 못했습니다.")
        if result is None:  # 요청한 뒤에 그 칸을 지웠다
            return self._err(job.conn_id, "no_model_in_slot", job.rid, f"{job.slot}번 칸에 대표 모델이 없습니다.", slot=job.slot)
        total, digest, chunk = result
        if not chunk:  # 요청한 뒤에 더 작은 모델로 덮어썼다
            return self._err(job.conn_id, "bad_range", job.rid, f"offset 은 0~{total - 1} 여야 합니다 (그 사이에 모델이 바뀌었을 수 있습니다).", total=total)
        extra = {"sha256": digest} if job.offset == 0 else {}  # 전체 해시는 첫 구간에만 (다 받은 뒤 확인용)
        return self._reply(job.conn_id, job.rid, "model_chunk", slot=job.slot, offset=job.offset, total=total,
                           eof=job.offset + len(chunk) >= total, data=base64.b64encode(chunk).decode("ascii"), **extra)

    # ---- 훈련 랭킹 ----------------------------------------------------------------------

    def _record_submit(self, conn_id, user, msg, rid, now):
        """내 최고 기록 하나(날씨 하나)를 올린다. 모양은 records.validate 가 검사하고, 저장은 스레드 작업(RecordJob)이다."""
        recent = [t for t in self._record_times.get(user, ()) if now - t < self.cfg.record_window]
        if len(recent) >= self.cfg.record_limit:
            self._record_times[user] = recent
            return self._err(conn_id, "record_limited", rid, f"기록은 {self.cfg.record_window:g}초에 {self.cfg.record_limit}번까지 올릴 수 있습니다.")
        recent.append(now)  # 잘못된 기록도 센다 (틀린 것을 계속 보내는 것도 막는다)
        self._record_times[user] = recent
        record, error = recordsmod.validate(msg, KNOWN_WEATHERS)
        if error is not None:
            return self._err(conn_id, error[0], rid, error[1])
        return [RecordJob(conn_id, user, record, rid)]

    def finish_record(self, job, result, now):
        """result: actions.RecordJob 에 모양이 있다."""
        if self._conn_of(job.user) != job.conn_id:  # 그 사이 연결이 바뀌었거나 끊겼다 (기록은 저장됐다)
            return []
        if result is False:
            return self._err(job.conn_id, "internal_error", job.rid, "기록을 저장하지 못했습니다.")
        return self._reply(job.conn_id, job.rid, "record_stored", weather=job.record["weather"], **result)

    def _ranking_get(self, conn_id, user, msg, rid, now):
        """한 날씨의 순위표(상위 limit 명과 내 항목). 메모리에서 바로 읽는다."""
        weather = msg.get("weather")
        if not isinstance(weather, str) or weather not in KNOWN_WEATHERS:
            return self._err(conn_id, "bad_weather", rid, f"weather 는 {list(KNOWN_WEATHERS)} 중 하나여야 합니다.")
        limit = msg.get("limit", recordsmod.RANKING_LIMIT)
        if type(limit) is not int or not (1 <= limit <= recordsmod.RANKING_LIMIT):
            return self._err(conn_id, "bad_message", rid, f"limit 는 1~{recordsmod.RANKING_LIMIT} 의 정수여야 합니다.")
        return self._reply(conn_id, rid, "ranking", weather=weather, **self.records.ranking(weather, user, limit))

    def _model_delete(self, conn_id, user, msg, rid, now):
        slot = msg.get("slot")
        if type(slot) is not int or slot not in SLOTS:
            return self._slot_error(conn_id, rid, slot)
        return [DeleteModelJob(conn_id, user, slot, rid)]

    def finish_delete(self, job, existed, now):
        """existed: 지운 모델이 있었으면 True, 없었으면 False, 지우지 못했으면(디스크 오류) None."""
        if self._conn_of(job.user) != job.conn_id:
            return []
        if existed is None:
            return self._err(job.conn_id, "internal_error", job.rid, "대표 모델을 지우지 못했습니다.")
        actions = self._reply(job.conn_id, job.rid, "model_deleted", slot=job.slot, existed=existed)
        room = self._room_of(job.user)
        if room is not None:
            before = list(room.entries[job.user])
            room.entries[job.user] = [s for s in before if s != job.slot]  # 지운 칸이 출전 목록에 있었으면 뺀다
            if existed or room.entries[job.user] != before:
                actions += self._push(room.members, "room_state", **self._room_view(room))  # 보유 칸이 바뀐다
        return actions

    # ---- 방 -----------------------------------------------------------------------------

    def _check_config(self, raw):
        """경기 설정을 검사한다. (설정 dict, None) 또는 (None, 이유)."""
        if not isinstance(raw, dict):
            return None, "config 는 객체여야 합니다."
        unknown = sorted(set(raw) - set(CONFIG_KEYS))
        if unknown:
            return None, f"알 수 없는 설정 항목: {unknown} (가능: {sorted(CONFIG_KEYS)})"
        out = {}
        for key, value in raw.items():
            if key == "weather":
                if not isinstance(value, str) or value not in KNOWN_WEATHERS:
                    return None, f"weather 는 {list(KNOWN_WEATHERS)} 중 하나여야 합니다."
            else:
                lo, hi = CONFIG_RANGES[key]
                if type(value) not in (int, float) or not math.isfinite(value) or not (lo <= value <= hi):
                    return None, f"{key} 는 {lo}~{hi} 의 수여야 합니다."
            out[key] = value
        return out, None

    def _check_options(self, raw):
        """방 옵션을 검사한다 (sim.rules.RoomOptions 와 같은 규칙, 같은 오류 코드). (옵션 dict, None) 또는 (None, (코드, 이유)).
        빠진 항목은 기본값이다. 서버는 사설방만 만들고 라인 수는 Config.max_lanes 까지다."""
        if not isinstance(raw, dict):
            return None, ("bad_room_options", "options 는 객체여야 합니다.")
        unknown = sorted(set(raw) - set(OPTION_KEYS))
        if unknown:
            return None, ("bad_room_options", f"알 수 없는 옵션 항목: {unknown} (가능: {list(OPTION_KEYS)})")
        kind = raw.get("kind", DEFAULT_OPTIONS["kind"])
        if not isinstance(kind, str) or kind not in ROOM_KINDS:
            return None, ("bad_room_kind", f"서버에는 {list(ROOM_KINDS)} 방만 있습니다 (받은 값: {kind!r}). 훈련장은 이 PC(클라이언트)에서 로컬로 합니다.")
        per = raw.get("models_per_player", DEFAULT_OPTIONS["models_per_player"])
        lo, hi = MODELS_PER_PLAYER
        if type(per) is not int or not (lo <= per <= hi):
            return None, ("bad_models_per_player", f"개인당 출전 가능 모델 수는 {lo}~{hi} 의 정수여야 합니다 (받은 값: {per!r}).")
        lanes = raw.get("lanes", DEFAULT_OPTIONS["lanes"])
        if type(lanes) is not int or not (1 <= lanes <= self.cfg.max_lanes):
            return None, ("bad_lanes", f"라인 수는 1~{self.cfg.max_lanes} 의 정수여야 합니다 (받은 값: {lanes!r}).")
        open_ = raw.get("open", DEFAULT_OPTIONS["open"])
        if not isinstance(open_, bool):
            return None, ("bad_open", f"open 은 참/거짓이어야 합니다 (받은 값: {open_!r}).")
        bots = raw.get("bots", DEFAULT_OPTIONS["bots"])
        if not isinstance(bots, list) or any(not isinstance(b, str) for b in bots):
            return None, ("bad_bots", "bots 는 봇 id(문자열)의 목록이어야 합니다.")
        for b in bots:
            if b not in KNOWN_BOTS:
                return None, ("unknown_bot", f"없는 봇 {b!r} (가능: {', '.join(KNOWN_BOTS)})")
        if len(bots) > lanes:
            return None, ("too_many_units", f"봇({len(bots)}개)이 라인 수({lanes})보다 많습니다.")
        return {"kind": kind, "models_per_player": per, "lanes": lanes, "bots": list(bots), "open": open_}, None

    def _new_code(self):
        for _ in range(100):
            code = "".join(self._choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            if code not in self.rooms:
                return code
        raise RuntimeError("방 코드를 만들지 못했다")

    def _room_view(self, room):
        return {"code": room.code, "host": room.host, "state": room.state, "match_id": room.match_id,
                "members": [{"id": u, "models": self.models.slots(u), "entries": list(room.entries[u])} for u in room.members],
                "config": dict(room.config), "options": {**room.options, "bots": list(room.options["bots"])},
                "max_members": self.cfg.room_max_members}

    def _room_of(self, user):
        return self.rooms.get(self.user_room.get(user))

    def _default_entries(self, user):
        """방에 들어올 때 기본으로 내는 모델: 가장 낮은 칸의 모델 하나 (모델이 없으면 없음)."""
        return self.models.slots(user)[:1]

    def _announce(self, room, conn_id, rid, user):
        """방 상태를 요청한 사람에게는 응답(rid)으로, 방의 다른 사람에게는 알림으로 보낸다."""
        view = self._room_view(room)
        return self._reply(conn_id, rid, "room_state", **view) + self._push([u for u in room.members if u != user], "room_state", **view)

    def _room_create(self, conn_id, user, msg, rid, now):
        if user in self.user_room:
            return self._err(conn_id, "already_in_room", rid, None)
        config, why = self._check_config(msg.get("config", {}))
        if why:
            return self._err(conn_id, "bad_message", rid, why)
        options, bad = self._check_options(msg.get("options", {}))
        if bad:
            return self._err(conn_id, bad[0], rid, bad[1])
        if len(self.rooms) >= self.cfg.max_rooms:
            return self._err(conn_id, "room_limit", rid, None)
        room = _Room(code=self._new_code(), host=user, members=[user], config=config, options=options,
                     entries={user: self._default_entries(user)}, created=now, last_activity=now)
        self.rooms[room.code] = room
        self.user_room[user] = room.code
        return self._reply(conn_id, rid, "room_state", **self._room_view(room))

    def _room_join(self, conn_id, user, msg, rid, now):
        if user in self.user_room:
            return self._err(conn_id, "already_in_room", rid, None)
        code = msg.get("code")
        room = self.rooms.get(code.upper()) if isinstance(code, str) and len(code) <= 16 else None
        if room is None:
            return self._err(conn_id, "no_such_room", rid, None)
        if not room.options["open"]:  # 열지 않은 방은 방장 혼자 쓴다
            return self._err(conn_id, "room_not_open", rid, None)
        if room.state != "open":
            return self._err(conn_id, "room_running", rid, None)
        if len(room.members) >= self.cfg.room_max_members:
            return self._err(conn_id, "room_full", rid, None)
        default = self._default_entries(user)
        room.members.append(user)
        room.entries[user] = default
        room.last_activity = now
        self.user_room[user] = room.code
        return self._announce(room, conn_id, rid, user)

    def _room_leave(self, conn_id, user, msg, rid, now):
        if user not in self.user_room:
            return self._err(conn_id, "not_in_room", rid, None)
        return self._reply(conn_id, rid, "room_left") + self._leave(user, now)

    def _leave(self, user, now):
        """user 를 방에서 뺀다. 방장이 나가면 다음 사람이 방장이 되고, 비면 방을 없앤다. 남은 사람에게 방 상태를 알린다."""
        code = self.user_room.pop(user, None)
        room = self.rooms.get(code)
        if room is None:
            return []
        room.members.remove(user)
        room.entries.pop(user, None)
        room.last_activity = now
        if not room.members:
            del self.rooms[code]
            return []
        if room.host == user:
            room.host = room.members[0]
        return self._push(room.members, "room_state", **self._room_view(room))

    def _close_room(self, room, reason):
        actions = self._push(room.members, "room_closed", code=room.code, reason=reason)
        for u in room.members:
            self.user_room.pop(u, None)
        self.rooms.pop(room.code, None)
        return actions

    def _room_set(self, conn_id, user, msg, rid, now):
        """경기 설정(config)을 통째로 바꾼다(빠진 항목은 기본값). 방 옵션(options)은 만든 뒤에 바꿀 수 없다."""
        room = self._room_of(user)
        if room is None:
            return self._err(conn_id, "not_in_room", rid, None)
        if room.host != user:
            return self._err(conn_id, "not_host", rid, None)
        if room.state != "open":
            return self._err(conn_id, "room_running", rid, None)
        if "options" in msg:
            return self._err(conn_id, "options_locked", rid, None)
        config, why = self._check_config(msg.get("config"))
        if why:
            return self._err(conn_id, "bad_message", rid, why)
        room.config = config
        room.last_activity = now
        return self._announce(room, conn_id, rid, user)

    def _room_list(self, conn_id, user, msg, rid, now):
        """입장할 수 있는 방들: 열려 있고, 경기 중이 아니고, 자리가 있는 방. 오래된 방이 앞이다."""
        rooms = sorted((r for r in self.rooms.values() if r.options["open"] and r.state == "open" and len(r.members) < self.cfg.room_max_members),
                       key=lambda r: (r.created, r.code))
        rows = [{"code": r.code, "host": r.host, "members": len(r.members), "max_members": self.cfg.room_max_members,
                 "options": {**r.options, "bots": list(r.options["bots"])}, "config": dict(r.config)} for r in rooms]
        return self._reply(conn_id, rid, "room_list", rooms=rows)

    def _room_entry(self, conn_id, user, msg, rid, now):
        """내가 이 방에 낼 모델(칸 번호 목록)을 정한다. 보낸 목록으로 통째로 바뀐다. 빈 목록이면 출전하지 않는다(구경만)."""
        room = self._room_of(user)
        if room is None:
            return self._err(conn_id, "not_in_room", rid, None)
        if room.state != "open":
            return self._err(conn_id, "room_running", rid, None)
        slots = msg.get("slots")
        if not isinstance(slots, list):
            return self._err(conn_id, "bad_message", rid, "slots 는 칸 번호의 목록이어야 합니다.")
        for slot in slots:
            if type(slot) is not int or slot not in SLOTS:
                return self._slot_error(conn_id, rid, slot)
        if len(set(slots)) != len(slots):
            return self._err(conn_id, "duplicate_entry", rid, f"같은 칸을 두 번 낼 수 없습니다: {slots}")
        if len(slots) > room.options["models_per_player"]:
            return self._err(conn_id, "too_many_models", rid,
                             f"이 방에서는 모델을 {room.options['models_per_player']}개까지만 낼 수 있습니다 (받은 값: {len(slots)}개).")
        for slot in slots:
            if not self.models.has(user, slot):
                return self._err(conn_id, "no_model_in_slot", rid, f"{slot}번 칸에 대표 모델이 없습니다.", slot=slot)
        room.entries[user] = sorted(slots)
        room.last_activity = now
        return self._announce(room, conn_id, rid, user)

    def _room_start(self, conn_id, user, msg, rid, now):
        room = self._room_of(user)
        if room is None:
            return self._err(conn_id, "not_in_room", rid, None)
        if room.host != user:
            return self._err(conn_id, "not_host", rid, None)
        if room.state != "open":
            return self._err(conn_id, "room_running", rid, None)
        entries = tuple((u, slot) for u in room.members for slot in room.entries[u])
        units = len(entries) + len(room.options["bots"])
        if units < 1:
            return self._err(conn_id, "empty_lineup", rid, None)
        if units > room.options["lanes"]:
            return self._err(conn_id, "too_many_units", rid, f"출전 유닛(모델과 봇)이 라인 수({room.options['lanes']})를 넘습니다 (지금 {units}개).")
        for u, slot in entries:  # 출전 목록에 있는 칸의 모델이 아직 있는지 (지우는 중일 수 있다)
            if not self.models.has(u, slot):
                return self._err(conn_id, "no_model_in_slot", rid, f"{u} 님의 {slot}번 칸에 대표 모델이 없습니다.", user=u, slot=slot)
        total = sum(self.models.info(u, slot)["size"] for u, slot in entries)
        if total > self.cfg.max_match_bundle_bytes:
            return self._err(conn_id, "models_too_large", rid, f"출전 모델의 크기 합({total:,} 바이트)이 한도({self.cfg.max_match_bundle_bytes:,})를 넘습니다.",
                             total=total, limit=self.cfg.max_match_bundle_bytes)
        if len(self.running) >= self.cfg.max_running_matches:
            return self._err(conn_id, "too_many_matches", rid, None)
        match_id = self._new_match_id()
        while match_id in self.running or match_id in self.matches:
            match_id = self._new_match_id()
        seed = self._new_seed()
        options = {**room.options, "bots": list(room.options["bots"])}
        spec = {"seed": seed, "config": dict(room.config), "replay_hz": 25, "options": options}
        job = MatchJob(match_id, room.code, tuple(room.members), entries, spec)
        self.running[match_id] = job
        room.state, room.match_id, room.last_activity = "running", match_id, now
        started = self._push(room.members, "match_started", match_id=match_id, room=room.code, users=list(room.members),
                             entries=[{"user": u, "slot": slot} for u, slot in entries], seed=seed, config=dict(room.config), options=options)
        started += self._push(room.members, "room_state", **self._room_view(room))
        if rid is not None:
            started += self._reply(conn_id, rid, "room_start_ok", match_id=match_id)  # 요청에 rid 가 있으면 대응하는 응답도 준다
        return [job] + started

    def finish_match(self, job, outcome, now):
        self.running.pop(job.match_id, None)
        room = self.rooms.get(job.room)
        actions = []
        if room is not None and room.match_id == job.match_id:
            room.state, room.match_id, room.last_activity = "open", None, now
        if outcome["ok"] and len(outcome["replay"]) > self.cfg.max_replay_bytes:
            outcome = {"ok": False, "code": "result_too_large", "message": "리플레이가 보관 한도를 넘었습니다."}
        if outcome["ok"]:
            try:
                body, winner = self._match_body(job, outcome)
            except (KeyError, TypeError, IndexError, ValueError):  # 워커가 보낸 결과의 모양이 예상과 다르다: 방이 '경기 중'으로 남지 않게 실패로 처리한다
                outcome = {"ok": False, "code": "bad_result", "message": "워커가 보낸 경기 결과의 모양이 올바르지 않습니다."}
        if outcome["ok"]:
            self.matches[job.match_id] = _Match(job.match_id, job.room, job.users, now, outcome["wall"], body, winner, outcome["replay"])
            while len(self.matches) > self.cfg.max_matches_kept:
                self.matches.popitem(last=False)
            actions += self._push(job.users, "match_result", **body)
        else:
            actions += self._push(job.users, "match_failed", match_id=job.match_id, room=job.room, code=outcome["code"],
                                  message=outcome["message"])
        if room is not None and room.match_id is None:
            actions += self._push(room.members, "room_state", **self._room_view(room))
        return actions

    @staticmethod
    def _match_body(job, outcome):
        """워커의 결과 요약에서 사용자에게 보낼 match_result 본문과 1등 이름을 만든다. 모양이 이상하면 KeyError/TypeError/IndexError/ValueError."""
        s = outcome["summary"]
        units, ranking = list(s["units"]), list(s["ranking"])
        if not all(isinstance(lane, int) and 0 <= lane < len(units) for lane in ranking):
            raise ValueError("ranking 이 라인 번호가 아니다")
        winner = str(units[ranking[0]]["name"]) if ranking else None
        body = {"match_id": job.match_id, "room": job.room, "users": list(job.users), "seed": s["seed"], "config": s["config"],
                "options": s["options"], "time_used": s["time_used"], "units": units, "ranking": ranking,
                "replay_bytes": len(outcome["replay"])}
        return body, winner

    # ---- 경기 기록과 리플레이 -----------------------------------------------------------

    def _match_list(self, conn_id, user, msg, rid, now):
        mine = [m for m in reversed(self.matches.values()) if user in m.users][:10]
        rows = [{"match_id": m.match_id, "room": m.room, "ended_at": m.wall, "users": list(m.users),
                 "winner": m.winner, "replay_bytes": len(m.replay)} for m in mine]
        return self._reply(conn_id, rid, "match_list", matches=rows)

    def _match_info(self, conn_id, user, msg, rid, now):
        """참가한 경기의 결과 요약(match_result 본문)을 다시 돌려준다: 경기가 끝날 때 접속해 있지 않았거나 다른 PC 에서 보려는 경우."""
        match_id = msg.get("match_id")
        rec = self.matches.get(match_id) if isinstance(match_id, str) else None
        if rec is None or user not in rec.users:  # replay_get 과 같다: 참가하지 않은 경기는 있는지도 알려 주지 않는다
            return self._err(conn_id, "no_such_match", rid, None)
        return self._reply(conn_id, rid, "match_info", **rec.summary, ended_at=rec.wall)

    def _replay_get(self, conn_id, user, msg, rid, now):
        match_id = msg.get("match_id")
        rec = self.matches.get(match_id) if isinstance(match_id, str) else None
        if rec is None or user not in rec.users:  # 참가하지 않은 경기는 있는지도 알려 주지 않는다
            return self._err(conn_id, "no_such_match", rid, None)
        offset, length = msg.get("offset", 0), msg.get("length", self.cfg.chunk_size)
        total = len(rec.replay)
        if type(offset) is not int or type(length) is not int or not (0 <= offset < total) or not (1 <= length <= self.cfg.chunk_size):
            return self._err(conn_id, "bad_range", rid, f"offset 은 0~{total - 1}, length 는 1~{self.cfg.chunk_size} 의 정수여야 합니다.", total=total)
        chunk = rec.replay[offset:offset + length]
        extra = {"sha256": hashlib.sha256(rec.replay).hexdigest()} if offset == 0 else {}  # 전체 해시는 첫 청크에만 (다 받은 뒤 확인용)
        return self._reply(conn_id, rid, "replay_chunk", match_id=rec.match_id, offset=offset, total=total,
                           eof=offset + len(chunk) >= total, data=base64.b64encode(chunk).decode("ascii"), **extra)

    # ---- 점검 -----------------------------------------------------------------------------

    def check_invariants(self, online_users, conn_ids):
        """장부가 서로 어긋나지 않았는지 검사한다(테스트용)."""
        for code, room in self.rooms.items():
            assert room.code == code and room.members, f"방 {code} 이 비었거나 코드가 다르다"
            assert room.host in room.members, f"방 {code} 의 방장이 멤버가 아니다"
            assert len(set(room.members)) == len(room.members), f"방 {code} 에 같은 사람이 둘 있다"
            assert len(room.members) <= self.cfg.room_max_members
            assert set(room.entries) == set(room.members), f"방 {code} 의 출전 목록 주인이 멤버와 다르다"
            for u, slots in room.entries.items():
                assert len(slots) == len(set(slots)) <= room.options["models_per_player"], f"{u} 의 출전 목록이 규칙을 어겼다: {slots}"
                assert all(s in SLOTS for s in slots), f"{u} 의 출전 칸이 이상하다: {slots}"
            for u in room.members:
                assert self.user_room.get(u) == code, f"{u} 의 방 기록이 어긋났다"
                assert u in online_users, f"{u} 는 접속 중이 아닌데 방 {code} 에 있다"
            assert (room.state == "running") == (room.match_id is not None), f"방 {code} 의 상태와 경기 번호가 어긋났다"
            if room.state == "running":
                assert room.match_id in self.running, f"방 {code} 의 경기 {room.match_id} 가 진행 목록에 없다"
        for u, code in self.user_room.items():
            assert code in self.rooms and u in self.rooms[code].members, f"{u} 가 없는 방 {code} 에 있다고 기록됐다"
        for cid in self.uploads:
            assert cid in conn_ids, f"업로드 중인 연결 {cid} 가 없다"
        assert len(self.uploads) <= self.cfg.max_uploads
        assert len(self.matches) <= self.cfg.max_matches_kept + 1

