"""로비: 대표 모델 업로드, 사설 방, 경기, 리플레이 받기 (docs/PROTOCOL.md 의 "대표 모델", "사설 방", "경기와 리플레이"). **Qt 를 쓰지 않는다.**

연결(connection.py) 위에서 요청과 응답을 `rid` 로 맞추고, 서버가 먼저 보내는 알림(`room_state`, `match_started`, `match_result` ...)으로 상태를 고친다.
화면은 `snapshot()` 의 값을 그리고, 동작은 이 객체의 메서드를 부른다. 메서드는 기다리지 않는다: 요청을 보내기만 하고, 결과는 `handle()` 이 받아서 상태에 반영한다.

    lobby = Lobby(send=conn.send, pending=lambda: conn.pending_outgoing, replay_dir=폴더)
    lobby.connected(reconnected=False)            # 로그인한 뒤 (대표 모델 정보를 묻는다)
    lobby.handle(msg)                             # 연결의 `message` 이벤트마다
    lobby.poll()                                  # 주기적으로 (업로드 청크를 보내고, 시간 초과를 살핀다). 상태가 바뀌었으면 True
    lobby.upload_many([(1, 번들), (3, 번들)])       # 칸마다 차례로 올린다. 결과는 snapshot()["batch"]
    lobby.create_room({"lanes": 6, "bots": ["stander"], "open": True}, {"weather": "rain"})

규칙 (PROTOCOL.md):
- **업로드**: begin -> ready(chunk_size) -> 청크(응답 없음, 번호 0부터, base64) -> end -> stored | rejected | 에러. 한 연결에서 하나씩이라 여러 칸은 차례로 올린다.
  청크는 큐가 가득 차지 않게 속도를 맞춰 보낸다(`pending`). 서버가 업로드를 취소하면(`upload_timeout`, `bad_chunk` 등) 그 칸은 실패다.
  이미 저장된 모델은 새 업로드가 **성공하는 순간에만** 바뀐다(서버의 규칙). 칸마다 따로 성공하거나 실패한다.
- **방**: 연결이 끊기면 서버는 그 사람을 방에서 뺀다. 그래서 끊기면(`disconnected`) 방 상태를 지운다. 방 옵션은 만든 뒤에 바꿀 수 없다(서버가 `options_locked`).
- **모델 불러오기**(서버에 올린 내 대표 모델을 이 PC로 받는다): `model_get` 을 구간마다 하나씩 보내 이어 붙이고(`model_chunk`), 첫 응답의 SHA-256 과 비교한다.
  리플레이와 같은 방식이다. 번들 바이트는 이 객체가 저장하지 않고 `fetch_sink(칸, 번들, 서버가 알려 준 모델 정보)` 에 넘긴다(저장소와 검증은 그쪽 몫).
  서버가 `model_get` 을 모르면(`unknown_type`) 남은 칸을 시도하지 않고 멈춘다.
- **훈련 랭킹**(내 훈련장 최고 기록을 올리고 전체 랭킹을 본다. 프로토콜은 제안이다: docs/collab/client-to-server.md C-35): `ranking_get` 으로 한 날씨의 순위표를 받고
  (`ranking`), `record_submit` 으로 날씨마다 내 최고 기록을 올린다(`record_stored`). 사용자가 단추를 눌렀을 때만 올린다. 서버가 모르면(`unknown_type`)
  다시 접속할 때까지 묻지 않고 "아직 지원하지 않는다"고 알린다. 서버가 보낸 순위표는 항목마다 모양을 검사해서 받는다.
- **리플레이**: `replay_get` 을 구간마다 하나씩 보내 이어 붙이고, 첫 응답의 SHA-256 과 비교한다. 결과(`match_result`)는 도착하는 즉시 파일로 저장한다
  (경기 기록 목록에는 화면에 그릴 정보가 없어서, 저장해 두지 않으면 나중에 리플레이를 받아도 볼 수 없다). 서버는 최근 20판, 1시간만 둔다.
"""
import base64
import binascii
import hashlib
import json
import math
import os
import tempfile
import time

from .messages import describe

REQUEST_TIMEOUT = 30.0              # 응답이 이 시간 안에 안 오면 포기한다
UPLOAD_END_TIMEOUT = 100.0          # 서버가 워커에게 검사를 맡기는 시간(최대 30여 초)과 밀려 있는 경우까지
MAX_PENDING_CHUNKS = 8              # 아직 못 내보낸 청크가 이만큼이면 더 넣지 않는다
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
MAX_REPLAY_BYTES = 64 * 1024 * 1024  # 서버의 보관 한도(16MiB)보다 훨씬 큰 값을 말하는 서버는 의심한다
REPLAY_CHUNK = 32768
MODEL_CHUNK = 32768                 # 모델을 받을 때 한 번에 요청하는 길이 (서버의 최대와 같다)
RANKING_LIMIT = 50                  # 순위표에서 한 번에 받는 상위 사람 수
SUBMIT_FIELDS = ("weather", "track_length", "duration", "seed", "finished", "time", "distance", "generation", "recorded_at", "model_name")
KEEP_REPLAYS = 30                   # 저장해 둔 리플레이를 이 개수까지만 남긴다 (오래된 것부터 지운다)
ROOM_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class _Request:
    def __init__(self, rid, mtype, deadline, on_reply):
        self.rid, self.type, self.deadline, self.on_reply = rid, mtype, deadline, on_reply


