"""예비 인증서 파일의 지문이 exe 에 넣을 **지문 목록의 예비 자리**에 있는지 본다 (예비 지문 오타를 빌드 전에 잡는다). 지문 값은 출력하지 않는다.

    python tools/package/check_pin.py <인증서 PEM 파일> <주,예비,...>

종료 코드: 0 = 인증서의 지문이 목록의 둘째 이후(예비)에 있다 / 1 = 없다(또는 주 지문 자리에 있다) / 2 = 사용법이나 파일 오류.

서버는 예비 인증서를 갈아 끼우기 전까지 그것을 내밀지 않아서, `probe_server.py` 로는 예비 지문이 맞는지 **회전할 때까지 확인할 수 없다**(S-41 §6).
그래서 예비 인증서 파일이 있는 쪽(사용자 PC)에서 exe 를 만들 때 이 도구로 대조한다. `make_launcher.ps1 -SpareCertFile` 이 부른다.
"""
import hashlib
import os
import ssl
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from client.net.settings import SettingsError, parse_pins  # noqa: E402


def fingerprint_of_pem(path):
    with open(path, "r", encoding="ascii") as f:
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()


def main(argv):
    if len(argv) != 3:
        print("usage: check_pin.py <certificate PEM file> <primary,spare,...>", file=sys.stderr)
        return 2
    try:
        pins = parse_pins(argv[2])
        fp = fingerprint_of_pem(argv[1])
    except (SettingsError, OSError, ValueError):
        print("인증서 파일을 읽을 수 없거나 지문 목록이 올바르지 않습니다", file=sys.stderr)      # 입력값은 다시 찍지 않는다
        return 2
    if fp in pins[1:]:
        print("OK: 예비 인증서의 지문이 지문 목록의 예비 자리에 있다")
        return 0
    if fp == pins[0]:
        print("NG: 이 인증서의 지문이 주 지문 자리에 있다(예비 자리가 아니다)")
        return 1
    print("NG: 이 인증서의 지문이 지문 목록에 없다 (예비 지문을 잘못 옮겨 적었을 수 있다)")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
