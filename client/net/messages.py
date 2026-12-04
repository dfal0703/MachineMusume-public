"""서버 에러 코드와 연결 실패 이유를 사용자에게 보여 줄 한국어로 바꾼다. Qt 를 쓰지 않는다.

docs/PROTOCOL.md 는 "`code` 로 분기하고 `message` 는 표시용으로만 쓰며 문구는 바뀔 수 있다"고 정했다.
그래서 서버가 보낸 문구에 기대지 않고 **코드별 문구를 여기서 정한다.** 모르는 코드는 서버의 문구를 그대로 보여 준다.

연결 계층(connection.py)이 만드는 코드: connect_failed, tls_failed, pin_mismatch, hello_timeout, connection_closed, ping_timeout.
"""
from common import addrcode

# 서버가 보내는 코드 (PROTOCOL.md 의 에러 코드 표). 문구에는 {필드} 자리가 있을 수 있다.
_TEXT = {
    "invalid_id": "아이디는 영문 소문자, 숫자, _ 로 3~16자여야 합니다",
    "invalid_password": "비밀번호는 8~64자여야 하고 제어 문자는 쓸 수 없습니다",
    "wrong_password": "비밀번호가 틀렸습니다. 이미 있는 아이디입니다 (새 계정을 만들려던 거라면 다른 아이디를 쓰세요)",
    "too_many_failures": "비밀번호를 너무 많이 틀려서 로그인이 막혔습니다. {retry_after}초 뒤에 다시 시도해 주세요 (같은 공유기를 쓰는 사람과 함께 적용됩니다)",
    "register_limited": "새 계정을 만들 수 없습니다 (서버가 새 가입을 닫았거나, 같은 곳에서 가입이 너무 잦거나, 계정이 가득 찼습니다). 이미 있는 계정으로는 로그인할 수 있습니다",
    "server_busy": "서버가 접속자가 가득 차서 받지 못합니다. 잠시 뒤에 다시 시도해 주세요",
    "unsupported_version": "이 클라이언트는 서버와 통신 규칙(버전)이 맞지 않습니다. 클라이언트를 업데이트해야 합니다",
    "login_timeout": "시간 안에 로그인하지 않아 서버가 연결을 닫았습니다",
    "idle_timeout": "오랫동안 응답이 없어 서버가 연결을 닫았습니다",
    "internal_error": "서버 내부 오류입니다. 잠시 뒤에 다시 시도해 주세요. 계속되면 서버 관리자에게 알려 주세요",
    # 클라이언트 버그를 뜻하는 코드. 사용자가 할 수 있는 일이 없으므로 개발자에게 알리라고 한다.
    "bad_frame": "클라이언트와 서버의 통신 형식이 어긋났습니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "bad_json": "클라이언트와 서버의 통신 형식이 어긋났습니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "bad_message": "클라이언트가 잘못된 요청을 보냈습니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "unknown_type": "클라이언트가 서버가 모르는 요청을 보냈습니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "already_logged_in": "이미 로그인된 연결입니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "too_many_errors": "오류가 너무 많이 쌓여 서버가 연결을 닫았습니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "busy": "이전 로그인을 처리하는 중입니다. 잠시 뒤에 다시 시도해 주세요",
    "not_logged_in": "로그인하지 않은 연결입니다 (클라이언트 오류). 개발자에게 알려 주세요",
    # ---- 대표 모델 업로드 (서버 PC 의 PROTOCOL.md "대표 모델 (업로드)") ----
    "bad_slot": "대표 모델 칸은 1~3번이어야 합니다",
    "invalid_size": "모델 파일의 크기가 올바르지 않습니다 (1바이트 이상 16MiB 이하여야 합니다)",
    "upload_in_progress": "이미 모델을 올리는 중입니다. 끝나기를 기다리거나 취소한 뒤에 다시 올려 주세요",
    "uploads_busy": "지금은 서버가 업로드를 더 받을 수 없습니다. 잠시 뒤에 다시 올려 주세요",
    "storage_full": "서버의 대표 모델 저장 공간이 부족합니다. 다른 칸을 덮어쓰거나 지우면 공간이 납니다. 계속되면 서버 관리자에게 알려 주세요",
    "no_upload": "진행 중인 업로드가 없습니다. 처음부터 다시 올려 주세요",
    "bad_chunk": "업로드 데이터가 올바르지 않아 업로드를 취소했습니다. 처음부터 다시 올려 주세요",
    "checksum_mismatch": "서버가 받은 데이터가 보낸 것과 다릅니다(검증 값이 다름). 업로드를 취소했습니다. 처음부터 다시 올려 주세요",
    "upload_timeout": "업로드가 너무 오래 걸려 서버가 취소했습니다. 처음부터 다시 올려 주세요",
    "worker_unavailable": "모델을 검사하고 경기를 계산하는 서버의 작업 프로그램에 연결할 수 없습니다. 잠시 뒤에 다시 시도해 주세요. 계속되면 서버 관리자에게 알려 주세요",
    "worker_failed": "서버가 모델을 처리하지 못했습니다. 잠시 뒤에 다시 시도해 주세요. 계속되면 서버 관리자에게 알려 주세요",
    "no_model_in_slot": "그 칸에 대표 모델이 없습니다. 모델을 올리거나 출전에서 빼 주세요",
    # ---- 클라이언트 업데이트 (런처가 쓴다. docs/PROTOCOL.md "클라이언트 업데이트") ----
    "no_update": "이 서버는 업데이트를 제공하지 않습니다. 업데이트 없이 진행합니다",
    "no_such_file": "업데이트 목록이 바뀌었거나 요청이 잘못됐습니다. 처음부터 다시 확인해 주세요",
    "update_limit": "이 연결로 받을 수 있는 업데이트 양을 넘었습니다. 다시 접속해서 이어 받아 주세요",
    # ---- 사설방 ----
    "already_in_room": "이미 방에 들어가 있습니다. 먼저 방을 나가 주세요",
    "not_in_room": "방에 들어가 있지 않습니다. 방에 다시 들어가 주세요",
    "no_such_room": "그 코드의 방이 없습니다. 코드를 다시 확인해 주세요 (방이 닫혔을 수도 있습니다)",
    "room_full": "방이 가득 찼습니다",
    "room_limit": "지금은 서버가 방을 더 만들 수 없습니다. 잠시 뒤에 다시 만들어 주세요",
    "room_not_open": "열려 있지 않은 방입니다. 방장이 방을 '열린 방'으로 만들어야 입장할 수 있습니다",
    "room_running": "경기를 계산하는 중인 방입니다. 경기가 끝나기를 기다려 주세요",
    "not_host": "방장만 할 수 있습니다",
    "options_locked": "방 옵션은 방을 만든 뒤에 바꿀 수 없습니다. 다르게 하려면 새 방을 만들어 주세요",
    "bad_room_options": "방 옵션이 올바르지 않습니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "bad_room_kind": "서버에는 사설방만 있습니다. 훈련장은 이 PC에서 합니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "bad_lanes": "라인 수는 1~16이어야 합니다",
    "bad_models_per_player": "개인당 출전 가능 모델 수는 1~3이어야 합니다",
    "bad_open": "방을 열지 말지 값이 올바르지 않습니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "bad_bots": "봇 목록이 올바르지 않습니다 (클라이언트 오류). 개발자에게 알려 주세요",
    "unknown_bot": "없는 봇입니다. 봇 목록에서 골라 주세요",
    "too_many_models": "이 방에서 낼 수 있는 모델 수를 넘었습니다",
    "duplicate_entry": "같은 칸의 모델을 두 번 낼 수 없습니다",
    "duplicate_model": "이 서버는 아직 같은 모델을 한 방에 한 번만 낼 수 있게 되어 있습니다 (칸이나 이름, 세대가 달라도 내용이 같으면 같은 모델입니다). 다른 모델을 골라 주세요. "
                       "(사설방에서는 같은 모델을 여러 번 낼 수 있도록 바뀌었습니다. 서버가 새 버전이 되면 됩니다)",
    "empty_lineup": "출전하는 모델도 봇도 없어서 시작할 수 없습니다. 모델을 내거나 봇을 넣어 주세요",
    "too_many_units": "출전하는 모델과 봇을 합친 수가 라인 수보다 많습니다. 줄여 주세요",
    "models_too_large": "출전한 모델들의 크기를 합친 것이 한도(32MiB)를 넘어 시작할 수 없습니다. 출전하는 모델을 줄여 주세요",
    "too_many_matches": "지금 서버에서 진행 중인 경기가 너무 많습니다. 잠시 뒤에 다시 시작해 주세요",
    # ---- 경기와 리플레이 ----
    "no_such_match": "그 경기 기록이 없습니다 (참가하지 않았거나, 보관 기간이 지나 지워졌습니다)",
    "bad_range": "리플레이를 받을 구간이 올바르지 않습니다 (클라이언트 오류). 개발자에게 알려 주세요",
    # ---- 훈련 랭킹 (제안: docs/collab/client-to-server.md C-35) ----
    "bad_record": "서버가 이 기록을 받지 않았습니다 (기록의 모양이 올바르지 않습니다). 클라이언트 오류일 수 있으니 개발자에게 알려 주세요",
    "record_conditions": "공식 조건(트랙 길이와 제한 시간이 경기의 기본값)이 아닌 판의 기록이라 서버가 받지 않았습니다",
    "record_limited": "기록을 너무 자주 올렸습니다. 잠시 뒤에 다시 올려 주세요",
    "bad_weather": "알 수 없는 날씨입니다. 목록에서 골라 주세요",
    # 로비 계층(lobby.py)이 만드는 코드
    "ranking_unsupported": "이 서버는 아직 훈련 랭킹을 지원하지 않습니다 (서버가 새 버전이 되면 쓸 수 있습니다). 이 PC의 기록은 그대로 남아 있어서 나중에 올릴 수 있습니다",
    "not_online": "서버에 연결되어 있지 않습니다",
    "bad_replay": "받은 리플레이가 서버가 보낸 것과 다릅니다(손상됨). 다시 받아 주세요",
    "model_fetch_unsupported": "이 서버는 아직 서버에 올린 모델을 불러오는 기능을 지원하지 않습니다 (서버가 새 버전이 되면 쓸 수 있습니다)",
    "bad_model_download": "서버에서 받은 모델이 서버가 보낸 것과 다릅니다(손상됨). 다시 불러와 주세요",
    "save_failed": "파일로 저장하지 못했습니다",
    "model_too_big": "모델 파일이 서버가 받을 수 있는 크기(16MiB)보다 큽니다",
    "no_result": "이 경기의 결과 정보를 받은 적이 없어서 화면으로 보여 줄 수 없습니다 (경기가 끝날 때 접속해 있어야 합니다)",
    # 연결 계층이 만드는 코드
    "connect_failed": "서버에 연결하지 못했습니다. 주소와 포트를 확인하고, 서버가 켜져 있는지 확인해 주세요",
    "tls_failed": "보안 연결(TLS)을 맺지 못했습니다. 서버 주소가 맞는지 확인해 주세요",
    "pin_mismatch": ("서버 인증서가 예상과 다릅니다. 연결을 끊었고 비밀번호는 보내지 않았습니다. "
                     "다른 서버에 접속했거나 중간에서 가로채려는 것일 수 있습니다. 서버 관리자가 인증서를 새로 만든 것이라면 "
                     "믿을 수 있는 경로로 새 지문을 받아 '고급'에 입력하세요"),
    "hello_timeout": "서버가 응답하지 않습니다. 주소가 맞는지, 서버가 이 프로그램용인지 확인해 주세요",
    "response_timeout": "서버가 로그인에 응답하지 않습니다. 잠시 뒤에 다시 시도해 주세요",
    "protocol_error": "서버가 예상하지 못한 메시지를 보냈습니다. 이 프로그램용 서버인지 확인해 주세요",
    "client_error": "클라이언트 내부 오류입니다. 개발자에게 알려 주세요",
    "connection_closed": "서버가 연결을 닫았습니다",
    "ping_timeout": "서버가 응답하지 않습니다",
}