class _Upload:
    def __init__(self, slot, blob, started):
        self.slot, self.blob = slot, bytes(blob)
        self.size = len(self.blob)
        self.sha256 = hashlib.sha256(self.blob).hexdigest()
        self.state = "begin"                # begin(ready 를 기다림) | sending | checking | done | failed
        self.chunk_size, self.total_chunks, self.next_seq = 0, 0, 0
        self.started = started
        self.result = None                  # {"ok", "code", "message", "source", "model"}

    def progress(self):
        return {"slot": self.slot, "size": self.size, "state": self.state, "chunks": self.total_chunks, "sent": self.next_seq,
                "result": self.result}


class Lobby:
    def __init__(self, send, pending=None, replay_dir=None, clock=time.monotonic, wall=time.time):
        self._send_fn = send
        self._pending_fn = pending or (lambda: 0)
        self.replay_dir = replay_dir
        self._clock, self._wall = clock, wall
        self.fetch_sink = None          # 불러온 모델을 받는 쪽: fn(slot, blob, info) -> {"ok": bool, "message": str, ...} (Workflow 가 정한다)
        self._n = 0
        self._requests = {}
        self.notice = None
        self.reset()
        self._dirty = False             # 만들 때의 상태는 화면이 처음 그릴 때 읽는다. 그 뒤에 바뀐 것만 알린다

    # ---------- 상태 ----------

    def reset(self):
        """접속이 새로 시작되거나 끊겼을 때: 서버가 잊는 것(방, 진행 중이던 업로드)과 서버에서 다시 받아야 할 것을 비운다."""
        self._requests.clear()
        self.models, self.models_loaded = [], False
        self.room, self.rooms = None, None
        self.match = None                   # {"state": running|done|failed, "started", "result", "code", "message"}
        self.matches = None
        self.upload = None
        self.batch = None                   # {"items", "results", "total", "state"}
        self.replay = None                  # {"match_id", "state", "received", "total", "path", "meta_path", "code", "message"}
        self._replay_buf = None
        self.fetch = None                   # 서버의 모델 불러오기: {"queue", "results", "total", "state", "slot", "received", "size"}
        self._fetch_buf = None
        self.ranking = {}                   # 훈련 랭킹의 순위표 {날씨: {"state": idle|loading|ready|failed|unsupported, "entries", "total", "me", "message", "updated"}}
        self.ranking_supported = True       # 서버가 unknown_type 으로 답하면 False (다시 접속할 때까지)
        self.submit = None                  # 기록 올리기: {"state": running|done|aborted, "total", "results", "names"}
        self._touch()

    def _touch(self):
        self._dirty = True

    def poll(self):
        """주기적으로 부른다. 업로드 청크를 보내고, 응답이 안 오는 요청을 정리한다. 화면이 다시 그릴 것이 있으면 True."""
        self._feed_upload()
        now = self._clock()
        for rid, req in list(self._requests.items()):
            if now >= req.deadline:
                self._requests.pop(rid, None)
                self._deliver(req, {"type": "error", "code": "response_timeout", "message": "", "rid": rid})
        changed, self._dirty = self._dirty, False
        return changed

    def snapshot(self):
        """화면이 그릴 값 (JSON 으로 보낼 수 있는 값만)."""
        return {
            "models": [dict(m) for m in self.models], "modelsLoaded": self.models_loaded,
            "upload": self.upload.progress() if self.upload else None,
            "fetch": self._fetch_view(),
            "ranking": {w: {**b, "entries": [dict(e) for e in b["entries"]], "me": dict(b["me"]) if b["me"] else None} for w, b in self.ranking.items()},
            "rankingSupported": self.ranking_supported, "submit": self._submit_view(),
            "batch": ({"total": self.batch["total"], "done": len(self.batch["results"]), "state": self.batch["state"],
                       "results": list(self.batch["results"])} if self.batch else None),
            "room": self.room, "rooms": self.rooms,
            "match": self._match_view(), "matches": self.matches,
            "replay": dict(self.replay) if self.replay else None,
            "notice": dict(self.notice) if self.notice else None,
        }

    def _match_view(self):
        if self.match is None:
            return None
        m = self.match
        out = {"state": m["state"], "code": m.get("code", ""), "message": m.get("message", "")}
        started, result = m.get("started"), m.get("result")
        out["match_id"] = (result or started or {}).get("match_id", "")
        out["result"] = result
        out["started"] = started
        return out

    @property
    def in_room(self):
        return self.room is not None

    @property
    def uploading(self):
        return self.upload is not None and self.upload.state in ("begin", "sending", "checking")

    @property
    def fetching(self):
        """서버에 올린 모델을 불러오는 중인가."""
        return self.fetch is not None and self.fetch["state"] == "running"

    @property
    def submitting(self):
        """훈련 기록을 서버에 올리는 중인가."""
        return self.submit is not None and self.submit["state"] == "running"

    @property
    def downloading(self):
        return self.replay is not None and self.replay["state"] == "downloading"

    def _notify(self, text, kind="info"):
        self._n += 1
        self.notice = {"text": text, "kind": kind, "seq": self._n}
        self._touch()

    def clear_notice(self):
        self.notice = None
        self._touch()

    # ---------- 연결 ----------

    def connected(self, reconnected=False):
        """로그인(또는 재로그인)한 직후. 서버가 기억하는 내 대표 모델을 묻는다. 다시 접속한 거라면 방과 업로드는 이미 사라진 뒤다."""
        if reconnected:
            self.reset()
        self.refresh_models()

    def disconnected(self, reason="connection_closed"):
        """연결이 끊겼거나 로그아웃했다. 서버는 이 사람을 방에서 빼고 진행 중이던 업로드를 버린다."""
        if self.batch and self.batch["state"] == "running":     # 남은 칸을 연달아 실패시키지 않도록 먼저 멈춘다
            self.batch["state"] = "aborted"
            self.batch["items"].clear()
        if self.uploading:
            self._finish_upload(False, code=reason, message=describe(reason))
        if self.downloading:
            self._fail_replay(reason)
        if self.fetching:
            self._fail_fetch(reason, describe(reason), stop=True)
        if self.submitting:
            self.submit["state"] = "aborted"
            self._notify(describe(reason), "error")
        for board in self.ranking.values():
            if board["state"] == "loading":
                board.update(state="failed", message=describe(reason))
        had_room = self.room is not None
        self._requests.clear()
        self.room, self.rooms, self.match = None, None, (self.match if self.match and self.match["state"] == "done" else None)
        self.models_loaded = False
        if had_room:
            self._notify("연결이 끊겨서 방에서 나왔습니다. 다시 접속하면 방에 다시 들어가야 합니다", "error")
        self._touch()

    # ---------- 요청 ----------

    def _request(self, msg, on_reply=None, timeout=REQUEST_TIMEOUT):
        self._n += 1
        rid = f"L{self._n}"
        if not self._send_fn({**msg, "rid": rid}):
            self._notify(describe("not_online"), "error")
            return None
        self._requests[rid] = _Request(rid, msg["type"], self._clock() + timeout, on_reply)
        return rid

    def _deliver(self, req, msg):
        if req.on_reply is not None:
            req.on_reply(msg)
        elif msg.get("type") == "error":
            self._notify_error(msg)
        self._touch()

    def _notify_error(self, msg):
        extras = {k: v for k, v in msg.items() if k not in ("type", "code", "message", "rid")}
        self._notify(describe(msg.get("code", ""), extras, fallback=str(msg.get("message", ""))), "error")

    # ---------- 서버가 보낸 메시지 ----------

    def handle(self, msg):
        """연결의 `message` 이벤트로 온 서버 메시지 하나를 반영한다."""
        t = msg.get("type")
        rid = msg.get("rid")
        req = self._requests.pop(rid, None) if isinstance(rid, str) else None
        handler = getattr(self, f"_on_{t}", None) if isinstance(t, str) and t.isidentifier() else None
        if handler is not None:
            handler(msg, req)
        if req is not None:
            self._deliver(req, msg)
        elif t == "error":
            self._on_unsolicited_error(msg)
        elif handler is None:
            return              # 로비가 모르는 메시지: 상태를 바꾸지 않는다
        self._touch()

    def _on_unsolicited_error(self, msg):
        code = msg.get("code")
        if code == "upload_timeout" and self.uploading:
            self._finish_upload(False, code=code, message=describe(code))
        else:
            self._notify_error(msg)

    # --- 대표 모델 ---

    def refresh_models(self):
        return self._request({"type": "model_info"}) is not None

    def _on_model_info(self, msg, req):
        self.models = [m for m in msg.get("models", []) if isinstance(m, dict)]
        self.models_loaded = True

    def _on_model_deleted(self, msg, req):
        self.models = [m for m in self.models if m.get("slot") != msg.get("slot")]
        if req is not None:
            self._notify(f"서버의 {msg.get('slot')}번 칸 대표 모델을 지웠습니다" if msg.get("existed") else f"{msg.get('slot')}번 칸에는 지울 모델이 없었습니다")

    def delete_model(self, slot):
        if not _is_slot(slot):
            self._notify(describe("bad_slot"), "error")
            return False
        return self._request({"type": "model_delete", "slot": slot}) is not None

    # --- 서버의 모델 불러오기 ---

    def _fetch_view(self):
        f = self.fetch
        if f is None:
            return None
        return {"state": f["state"], "total": f["total"], "done": len(f["results"]), "slot": f["slot"], "received": f["received"], "size": f["size"],
                "results": [dict(r) for r in f["results"]]}

    def fetch_models(self, slots):
        """서버에 올린 내 대표 모델들(칸 번호 목록)을 차례로 이 PC로 받는다. 시작했으면 True. 결과는 snapshot()["fetch"].
        칸마다 따로 성공하거나 실패한다. 서버에 없는 칸은 요청하지 않고 실패로 적는다."""
        if self.fetching or self.uploading or (self.batch and self.batch["state"] == "running"):
            self._notify("올리거나 불러오는 중입니다. 끝난 뒤에 해 주세요", "error")
            return False
        wanted = []
        for s in slots:
            if _is_slot(s) and s not in wanted:
                wanted.append(s)
        if not wanted:
            self._notify("불러올 칸이 없습니다", "error")
            return False
        if self.fetch_sink is None:
            self._notify(describe("save_failed"), "error")
            return False
        self.fetch = {"queue": list(wanted), "results": [], "total": len(wanted), "state": "running", "slot": 0, "received": 0, "size": 0}
        self._touch()
        self._next_fetch()
        return True

    def _next_fetch(self):
        f = self.fetch
        if f is None or f["state"] != "running":
            return
        if not f["queue"]:
            f["state"], f["slot"] = "done", 0
            ok = sum(1 for r in f["results"] if r["ok"])
            self._notify(f"서버의 대표 모델 {ok}개를 불러왔습니다" + ("" if ok == f["total"] else f" ({f['total'] - ok}개는 불러오지 못했습니다)"),
                         "info" if ok == f["total"] else "error")
            self.refresh_models()               # 불러오는 사이 서버의 모델이 바뀌었을 수 있다
            self._touch()
            return
        slot = f["queue"].pop(0)
        f["slot"], f["received"], f["size"] = slot, 0, 0
        if not any(m.get("slot") == slot for m in self.models):
            self._record_fetch(slot, False, "no_model_in_slot", describe("no_model_in_slot", {"slot": slot}))
            return self._next_fetch()
        self._fetch_buf = {"slot": slot, "data": bytearray(), "total": None, "digest": None}
        self._request_model_chunk()

    def _request_model_chunk(self):
        buf = self._fetch_buf
        slot = buf["slot"]
        rid = self._request({"type": "model_get", "slot": slot, "offset": len(buf["data"]), "length": MODEL_CHUNK},
                            on_reply=lambda m, s=slot: self._on_model_chunk(s, m))
        if rid is None:
            self._fail_fetch("not_online", describe("not_online"), stop=True)

    def _on_model_chunk(self, slot, msg):
        buf = self._fetch_buf
        if not self.fetching or buf is None or buf["slot"] != slot:
            return
        if msg.get("type") != "model_chunk":
            f = _failure(msg)
            if f["code"] == "unknown_type":                  # 이 서버는 모델 불러오기를 모른다: 남은 칸도 마찬가지다
                return self._fail_fetch("model_fetch_unsupported", describe("model_fetch_unsupported"), stop=True)
            return self._fail_fetch(f["code"], f["message"], stop=f["code"] in ("not_online", "response_timeout", "connection_closed"))
        try:
            chunk = base64.b64decode(msg.get("data", ""), validate=True)
        except (binascii.Error, ValueError, TypeError):
            return self._fail_fetch("bad_model_download", describe("bad_model_download"))
        total = msg.get("total")
        if msg.get("slot") != slot or msg.get("offset") != len(buf["data"]) or not chunk:
            return self._fail_fetch("bad_model_download", describe("bad_model_download"))
        if not isinstance(total, int) or isinstance(total, bool) or not (0 < total <= MAX_BUNDLE_BYTES):
            return self._fail_fetch("bad_model_download", describe("bad_model_download"))
        if buf["total"] is None:
            buf["total"], buf["digest"] = total, msg.get("sha256")
        elif total != buf["total"]:
            return self._fail_fetch("bad_model_download", describe("bad_model_download"))
        buf["data"] += chunk
        self.fetch["received"], self.fetch["size"] = len(buf["data"]), buf["total"]
        if len(buf["data"]) > buf["total"]:
            return self._fail_fetch("bad_model_download", describe("bad_model_download"))
        if len(buf["data"]) == buf["total"] or msg.get("eof") is True:
            return self._finish_fetch()
        self._request_model_chunk()

    def _finish_fetch(self):
        buf = self._fetch_buf
        slot = buf["slot"]
        data = bytes(buf["data"])
        if len(data) != buf["total"] or not isinstance(buf["digest"], str) or hashlib.sha256(data).hexdigest() != buf["digest"].lower():
            return self._fail_fetch("bad_model_download", describe("bad_model_download"))
        info = next((dict(m) for m in self.models if m.get("slot") == slot), {})
        self._fetch_buf = None
        try:
            outcome = self.fetch_sink(slot, data, info)
        except Exception as e:                               # 저장소의 예상 못 한 오류도 이 칸의 실패로만 적는다
            outcome = {"ok": False, "message": f"{type(e).__name__}: {e}"}
        ok = bool(outcome.get("ok"))
        extra = {k: v for k, v in outcome.items() if k not in ("ok", "message")}
        self._record_fetch(slot, ok, "" if ok else "save_failed", outcome.get("message") or "", **extra)
        self._next_fetch()

    def _record_fetch(self, slot, ok, code, message, **extra):
        self.fetch["results"].append({"slot": slot, "ok": ok, "code": code, "message": message, **extra})
        self._touch()

    def _fail_fetch(self, code, message, stop=False):
        """지금 받던 칸의 실패를 적고 다음 칸으로 간다 (stop 이면 남은 칸을 시도하지 않고 멈춘다)."""
        f = self.fetch
        if f is None or f["state"] != "running":
            return
        slot = f["slot"]
        self._fetch_buf = None
        if slot:
            self._record_fetch(slot, False, code, message)
        if stop:
            f["state"], f["slot"], f["queue"] = "aborted", 0, []
            self._notify(message, "error")
            self._touch()
            return
        self._next_fetch()

    # --- 훈련 랭킹 ---

    def _submit_view(self):
        s = self.submit
        if s is None:
            return None
        return {"state": s["state"], "total": s["total"], "done": len(s["results"]), "results": [dict(r) for r in s["results"]]}

    def refresh_ranking(self, weather, quiet=False):
        """한 날씨의 전체 랭킹(상위 RANKING_LIMIT 명과 내 순위)을 서버에 묻는다. 보냈으면 True. 결과는 snapshot()["ranking"][날씨].
        quiet: 오류를 위의 알림으로 띄우지 않는다(탭을 열 때 저절로 묻는 경우: 순위표 자리에 이유가 보인다)."""
        if not _is_weather(weather):
            self._notify(describe("bad_weather"), "error")
            return False
        if not self.ranking_supported:
            board = self.ranking.setdefault(weather, _empty_board())
            board.update(state="unsupported", message=describe("ranking_unsupported"))
            if not quiet:
                self._notify(describe("ranking_unsupported"), "error")
            self._touch()
            return False
        rid = self._request({"type": "ranking_get", "weather": weather, "limit": RANKING_LIMIT},
                            on_reply=lambda m, w=weather: self._on_ranking_reply(w, m, quiet))
        if rid is None:                         # 연결이 없다: `_request` 가 알렸다
            return False
        board = self.ranking.setdefault(weather, _empty_board())
        board.update(state="loading", message="")
        self._touch()
        return True

    def _on_ranking_reply(self, weather, msg, quiet):
        board = self.ranking.setdefault(weather, _empty_board())
        if msg.get("type") == "ranking":
            raw = msg.get("entries")
            entries = [e for e in (_clean_entry(x) for x in (raw if isinstance(raw, list) else [])[:RANKING_LIMIT]) if e]
            total = msg.get("total")
            board.update(state="ready", entries=entries, total=total if _is_count(total) and total >= len(entries) else len(entries),
                         me=_clean_entry(msg.get("me")), message="", updated=self._wall())
            return
        f = _failure(msg)
        if f["code"] == "unknown_type":                              # 이 서버는 훈련 랭킹을 모른다
            self.ranking_supported = False
            f = {"code": "ranking_unsupported", "message": describe("ranking_unsupported")}
        board.update(state="unsupported" if f["code"] == "ranking_unsupported" else "failed", message=f["message"])
        if not quiet:
            self._notify(f["message"], "error")

    def submit_records(self, items, names=None):
        """내 최고 기록들을 서버에 올린다. items: 날씨마다 하나씩의 dict(SUBMIT_FIELDS), names: {날씨 id: 이름}(알림 글에 쓴다). 시작했으면 True.
        날씨마다 따로 성공하거나 실패한다. 모두 끝나면 결과를 알리고 그 날씨들의 순위표를 새로 받는다."""
        if self.submitting:
            self._notify("기록을 올리는 중입니다. 끝난 뒤에 해 주세요", "error")
            return False
        if not self.ranking_supported:
            self._notify(describe("ranking_unsupported"), "error")
            return False
        wanted, seen = [], set()
        for it in items:
            if isinstance(it, dict) and _is_weather(it.get("weather")) and it["weather"] not in seen:
                seen.add(it["weather"])
                wanted.append(it)
        if not wanted:
            self._notify("올릴 기록이 없습니다", "error")
            return False
        self.submit = {"state": "running", "total": len(wanted), "results": [], "names": dict(names or {})}
        self._touch()
        for n, it in enumerate(wanted):
            msg = {"type": "record_submit", **{k: it[k] for k in SUBMIT_FIELDS if k in it}}
            if self._request(msg, on_reply=lambda m, w=it["weather"]: self._on_record_reply(w, m)) is None:
                for rest in wanted[n:]:                                   # 연결이 없다: 남은 날씨도 올릴 수 없다
                    self._record_submit(rest["weather"], False, "not_online", describe("not_online"))
                break
        return True

    def _on_record_reply(self, weather, msg):
        if not self.submitting:
            return
        if msg.get("type") == "record_stored":
            rank, total = msg.get("rank"), msg.get("total")
            return self._record_submit(weather, True, "", "", improved=msg.get("improved") is True, rank=rank if _is_count(rank) else 0,
                                       total=total if _is_count(total) else 0, best=_clean_entry(msg.get("best")))
        f = _failure(msg)
        if f["code"] == "unknown_type":
            self.ranking_supported = False
            f = {"code": "ranking_unsupported", "message": describe("ranking_unsupported")}
        self._record_submit(weather, False, f["code"], f["message"])

    def _record_submit(self, weather, ok, code, message, **extra):
        s = self.submit
        s["results"].append({"weather": weather, "ok": ok, "code": code, "message": message, **extra})
        self._touch()
        if len(s["results"]) < s["total"]:
            return
        s["state"] = "done"
        lines = []
        for r in s["results"]:
            name = s["names"].get(r["weather"]) or r["weather"]
            if not r["ok"]:
                lines.append(f"{name}: {r['message']}")
                continue
            where = (f"{r['rank']}위" + (f" / {r['total']}명" if r["total"] else "")) if r["rank"] else "순위를 알 수 없음"
            lines.append(f"{name}: {where} " + ("(새 최고 기록)" if r["improved"] else "(서버에 이미 더 좋은 기록이 있어서 그대로입니다)"))
        everything = all(r["ok"] for r in s["results"])
        head = "훈련 기록을 올렸습니다" if everything else "훈련 기록을 모두 올리지는 못했습니다"
        self._notify(head + chr(10) + chr(10).join(lines), "info" if everything else "error")
        for r in s["results"]:
            if r["ok"]:
                self.refresh_ranking(r["weather"], quiet=True)           # 올린 뒤의 순위표

    # --- 업로드 ---

    def upload_many(self, items):
        """items: [(칸, 번들 바이트), ...]를 차례로 올린다 (한 연결에서는 하나씩만 올릴 수 있어서). 칸마다 따로 성공하거나 실패한다."""
        if self.uploading or (self.batch and self.batch["state"] == "running"):
            self._notify(describe("upload_in_progress"), "error")
            return False
        items = list(items)
        if not items:
            self._notify("올릴 모델이 없습니다", "error")
            return False
        self.batch = {"items": list(items), "results": [], "total": len(items), "state": "running"}
        self._touch()
        self._next_in_batch()
        return True

    def upload(self, slot, blob):
        """칸 하나를 올린다."""
        return self.upload_many([(slot, blob)])

    def _next_in_batch(self):
        b = self.batch
        if b is None or b["state"] != "running":
            return
        if not b["items"]:
            b["state"] = "done"
            ok = sum(1 for r in b["results"] if r["ok"])
            self._notify(f"대표 모델 {ok}개를 서버에 올렸습니다" + ("" if ok == b["total"] else f" ({b['total'] - ok}개는 올리지 못했습니다)"),
                         "info" if ok == b["total"] else "error")
            self._touch()
            return
        slot, blob = b["items"].pop(0)
        if not _is_slot(slot):
            self._record_upload_failure(slot, "bad_slot", describe("bad_slot"))
            return self._next_in_batch()
        if not isinstance(blob, (bytes, bytearray)) or not blob:
            self._record_upload_failure(slot, "invalid_size", describe("invalid_size"))
            return self._next_in_batch()
        if len(blob) > MAX_BUNDLE_BYTES:
            self._record_upload_failure(slot, "model_too_big", describe("model_too_big"))
            return self._next_in_batch()
        up = _Upload(slot, blob, self._clock())
        self.upload = up
        rid = self._request({"type": "model_upload_begin", "slot": slot, "size": up.size, "sha256": up.sha256},
                            on_reply=lambda m, up=up: self._on_upload_ready(up, m))
        if rid is None:
            self._finish_upload(False, code="not_online", message=describe("not_online"))

    def _record_upload_failure(self, slot, code, message, source=""):
        if self.batch is not None:
            self.batch["results"].append({"slot": slot, "ok": False, "code": code, "message": message, "source": source, "model": None})
        self._touch()

    def _on_upload_ready(self, up, msg):
        if up is not self.upload or up.state != "begin":
            return
        if msg.get("type") != "model_upload_ready":
            return self._finish_upload(False, **_failure(msg))
        size = msg.get("chunk_size")
        if not isinstance(size, int) or isinstance(size, bool) or not (1 <= size <= 65536):
            return self._finish_upload(False, code="protocol_error", message=describe("protocol_error"))
        up.chunk_size = size
        up.total_chunks = max(1, math.ceil(up.size / size))
        up.state = "sending"
        self._touch()

    def _feed_upload(self):
        up = self.upload
        if up is None or up.state != "sending":
            return
        while up.next_seq < up.total_chunks and self._pending_fn() < MAX_PENDING_CHUNKS:
            off = up.next_seq * up.chunk_size
            data = base64.b64encode(up.blob[off:off + up.chunk_size]).decode("ascii")
            if not self._send_fn({"type": "model_upload_chunk", "seq": up.next_seq, "data": data}):
                return self._finish_upload(False, code="not_online", message=describe("not_online"))
            up.next_seq += 1
            self._touch()
        if up.next_seq >= up.total_chunks and up.state == "sending":
            up.state = "checking"
            rid = self._request({"type": "model_upload_end"}, on_reply=lambda m, up=up: self._on_upload_result(up, m), timeout=UPLOAD_END_TIMEOUT)
            if rid is None:
                self._finish_upload(False, code="not_online", message=describe("not_online"))
            self._touch()

    def _on_upload_result(self, up, msg):
        if up is not self.upload:
            return
        t = msg.get("type")
        if t == "model_stored":
            model = {k: v for k, v in msg.items() if k not in ("type", "rid", "replaced")}
            self.models = sorted([m for m in self.models if m.get("slot") != model.get("slot")] + [model], key=lambda m: m.get("slot", 0))
            self._finish_upload(True, model=model, replaced=bool(msg.get("replaced")))
        elif t == "model_rejected":
            self._finish_upload(False, code=str(msg.get("code", "")), message=str(msg.get("message", "")), source=str(msg.get("source", "")))
        else:
            self._finish_upload(False, **_failure(msg))

    def _finish_upload(self, ok, code="", message="", source="", model=None, replaced=False):
        up = self.upload
        if up is None:
            return
        up.state = "done" if ok else "failed"
        up.result = {"ok": ok, "code": code, "message": message, "source": source, "model": model, "replaced": replaced}
        if self.batch is not None:
            self.batch["results"].append({"slot": up.slot, **up.result})
        self._touch()
        self._next_in_batch()

    def cancel_upload(self):
        """진행 중인 업로드를 취소한다 (검사가 시작된 뒤에는 서버가 취소를 받지 않는다). 칸에 남은 이전 모델은 그대로다."""
        up = self.upload
        if up is None or up.state not in ("begin", "sending"):
            return False
        if self.batch is not None:
            self.batch["items"].clear()
        self._send_fn({"type": "model_upload_cancel"})
        up.state = "failed"
        up.result = {"ok": False, "code": "cancelled", "message": "업로드를 취소했습니다", "source": "", "model": None, "replaced": False}
        if self.batch is not None:
            self.batch["results"].append({"slot": up.slot, **up.result})
            self.batch["state"] = "done"
        self._touch()
        return True

    # --- 사설방 ---

    def create_room(self, options=None, config=None):
        """방을 만들고 내가 방장이 된다. 옵션은 만들 때 한 번 정하고 바꿀 수 없다."""
        msg = {"type": "room_create"}
        if options is not None:
            msg["options"] = dict(options)
        if config is not None:
            msg["config"] = dict(config)
        return self._request(msg) is not None

    def join_room(self, code):
        code = str(code or "").strip().upper()
        if len(code) != 6 or any(c not in ROOM_CODE_ALPHABET for c in code):
            self._notify(describe("no_such_room"), "error")
            return False
        return self._request({"type": "room_join", "code": code}) is not None

    def list_rooms(self):
        return self._request({"type": "room_list"}) is not None

    def leave_room(self):
        return self._request({"type": "room_leave"}) is not None

    def set_config(self, config):
        """경기 설정을 통째로 바꾼다 (방장만). 빠진 항목은 기본으로 돌아간다."""
        return self._request({"type": "room_set", "config": dict(config)}) is not None

    def set_entry(self, slots):
        """이 방에 낼 내 대표 모델 칸들을 정한다 (통째로 바뀐다. 빈 목록이면 구경만)."""
        return self._request({"type": "room_entry", "slots": [int(s) for s in slots]}) is not None

    def start_match(self):
        """경기를 시작한다 (방장만)."""
        return self._request({"type": "room_start"}) is not None

    def _on_room_state(self, msg, req):
        self.room = {k: v for k, v in msg.items() if k not in ("type", "rid")}
        if self.room.get("state") == "open" and self.match and self.match["state"] == "running":
            pass    # 결과(match_result)나 실패(match_failed)가 곧 온다

    def _on_room_left(self, msg, req):
        self.room = None
        self.match = self.match if self.match and self.match["state"] == "done" else None

    def _on_room_closed(self, msg, req):
        self.room = None
        self._notify("방이 닫혔습니다 (오랫동안 아무 일이 없었습니다)", "info")

    def _on_room_list(self, msg, req):
        self.rooms = [r for r in msg.get("rooms", []) if isinstance(r, dict)]

    # --- 경기 ---

    def _on_match_started(self, msg, req):
        self.match = {"state": "running", "started": {k: v for k, v in msg.items() if k != "type"}}
        self._notify("경기를 계산하는 중입니다…", "info")

    def _on_match_result(self, msg, req):
        result = {k: v for k, v in msg.items() if k not in ("type", "rid")}
        self.match = {"state": "done", "started": (self.match or {}).get("started"), "result": result}
        self._save_meta(result)
        self._notify("경기가 끝났습니다", "info")

    def _on_match_failed(self, msg, req):
        code, text = str(msg.get("code", "")), str(msg.get("message", ""))
        # 서버의 message 는 코드별로 무엇을 하면 되는지 알려 주는 한국어다 (PROTOCOL.md: 모르는 code 도 message 를 그대로 보여 주면 된다)
        text = text or describe(code, fallback="경기를 계산하지 못했습니다")
        self.match = {"state": "failed", "code": code, "message": text, "started": (self.match or {}).get("started")}
        self._notify(text, "error")

    def list_matches(self):
        return self._request({"type": "match_list"}) is not None

    def _on_match_list(self, msg, req):
        self.matches = [m for m in msg.get("matches", []) if isinstance(m, dict)]

    # --- 리플레이 ---

    def replay_paths(self, match_id):
        """(리플레이 파일, 결과 정보 파일) 경로. replay_dir 가 없으면 (None, None)."""
        if not self.replay_dir or not _is_match_id(match_id):
            return None, None
        return os.path.join(self.replay_dir, f"{match_id}.mmrp"), os.path.join(self.replay_dir, f"{match_id}.json")

    def has_replay(self, match_id):
        """화면으로 볼 수 있는가: 리플레이와 결과 정보가 모두 저장돼 있다."""
        rp, mp = self.replay_paths(match_id)
        return bool(rp) and os.path.isfile(rp) and os.path.isfile(mp)

    def has_result(self, match_id):
        _, mp = self.replay_paths(match_id)
        return bool(mp) and os.path.isfile(mp)

    def _save_meta(self, result):
        _, mp = self.replay_paths(result.get("match_id"))
        if not mp:
            return
        try:
            _atomic_write(mp, json.dumps(result, ensure_ascii=False).encode("utf-8"))
            self._prune_replays()
        except OSError:
            pass            # 저장하지 못해도 경기 결과는 화면에 있다. 리플레이를 볼 때 알린다

    def _prune_replays(self):
        try:
            ids = {}
            for n in os.listdir(self.replay_dir):
                base, ext = os.path.splitext(n)
                if ext in (".mmrp", ".json") and _is_match_id(base):
                    ids[base] = max(ids.get(base, 0), os.path.getmtime(os.path.join(self.replay_dir, n)))
            for old in sorted(ids, key=ids.get)[:-KEEP_REPLAYS]:
                for ext in (".mmrp", ".json"):
                    try:
                        os.unlink(os.path.join(self.replay_dir, old + ext))
                    except OSError:
                        pass
        except OSError:
            pass

    def download_replay(self, match_id):
        """리플레이를 받아 파일로 저장한다 (replay_dir). 진행 상황은 snapshot()["replay"].
        결과 정보(그림을 그리는 데 필요한 config, seed, units)를 저장해 둔 적이 없는 경기(다른 PC, 다시 접속한 뒤의 경기)는 먼저 서버에 `match_info` 로 받아서 저장한다."""
        if not self.replay_dir:
            self._notify(describe("save_failed"), "error")
            return False
        if not _is_match_id(match_id):
            self._notify(describe("no_such_match"), "error")
            return False
        if self.downloading:
            return False
        self._replay_buf = {"data": bytearray(), "total": None, "digest": None}
        self.replay = {"match_id": match_id, "state": "downloading", "received": 0, "total": 0, "path": "", "meta_path": "", "code": "", "message": ""}
        self._touch()
        if self.has_result(match_id):
            self._request_replay_chunk()
        else:
            self._request_match_info()
        return True

    def _request_match_info(self):
        match_id = self.replay["match_id"]
        rid = self._request({"type": "match_info", "match_id": match_id}, on_reply=lambda m, mid=match_id: self._on_match_info_reply(mid, m))
        if rid is None:
            self._fail_replay("not_online")

    def _on_match_info_reply(self, match_id, msg):
        """`match_info` 의 응답: match_result 와 같은 필드 + ended_at. 결과 파일로 저장하고 리플레이를 받기 시작한다."""
        if not self.downloading or self.replay["match_id"] != match_id:
            return
        if msg.get("type") != "match_info":
            f = _failure(msg)
            return self._fail_replay(f["code"], f["message"])
        result = {k: v for k, v in msg.items() if k not in ("type", "rid")}
        if result.get("match_id") != match_id or not isinstance(result.get("units"), list) or not isinstance(result.get("config"), dict):
            return self._fail_replay("bad_replay")              # 다른 경기이거나 그림을 그릴 수 없는 정보는 저장하지 않는다
        self._save_meta(result)
        self._request_replay_chunk()

    def _request_replay_chunk(self):
        buf = self._replay_buf
        match_id = self.replay["match_id"]
        rid = self._request({"type": "replay_get", "match_id": match_id, "offset": len(buf["data"]), "length": REPLAY_CHUNK},
                            on_reply=lambda m, mid=match_id: self._on_replay_chunk(mid, m))
        if rid is None:
            self._fail_replay("not_online")

    def _on_replay_chunk(self, match_id, msg):
        if not self.downloading or self.replay["match_id"] != match_id:
            return
        if msg.get("type") != "replay_chunk":
            f = _failure(msg)
            return self._fail_replay(f["code"], f["message"])
        buf = self._replay_buf
        try:
            chunk = base64.b64decode(msg.get("data", ""), validate=True)
        except (binascii.Error, ValueError, TypeError):
            return self._fail_replay("bad_replay")
        if msg.get("offset") != len(buf["data"]) or not chunk:
            return self._fail_replay("bad_replay")
        total = msg.get("total")
        if not isinstance(total, int) or isinstance(total, bool) or not (0 < total <= MAX_REPLAY_BYTES):
            return self._fail_replay("bad_replay")
        if buf["total"] is None:
            buf["total"], buf["digest"] = total, msg.get("sha256")
        elif total != buf["total"]:
            return self._fail_replay("bad_replay")
        buf["data"] += chunk
        self.replay["received"], self.replay["total"] = len(buf["data"]), buf["total"]
        if len(buf["data"]) > buf["total"]:
            return self._fail_replay("bad_replay")
        if len(buf["data"]) == buf["total"] or msg.get("eof") is True:
            return self._finish_replay()
        self._request_replay_chunk()

    def _finish_replay(self):
        buf, match_id = self._replay_buf, self.replay["match_id"]
        data = bytes(buf["data"])
        if len(data) != buf["total"] or not isinstance(buf["digest"], str) or hashlib.sha256(data).hexdigest() != buf["digest"].lower():
            return self._fail_replay("bad_replay")
        rp, mp = self.replay_paths(match_id)
        try:
            _atomic_write(rp, data)
        except OSError:
            return self._fail_replay("save_failed")
        self._prune_replays()
        self.replay.update(state="done", path=rp, meta_path=mp if os.path.isfile(mp) else "")
        self._replay_buf = None
        self._notify("리플레이를 받았습니다" + ("" if self.replay["meta_path"] else " (이 경기의 결과 정보를 받은 적이 없어서 화면으로는 볼 수 없습니다)"),
                     "info" if self.replay["meta_path"] else "error")

    def _fail_replay(self, code, message=""):
        if self.replay is None:
            return
        self.replay.update(state="failed", code=code, message=message or describe(code))
        self._replay_buf = None
        self._notify(self.replay["message"], "error")


