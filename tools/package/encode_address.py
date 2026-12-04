"""서버 주소(host 또는 host:port)를 exe 에 넣을 **가린 토큰**으로 바꿔 한 줄로 출력한다 (make_launcher.ps1 이 부른다).

    python tools/package/encode_address.py 203.0.113.5:7979        ->  mm1.xxxxxxxx
    python tools/package/encode_address.py --fingerprint <64자 16진수>   ->  mm1.xxxxxxxx   (서버 인증서 지문)
    python tools/package/encode_address.py --fingerprint <주 지문>,<예비 지문>   ->  mm1.xxxxxxxx   (예비 지문은 쉼표로 잇고 모두 합쳐 최대 4개)

가림막(common/addrcode.py)은 암호화가 아니다: 화면, 로그, 설정 파일, exe 안의 글자열 찾기(`strings`)로는 주소가 보이지 않게 할 뿐이다.
주소는 저장소에 두지 않는다. 이 스크립트의 인자와 출력은 빌드하는 PC 의 터미널에만 남는다.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from common import addrcode  # noqa: E402
from launcher import config  # noqa: E402
from client.net import settings  # noqa: E402


def main(argv):
    if len(argv) == 3 and argv[1] == "--fingerprint":              # 서버 인증서 지문(SHA-256 16진수 64자)도 같은 방법으로 가린다
        try:
            pins = settings.normalize_pins(argv[2])                  # 지문 하나, 또는 `주,예비,...`: 소문자로 바꾸고 중복을 합친다
        except settings.SettingsError:
            print("서버 인증서 지문은 16진수 64자여야 합니다 (예비 지문은 쉼표로 잇고 모두 합쳐 최대 4개)", file=sys.stderr)   # 입력값은 다시 찍지 않는다
            return 2
        print(addrcode.encode(pins))
        return 0
    if len(argv) != 2:
        print("usage: encode_address.py host[:port] | encode_address.py --fingerprint <64 hex>", file=sys.stderr)
        return 2
    try:
        config.parse_server(argv[1])
        print(addrcode.encode(argv[1]))
    except ValueError:
        print("서버 주소가 올바르지 않습니다 (host 또는 host:port)", file=sys.stderr)   # 입력값은 다시 찍지 않는다
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
