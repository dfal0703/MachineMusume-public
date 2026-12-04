"""서버 인증서 지문 목록(핀). `지문` 또는 `주,예비,...`(쉼표로 구분).

**규칙은 클라이언트(`client/net/settings.py` 의 `parse_pins`)와 같다**(`launcher/test_pins.py` 가 같은 입력에 같은 결과인지 본다):
- 각 지문은 콜론과 공백을 지우고 소문자로 바꾼 **16진수 64자**(SHA-256). openssl 이 `AA:BB:..` 로 보여 주므로 콜론을 받아 준다.
- 같은 지문은 하나로 합치고, **최대 4개**. 비어 있거나 하나라도 올바르지 않으면 ValueError.
- **첫 번째가 주 지문**이고 접속 이름(SNI)은 그것에서 만든다. 서버가 내민 인증서의 지문이 **목록 중 하나라도** 같으면 통과한다(예비 인증서로 갈아도 exe 를 다시 나눠 주지 않으려는 것).
표준 라이브러리 중 `re` 만 쓴다.
"""
import re

MAX_PINS = 4
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


def normalize_fingerprint(text):
    """지문 하나 -> 소문자 16진수 64자. 틀리면 ValueError."""
    if not isinstance(text, str):
        raise ValueError("인증서 지문은 문자열이어야 합니다")
    fp = re.sub(r"[\s:]", "", text).lower()
    if not _FINGERPRINT.fullmatch(fp):
        raise ValueError("인증서 지문은 16진수 64자(SHA-256)여야 합니다")
    return fp


def parse_pins(text):
    """`지문` 또는 `지문,지문,...` -> 정규화한 지문 튜플(첫 번째가 주 지문). 중복은 합친다. 하나도 없거나 틀리거나 4개를 넘으면 ValueError."""
    if not isinstance(text, str):
        raise ValueError("인증서 지문은 문자열이어야 합니다")
    pins = []
    for part in text.split(","):
        if not part.strip():
            continue
        fp = normalize_fingerprint(part)
        if fp not in pins:
            pins.append(fp)
    if not pins:
        raise ValueError("인증서 지문은 16진수 64자(SHA-256)여야 합니다")
    if len(pins) > MAX_PINS:
        raise ValueError(f"인증서 지문은 최대 {MAX_PINS}개까지 쓸 수 있습니다")
    return tuple(pins)


def normalize_pins(text):
    """`parse_pins` 의 결과를 쉼표로 이은 글."""
    return ",".join(parse_pins(text))