def _failure(msg):
    """에러 메시지(또는 model_rejected)에서 (code, message) 를 뽑는다."""
    code = str(msg.get("code", "unknown"))
    extras = {k: v for k, v in msg.items() if k not in ("type", "code", "message", "rid")}
    return {"code": code, "message": describe(code, extras, fallback=str(msg.get("message", "")))}


def _is_count(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _is_weather(v):
    return isinstance(v, str) and 1 <= len(v) <= 16 and v.isascii() and v.isidentifier()


def _num(v, default):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and abs(v) <= 100000 else default


MAX_TIMESTAMP = 4e9  # 유닉스 시각(초): 2096년까지. 지금은 약 1.78e9 라서 `_num` 의 범위(10만)로는 항상 버려졌다


def _timestamp(v):
    """기록한 시각(유닉스 초). 수가 아니거나 범위 밖이면 0.0(= 모름)."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v <= MAX_TIMESTAMP else 0.0


def _empty_board():
    return {"state": "idle", "entries": [], "total": 0, "me": None, "message": "", "updated": 0.0}


def _clean_entry(e):
    """서버가 보낸 순위표 한 줄을 검사해서 화면용 dict 로 돌려준다. 순위나 사람 이름이 올바르지 않으면 None."""
    if not isinstance(e, dict):
        return None
    rank, user = e.get("rank"), e.get("user")
    if not _is_count(rank) or rank < 1 or not isinstance(user, str) or not (1 <= len(user) <= 32) or not user.isprintable():
        return None
    name, gen = e.get("model_name"), e.get("generation")
    return {"rank": rank, "user": user, "model_name": name[:64] if isinstance(name, str) and name.isprintable() else "",
            "generation": gen if _is_count(gen) else 0, "finished": e.get("finished") is True, "time": _num(e.get("time"), -1.0),
            "distance": _num(e.get("distance"), 0.0), "recorded_at": _timestamp(e.get("recorded_at"))}


def _is_slot(v):
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 3


def _is_match_id(v):
    """경기 번호는 파일 이름으로 쓰므로 모양을 엄격히 확인한다 (경로를 벗어나지 못하게)."""
    return isinstance(v, str) and 1 <= len(v) <= 64 and all(c.isascii() and (c.isalnum() or c in "_-") for c in v)


def _atomic_write(path, data):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
