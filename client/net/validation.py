"""아이디와 비밀번호를 서버에 보내기 전에 미리 검사한다 (빨리 알려 주려는 것이고, **최종 판단은 항상 서버**다).

규칙은 docs/PROTOCOL.md 의 "아이디와 비밀번호 규칙"과 같다 (server/accounts.py 와 일치해야 한다).
Qt 를 쓰지 않는다. 오류 메시지는 사용자에게 그대로 보여 줄 한국어 설명이다.
"""
import re
import unicodedata

ID_PATTERN = re.compile(r"[a-z0-9_]{3,16}")
PW_MIN = 8
PW_MAX = 64


def check_id(raw):
    """(정규화한 아이디, None) 또는 (None, 오류 설명). 대문자는 소문자로 바꿔 준다(서버도 대소문자를 구분하지 않는다)."""
    if not isinstance(raw, str) or not raw.strip():
        return None, "아이디를 입력해 주세요"
    uid = raw.strip()
    if not uid.isascii():
        return None, "아이디는 영문 소문자, 숫자, _ 만 쓸 수 있습니다"
    uid = uid.lower()
    if not ID_PATTERN.fullmatch(uid):
        return None, "아이디는 영문 소문자, 숫자, _ 로 3~16자여야 합니다"
    return uid, None


def check_password(raw):
    """(비밀번호, None) 또는 (None, 오류 설명). 서버처럼 NFC 로 정규화한 뒤 길이를 센다. **앞뒤 공백을 지우지 않는다**(공백도 비밀번호의 일부)."""
    if not isinstance(raw, str) or raw == "":
        return None, "비밀번호를 입력해 주세요"
    pw = unicodedata.normalize("NFC", raw)
    if not (PW_MIN <= len(pw) <= PW_MAX):
        return None, f"비밀번호는 {PW_MIN}~{PW_MAX}자여야 합니다 (지금 {len(pw)}자)"
    if any(unicodedata.category(ch) == "Cc" for ch in pw):
        return None, "비밀번호에 줄바꿈이나 탭 같은 제어 문자는 쓸 수 없습니다"
    try:
        pw.encode("utf-8")
    except UnicodeEncodeError:
        return None, "비밀번호에 쓸 수 없는 문자가 있습니다"
    return pw, None
