"""런처 설정: 서버 주소와 인증서 지문, 설치 폴더. 사용자 설정 폴더의 launcher.json 에 저장한다 (비밀번호 같은 비밀은 저장하지 않는다)."""
import json
import os

DEFAULT_PORT = 7979
# 공개 저장소의 자리표시자 지문. 운영하는 서버의 인증서 지문으로 바꿔 빌드한다 (지문은 비밀이 아니다. 접속하는 도중에 서버에서 받으면 의미가 없어서 런처에 박아 둔다. docs/PROTOCOL.md "암호화").
DEFAULT_FINGERPRINT = "0000000000000000000000000000000000000000000000000000000000000000"
KEYS = ("server", "fingerprint", "tls", "install_dir", "python")


def default_config_dir():
    if os.name == "nt":
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "MM")   # 짧게 둔다(윈도우 경로 길이 한도)
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share"), "machinemusume")


def parse_server(text, default_port=DEFAULT_PORT):
    """'host', 'host:port', '[::1]:port' 를 (host, port)로. 이상하면 ValueError."""
    text = (text or "").strip()
    if not text:
        raise ValueError("서버 주소가 비어 있습니다")
    host, port = text, default_port
    if text.startswith("["):
        host, closed, rest = text[1:].partition("]")
        if not closed:
            raise ValueError(f"서버 주소가 올바르지 않습니다: {text!r}")
        if rest.startswith(":"):
            port = rest[1:]
        elif rest:
            raise ValueError(f"서버 주소가 올바르지 않습니다: {text!r}")
    elif text.count(":") == 1:
        host, port = text.split(":")
    elif text.count(":") > 1:
        raise ValueError(f"IPv6 주소는 [::1]:7979 처럼 대괄호로 감싸야 합니다: {text!r}")
    try:
        port = int(port)
    except ValueError:
        raise ValueError(f"포트가 숫자가 아닙니다: {text!r}") from None
    if not host or not (1 <= port <= 65535) or any(c in host for c in " /\\"):
        raise ValueError(f"서버 주소가 올바르지 않습니다: {text!r}")
    return host, port


def format_server(host, port):
    """(host, port) 를 parse_server 가 읽는 문자열로 되돌린다. IPv6 주소는 대괄호로 감싼다."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def load(config_dir):
    try:
        with open(os.path.join(config_dir, "launcher.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: data[k] for k in KEYS if k in data} if isinstance(data, dict) else {}


def save(config_dir, data):
    os.makedirs(config_dir, exist_ok=True)
    path = os.path.join(config_dir, "launcher.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({k: data[k] for k in KEYS if k in data}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
