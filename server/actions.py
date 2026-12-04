"""로비 코어(hub.py, lobby.py)가 돌려주는 '해야 할 일'의 종류. 코어는 소켓/스레드/디스크를 모르고 이것만 돌려준다.
껍데기(machine_server.py)가 실제로 한다.

    Send / Close      메시지를 보낸다 / 연결을 닫는다 (Send 들을 먼저 내보낸 뒤 닫는다)
    LoginJob          로그인 해시 계산 (스레드)  -> hub.finish_login
    UploadJob         대표 모델(사용자의 한 칸) 검증(워커) + 저장(스레드) -> hub.finish_upload
    DeleteModelJob    대표 모델 한 칸 삭제(스레드)    -> hub.finish_delete
    ReadModelJob      대표 모델 한 칸의 한 구간 읽기(스레드) -> hub.finish_model_read
    RecordJob         훈련 랭킹 기록 저장(스레드)    -> hub.finish_record
    MatchJob          경기 계산(워커)           -> hub.finish_match
"""
from typing import Any, NamedTuple


class Send(NamedTuple):
    conn_id: int
    msg: dict


class Close(NamedTuple):
    """Send 들을 먼저 내보낸 뒤 이 연결을 닫는다. Hub 는 이미 이 연결을 잊었다."""
    conn_id: int


class LoginJob(NamedTuple):
    """느린 작업 요청. accounts.login_or_register(user_id, password, now=벽시계, allow_create=...) 를
    스레드에서 돌린 뒤 finish_login(job, 결과, now) 로 알려 준다."""
    conn_id: int
    addr: str
    user_id: str
    password: str
    allow_create: bool
    rid: Any


class UploadJob(NamedTuple):
    """받은 번들을 워커로 검증하고, 통과하면 대표 모델로 저장한 뒤 finish_upload(job, outcome, now) 로 알려 준다.
    outcome: {"kind": "stored", "info": 메타, "replaced": bool} | {"kind": "rejected", "error": {source, code, message}}
             | {"kind": "unavailable", "message": 설명} | {"kind": "failed", "code": 워커 오류 코드, "message": 설명}"""
    conn_id: int
    user: str
    slot: int
    blob: bytes
    sha256: str
    rid: Any


class DeleteModelJob(NamedTuple):
    """대표 모델의 그 칸을 지우고 finish_delete(job, existed, now) 로 알려 준다. existed: 있었으면 True, 없었으면 False, 지우지 못했으면 None."""
    conn_id: int
    user: str
    slot: int
    rid: Any


class ReadModelJob(NamedTuple):
    """대표 모델의 그 칸에서 [offset, offset+length) 구간을 읽고 finish_model_read(job, result, now) 로 알려 준다.
    result: (번들 전체 크기, 번들 전체의 sha256, 바이트) | None(그 칸에 모델이 없음) | False(읽지 못함: 디스크 오류).
    바이트가 비어 있으면 offset 이 그 사이 더 작아진 번들의 크기 이상이라는 뜻이다(읽는 사이에 덮어쓴 경우)."""
    conn_id: int
    user: str
    slot: int
    offset: int
    length: int
    rid: Any


class RecordJob(NamedTuple):
    """훈련 랭킹 기록(records.validate 를 통과한 것)을 저장하고 finish_record(job, result, now) 로 알려 준다.
    result: records.RecordStore.submit 의 결과 {"improved", "rank", "total", "best"} | False(저장하지 못함: 디스크 오류)."""
    conn_id: int
    user: str
    record: dict
    rid: Any


class MatchJob(NamedTuple):
    """방의 경기를 워커로 계산하고 finish_match(job, outcome, now) 로 알려 준다.
    users: 시작할 때 방에 있던 사람들(결과를 받을 사람). entries: 출전하는 모델 [(사용자, 칸), ...] 이고 이 순서가 라인 번호다(봇은 그 뒤).
    spec 은 워커의 run_match 요청의 spec(seed, config, replay_hz, options).
    outcome: {"ok": True, "summary": 워커 결과 요약(seed, config, options, units(user, slot, bot_id, name 포함), ranking(라인 번호), time_used),
              "replay": 바이트, "wall": 끝난 시각(벽시계)}
             | {"ok": False, "code": ..., "message": ...}"""
    match_id: str
    room: str
    users: tuple
    entries: tuple
    spec: dict
