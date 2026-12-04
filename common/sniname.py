"""서버 인증서 지문에서 TLS 접속 이름(SNI)을 만든다. 표준 라이브러리만 쓴다.

**왜**: 인터넷 전체를 훑는 검색 서비스(Censys, Shodan 같은 것)는 IP 로 접속해서(이름 없이) 서버가 내미는 인증서의 지문을 모아 두고, 그 지문으로 서버를 찾게 해 준다.
서버가 **정해진 이름으로 접속한 것만 받으면**(이름이 없거나 틀리면 인증서를 보내기 전에 연결을 닫는다) 그 서비스는 인증서를 얻지 못해서 지문으로는 이 서버를 찾을 수 없다.
이름은 접속할 때 TLS 확장(SNI)으로 보낸다. 지문 고정으로 서버를 확인하는 우리 클라이언트는 주소나 이름으로 서버를 확인하지 않으므로, 어떤 이름을 보내도 접속에 문제가 없다.

**어떻게**: 이름은 서버 인증서의 SHA-256 지문에서 정한다. 서버도 자기 지문을 알고, 클라이언트와 런처도 지문을 이미 알고 있어서 **따로 설정하거나 전달할 값이 없다.**

    sni_for("3f9a1c20...")      # "mm-" + 지문에서 만든 32자 + ".invalid"  (.invalid 는 실제로는 없는 최상위 이름이다: RFC 2606)

**한계 (중요)**: 이 이름은 **지문을 아는 사람이면 누구나 계산할 수 있다.** 지문이 저장소(`client/net/settings.py`의 `DEFAULT_FINGERPRINT`)나 git 기록에 있으면 그 사람도 이름을 안다.
그래서 이 문은 **인증서를 새로 만들고 새 지문을 저장소 밖에서만 전달할 때** 의미가 있다(exe 를 만들 때 `-Fingerprint`). 이름을 알아도 서버 IP 를 모르면 이름으로 접속할 서버가 없다:
이름을 아는 사람이 IPv4 전체를 그 이름으로 직접 훑어야 한다(우연히 색인되지는 않는다).
이름은 **접속하는 사람(사용자)에게는 숨기지 못한다**: 사용자는 `netstat` 으로 어차피 서버 IP 를 본다. 이것은 "IP 를 모르는 사람이 지문으로 IP 를 찾는 길"을 막는 것이다.

**이 파일은 런처 쪽에도 같은 내용으로 있어야 한다**(서버 PC 담당 `launcher/sniname.py`): 런처 코드 갱신은 `launcher/` 와 `launcher_gui/` 만 싣고 `common/` 은 싣지 않아서, 이미 나간 exe 의 `common/` 에는
이 파일이 없다(`common/addrcode.py` 와 같은 사정). `common/test_sniname.py` 가 복사본이 있으면 같은지 본다.
"""
import hashlib
import re

PREFIX = "mm-"
SUFFIX = ".invalid"
_SALT = b"machinemusume/sni/v1\0"
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


def sni_for(fingerprint):
    """서버 인증서 지문(SHA-256, 16진수 64자. 대소문자와 앞뒤 공백은 가리지 않는다)에서 만든 접속 이름. 지문의 모양이 올바르지 않으면 ValueError."""
    if not isinstance(fingerprint, str):
        raise ValueError("지문은 글자여야 합니다")
    fp = fingerprint.strip().lower()
    if not _FINGERPRINT.fullmatch(fp):
        raise ValueError("지문은 16진수 64자여야 합니다")
    return PREFIX + hashlib.sha256(_SALT + fp.encode("ascii")).hexdigest()[:32] + SUFFIX