def describe(code, data=None, fallback=""):
    """에러 코드 -> 사용자에게 보여 줄 문구. data 는 서버가 보낸 추가 필드(retry_after 등)나 연결 계층의 정보다."""
    data = data or {}
    text = _TEXT.get(code)
    if text is None:
        return fallback or f"알 수 없는 오류입니다 ({code})"
    try:
        out = text.format(**{k: _plain(v) for k, v in data.items()})
    except (KeyError, IndexError, ValueError):
        out = text.replace("{retry_after}", "잠시")  # 필드가 빠진 서버 응답에 대비
    # pin_mismatch 의 지문(expected, actual)은 문구에 넣지 않는다: 지문은 주소처럼 화면과 로그에 드러내지 않는다 (지문으로 서버를 찾을 수 있다)
    if code in ("connect_failed", "tls_failed") and data.get("detail"):
        out += f"\n({addrcode.mask_text(data['detail'])})"
    if code == "tls_failed" and "EOF" in str(data.get("detail", "")):
        # 서버가 인증서도 보내지 않고 연결을 닫았다. 접속 이름(SNI)을 요구하는 서버가 우리 이름을 받아 주지 않은 경우일 수 있다(프로그램이나 서버 지문이 옛것).
        out += "\n서버가 연결을 바로 닫았습니다. 프로그램이 옛 버전이거나 서버 인증서 지문이 옛것일 수 있습니다. 런처로 업데이트한 뒤 다시 시도해 주세요"
    if code == "no_model_in_slot":
        if _is_count(data.get("slot")):
            out = f"{data['slot']}번 칸에 대표 모델이 없습니다. 모델을 올리거나 출전에서 빼 주세요"
        if isinstance(data.get("user"), str) and data["user"]:
            out = f"{data['user']} 님의 {out}"
    if code == "models_too_large" and _is_count(data.get("total")) and _is_count(data.get("limit")):
        out += f"\n(지금 {_mib(data['total'])}, 한도 {_mib(data['limit'])})"
    return out


def _is_count(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _mib(n):
    return f"{n / (1024 * 1024):.1f}MiB"


def _plain(v):
    """retry_after 같은 숫자를 올려서 정수 초로 보여 준다."""
    if isinstance(v, float):
        return str(int(v) + (0 if v == int(v) else 1))
    return str(v)
