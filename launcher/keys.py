"""런처에 내장된 업데이트 서명 공개키. 파일 `update_public_key.txt`(16진수 64자 한 줄. 예비 키가 있으면 둘째 줄에 하나 더)에서 읽는다.

공개키는 비밀이 아니다. 서버 PC 에서 `launcher/make_update.py genkey` 로 키를 만들 때 출력되는 값을 이 파일에 적어 저장소에 넣는다.
PyInstaller 로 exe 를 만들 때 이 파일을 같이 넣어야 한다(build_exe.bat 참고).
"""
import os
import sys

from . import ed25519


def key_file():
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))   # exe 안에서는 PyInstaller 가 푼 폴더
    return os.path.join(base, "update_public_key.txt")


MAX_KEYS = 2


def load_public_key(path=None):
    """파일의 공개키. **한 줄이면 키 하나(bytes)**, **두 줄이면 (지금 키, 예비 키) 튜플**을 돌려준다(한 줄짜리 옛 파일은 지금과 똑같이 동작한다).
    목록 서명은 하나라도 맞으면 통과한다(`ed25519.verify_any`). 예비 키는 지금 키를 잃었을 때 이미 나간 exe 를 다시 나눠 주지 않으려고 미리 넣어 두는 것이다.
    **코드 갱신으로는 이 파일을 바꿀 수 없다**(코드 묶음에서 뺀다: 서명 키는 exe 에 박혀 있는 것만 믿는다). 한 줄에 16진수 64자, 최대 2줄, 같은 키를 두 번 쓰면 오류."""
    path = path or key_file()
    try:
        with open(path, "r", encoding="ascii") as f:
            lines = [line.strip() for line in f.read(400).splitlines() if line.strip()]
        found = tuple(bytes.fromhex(line) for line in lines)
    except (OSError, ValueError):
        raise SystemExit(f"업데이트 서명 공개키({path})를 읽을 수 없습니다. 런처가 올바르게 설치되지 않았습니다.") from None
    if not found or len(found) > MAX_KEYS or any(len(k) != 32 for k in found):
        raise SystemExit(f"업데이트 서명 공개키({path})의 길이나 개수가 올바르지 않습니다. (한 줄에 16진수 64자, 최대 {MAX_KEYS}줄)")
    if len(set(found)) != len(found):
        raise SystemExit(f"업데이트 서명 공개키({path})에 같은 키가 두 번 들어 있습니다.")
    return found[0] if len(found) == 1 else found
