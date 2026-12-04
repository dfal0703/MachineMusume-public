"""서버 접속 설정과 클라이언트 설정 파일. Qt 를 쓰지 않는다.

서버 주소(host)는 저장소에 적혀 있지 않고 **사용자가 직접 입력**한다 (서버 PC 의 방침, S-6).
**서버 주소는 화면과 파일에 그대로 드러내지 않는다** (`common/addrcode.py`): 설정 파일에는 가려서(`host_enc`) 쓰고, 로그인 화면은 저장된 주소를 보여 주지 않는다
(`ServerSettings.hidden`). 같은 PC(루프백)의 개발용 서버는 가리지 않는다. 이것은 눈에 띄는 노출을 막는 것이지 암호화가 아니다(addrcode 의 설명).
인증서 지문(fingerprint)은 믿을 수 있는 경로(이 저장소의 docs/collab/server-to-client.md S-6)에서 받은 값을 기본으로 쓴다.
**접속 도중에 서버에게서 지문을 받아 쓰지 않는다** (지문 고정의 의미가 없어진다, docs/PROTOCOL.md "암호화").
**포트와 지문도 주소처럼 화면과 파일에 그대로 드러내지 않는다**: 지문으로 인터넷 스캔 기록에서 서버를 찾을 수 있고, 포트는 주소와 함께 서버의 위치를 이룬다(기본 포트는 이 저장소에 공개돼 있어서 번호 자체를 숨기는 것은 아니고 파일에 눈에 띄게 남기지 않는 것이다). 설정 파일에는 가려서(`port_enc`, `fingerprint_enc`) 쓰고,
로그인 화면은 저장된 지문을 보여 주지 않으며(`ServerSettings.hidden`), 런처는 가린 값(`MM_FINGERPRINT_ENC`)으로 넘긴다. 옛 설정의 평문 `port`, `fingerprint` 도 읽고 시작할 때 가려서 다시 쓴다.

설정 파일(JSON)은 사용자 설정 폴더에 둔다. **비밀번호는 저장하지 않는다.** 아이디(마지막으로 쓴 것)와 서버 설정만 저장한다.

    Windows  %APPDATA%\\MachineMusume\\client.json
    그 밖     $XDG_CONFIG_HOME/machinemusume/client.json (없으면 ~/.config/machinemusume/client.json)
    환경 변수 MACHINEMUSUME_CONFIG_DIR 로 폴더를 바꿀 수 있다 (시험과 개발용)

    {"server": {"host_enc": "mm2.<가린 주소>", "port_enc": "mm2.<가린 포트>", "fingerprint_enc": "mm2.<가린 지문>", "tls": true}, "last_id": "alice"}
    (루프백 주소는 {"host": "127.0.0.1", "port": 7979, "fingerprint": "<64자 16진수>", ...}. 옛 설정의 평문 "host", "port", "fingerprint" 도 읽고, 시작할 때 가려서 다시 쓴다)
"""
import json
import os
import re
import tempfile
from dataclasses import dataclass, field, replace

from common import addrcode

DEFAULT_PORT = 7979
# 실서버 인증서의 SHA-256 지문 (docs/collab/server-to-client.md S-6). 서버 PC 가 인증서를 다시 만들면 바뀌고,
# 그때는 이 값도 새 지문으로 바꿔 배포해야 한다 (바뀐 줄 모르면 모든 클라이언트가 "지문 불일치"로 접속하지 못한다).
DEFAULT_FINGERPRINT = "0000000000000000000000000000000000000000000000000000000000000000"
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")

_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_HOST = re.compile(r"[A-Za-z0-9.\-]{1,253}")
_IPV6 = re.compile(r"[0-9A-Fa-f:.]{2,45}")


class SettingsError(ValueError):
    """설정 값이 잘못됐다. 메시지는 사용자에게 그대로 보여 줄 수 있는 한국어 설명이다."""


def normalize_fingerprint(text):
    """지문을 소문자 16진수 64자로 바꾼다. 콜론, 공백은 지워 준다 (openssl 이 `AA:BB:..` 로 보여 주므로). 틀리면 SettingsError."""
    if not isinstance(text, str):
        raise SettingsError("인증서 지문은 문자열이어야 합니다")
    fp = re.sub(r"[\s:]", "", text).lower()
    if not _FINGERPRINT.fullmatch(fp):
        raise SettingsError("인증서 지문은 16진수 64자(SHA-256)여야 합니다")
    return fp


MAX_PINS = 4


def parse_pins(text):
    """`지문` 또는 `지문,지문,...`(쉼표로 구분) -> 정규화한 지문 튜플. **첫 번째가 주 지문**이고 나머지는 예비 지문이다.

    예비 지문은 서버가 인증서를 예비 것으로 갈아도 exe 를 다시 나눠 주지 않으려고 미리 넣어 두는 것이다. 접속은 이 중 하나라도 맞으면 된다.
    중복은 합치고, 최대 MAX_PINS 개. 하나도 없거나 틀리면 SettingsError.
    """
    if not isinstance(text, str):
        raise SettingsError("인증서 지문은 문자열이어야 합니다")
    pins = []
    for part in text.split(","):
        if not part.strip():
            continue
        fp = normalize_fingerprint(part)
        if fp not in pins:
            pins.append(fp)
    if not pins:
        raise SettingsError("인증서 지문은 16진수 64자(SHA-256)여야 합니다")
    if len(pins) > MAX_PINS:
        raise SettingsError(f"인증서 지문은 최대 {MAX_PINS}개까지 쓸 수 있습니다")
    return tuple(pins)


def normalize_pins(text):
    """`parse_pins` 의 결과를 쉼표로 이은 글. 지문이 하나면 `normalize_fingerprint` 와 같다."""
    return ",".join(parse_pins(text))


def parse_address(text, default_port=DEFAULT_PORT):
    """사용자가 입력한 서버 주소 -> (host, port). 형식: `host`, `host:포트`, `[IPv6]`, `[IPv6]:포트`. 틀리면 SettingsError."""
    if not isinstance(text, str):
        raise SettingsError("서버 주소를 입력해 주세요")
    s = text.strip()
    if not s:
        raise SettingsError("서버 주소를 입력해 주세요")
    port = default_port
    if s.startswith("["):
        end = s.find("]")
        if end < 0:
            raise SettingsError("서버 주소의 [ ] 가 닫히지 않았습니다")
        host, rest = s[1:end], s[end + 1:]
        if rest:
            if not rest.startswith(":"):
                raise SettingsError("서버 주소 형식이 틀렸습니다 (예: [::1]:7979)")
            port = rest[1:]
        if not _IPV6.fullmatch(host) or ":" not in host:
            raise SettingsError("IPv6 주소 형식이 틀렸습니다")
    else:
        if s.count(":") > 1:
            raise SettingsError("IPv6 주소는 [ ] 로 감싸 주세요 (예: [::1]:7979)")
        host, colon, p = s.partition(":")
        if colon:
            port = p
        if not _HOST.fullmatch(host):
            raise SettingsError("서버 주소에는 영문, 숫자, 점, 하이픈만 쓸 수 있습니다")
    if isinstance(port, str):
        if not port.isascii() or not port.isdigit():
            raise SettingsError("포트는 숫자여야 합니다")
        port = int(port)
    if not (1 <= port <= 65535):
        raise SettingsError("포트는 1~65535 여야 합니다")
    return host, port


@dataclass(frozen=True)
class ServerSettings:
    host: str = ""                      # 비어 있으면 아직 정하지 않은 것 (로그인 화면에서 입력받는다)
    port: int = DEFAULT_PORT
    fingerprint: str = DEFAULT_FINGERPRINT   # 지문 하나, 또는 `주,예비,...` (쉼표로 이은 글). 만들 때 정규화된다. 개별 지문은 `pins`
    tls: bool = True                    # 끄는 것은 같은 PC(루프백)의 개발용 서버에만 허용한다

    def __post_init__(self):
        if not isinstance(self.host, str) or (self.host and not (_HOST.fullmatch(self.host) or _IPV6.fullmatch(self.host))):
            raise SettingsError("서버 주소(host)가 올바르지 않습니다")
        if isinstance(self.port, bool) or not isinstance(self.port, int) or not (1 <= self.port <= 65535):
            raise SettingsError("포트는 1~65535 여야 합니다")
        if not isinstance(self.tls, bool):
            raise SettingsError("tls 는 참/거짓이어야 합니다")
        object.__setattr__(self, "fingerprint", normalize_pins(self.fingerprint))
        if not self.tls and self.host not in LOOPBACK_HOSTS:
            # 비밀번호가 인터넷에서 평문으로 오가는 것을 막는다. 서버도 --no-tls 는 루프백에만 연다 (PROTOCOL.md)
            raise SettingsError("TLS 없는 접속은 같은 PC(127.0.0.1)의 개발용 서버에만 쓸 수 있습니다")

    @property
    def hidden(self):
        """화면과 파일에 그대로 드러내지 말아야 하는 주소인가: 정해져 있고 같은 PC(루프백)가 아니다."""
        return bool(self.host) and self.host.lower() not in LOOPBACK_HOSTS

    @property
    def address(self):
        """사람이 읽는 주소: `host:port` (IPv6 는 [host]:port)."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}" if self.host else ""

    @property
    def pins(self):
        """믿는 서버 인증서 지문들(주 지문이 첫 번째). 접속한 서버의 지문이 이 중 하나와 같아야 한다."""
        return tuple(self.fingerprint.split(","))

    @property
    def short_fingerprint(self):
        return self.pins[0][:12]

    def with_address(self, text):
        """입력한 주소 문자열로 host, port 를 바꾼 새 설정. 틀리면 SettingsError. 포트를 생략하면 기본 포트(7979)다."""
        host, port = parse_address(text)
        return replace(self, host=host, port=port)


@dataclass(frozen=True)
class ClientConfig:
    server: ServerSettings = field(default_factory=ServerSettings)
    last_id: str = ""                   # 마지막으로 로그인한 아이디 (입력란을 미리 채우는 용도)
    problems: tuple = ()                # 파일을 읽다가 무시한 부분의 설명 (화면에 알릴 수 있다)

    def to_json(self):
        s = self.server
        if s.hidden:                                                # 서버 주소, 포트, 인증서 지문은 이 계정에 묶어 가려서 쓴다 (루프백은 그대로)
            where = {"host_enc": addrcode.encode_local(s.host), "port_enc": addrcode.encode_local(str(s.port)), "fingerprint_enc": addrcode.encode_local(s.fingerprint)}
        else:
            where = {"host": s.host, "port": s.port, "fingerprint": s.fingerprint}
        return {"server": {**where, "tls": s.tls}, "last_id": self.last_id}


def config_dir():
    override = os.environ.get("MACHINEMUSUME_CONFIG_DIR")
    if override:
        return override
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
        return os.path.join(base, "MachineMusume")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "machinemusume")


def config_path():
    return os.path.join(config_dir(), "client.json")


def load_config(path=None):
    """설정 파일을 읽는다. 파일이 없으면 기본값이다. 파일이 깨졌거나 값이 틀린 부분은 기본값으로 두고 `problems` 에 이유를 적는다.
    (설정 파일 때문에 클라이언트가 시작하지 못하는 일이 없게 한다. 단, 틀린 지문을 말없이 기본값으로 바꾸지는 않는다: problems 로 알린다.)"""
    path = path or config_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return ClientConfig()
    except (OSError, ValueError) as e:
        return ClientConfig(problems=(f"설정 파일을 읽을 수 없어 기본값을 씁니다: {type(e).__name__}",))
    if not isinstance(raw, dict):
        return ClientConfig(problems=("설정 파일의 형식이 틀려 기본값을 씁니다",))
    problems = []
    server = ServerSettings()
    s = raw.get("server")
    if isinstance(s, dict):
        host = s.get("host", "")
        if "host_enc" in s:                                         # 가려서 저장한 주소 (평문 host 가 함께 있으면 가린 쪽을 따른다)
            try:
                host = addrcode.decode(s["host_enc"])
            except ValueError:
                host = ""
                problems.append("설정 파일의 서버 주소를 풀 수 없어서 무시했습니다 (깨졌거나 다른 PC나 다른 계정에서 복사한 파일입니다). 런처로 실행하거나 로그인 화면에서 다시 입력해 주세요")
        fingerprint = s.get("fingerprint", DEFAULT_FINGERPRINT)
        if "fingerprint_enc" in s:                                  # 가려서 저장한 지문 (평문 fingerprint 가 함께 있으면 가린 쪽을 따른다)
            try:
                fingerprint = addrcode.decode(s["fingerprint_enc"])
            except ValueError:                                      # 풀지 못했다고 말없이 믿을 수 없는 값을 쓰지 않는다: 기본값으로 두고 알린다(값은 문구에 넣지 않는다)
                fingerprint = DEFAULT_FINGERPRINT
                problems.append("설정 파일의 서버 인증서 지문을 풀 수 없어서 무시했습니다 (깨졌거나 다른 PC나 다른 계정에서 복사한 파일입니다). 런처로 실행하거나 '고급'에서 지문을 다시 입력해 주세요")
        port = s.get("port", DEFAULT_PORT)
        if "port_enc" in s:                                         # 가려서 저장한 포트 (평문 port 가 함께 있으면 가린 쪽을 따른다)
            try:
                port = int(addrcode.decode(s["port_enc"]))
            except ValueError:                                      # 토큰이 깨졌거나 풀린 글이 숫자가 아니다: 기본 포트로 두고 알린다(값은 문구에 넣지 않는다)
                port = DEFAULT_PORT
                problems.append("설정 파일의 서버 포트를 풀 수 없어서 기본 포트를 썼습니다 (깨졌거나 다른 PC나 다른 계정에서 복사한 파일입니다). 런처로 실행하거나 로그인 화면에서 주소를 다시 입력해 주세요")
        try:
            server = ServerSettings(host=host, port=port, fingerprint=fingerprint, tls=s.get("tls", True))
        except SettingsError as e:
            problems.append(f"설정 파일의 서버 설정을 무시했습니다: {e}")
    elif s is not None:
        problems.append("설정 파일의 서버 설정 형식이 틀려 무시했습니다")
    last_id = raw.get("last_id", "")
    if not isinstance(last_id, str) or len(last_id) > 64:
        last_id = ""
    return ClientConfig(server=server, last_id=last_id, problems=tuple(problems))


def migrate_config(path=None):
    """설정 파일에 **평문으로 남은 서버 주소**(옛 버전이 쓴 `host`)와 **평문 인증서 지문**(`fingerprint`), 이 계정에 묶이지 않은 가린 값(`mm1.`)을 가려서, 이 계정에 묶어서(`mm2.`) 다시 쓴다.
    클라이언트가 시작할 때 부른다(로그인에 성공해야 저장되는 것을 기다리지 않는다). 다시 썼으면 True. 파일이 없거나 이상하거나 바꿀 것이 없으면 False(예외를 올리지 않는다)."""
    path = path or config_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        server = raw.get("server") if isinstance(raw, dict) else None
        if not isinstance(server, dict):
            return False

        def weak_token(key):                                                # 계정에 묶이지 않은(mm1.) 가린 값인가
            return isinstance(server.get(key), str) and server[key].startswith(addrcode.PREFIX) and not server[key].startswith(addrcode.PREFIX_LOCAL)

        plain = ((isinstance(server.get("host"), str) and server["host"] != "" and "host_enc" not in server)
                 or (isinstance(server.get("port"), int) and not isinstance(server["port"], bool) and "port_enc" not in server)
                 or (isinstance(server.get("fingerprint"), str) and server["fingerprint"] != "" and "fingerprint_enc" not in server))
        weak = weak_token("host_enc") or weak_token("port_enc") or weak_token("fingerprint_enc")
        config = load_config(path)
        if not (plain or weak) or config.problems or not config.server.hidden:
            return False
        if not plain and not addrcode.encode_local(config.server.host).startswith(addrcode.PREFIX_LOCAL):
            return False                                                    # 이 환경에서는 계정에 묶을 수 없다: 지금 가린 것이 최선이다
        save_config(config, path)
        return True
    except (OSError, ValueError, SettingsError):
        return False


ENV_SERVER = "MM_SERVER"                # 서버 주소 (host 또는 host:port). 개발용과 옛 런처. 런처는 가린 값(MM_SERVER_ENC)을 넘긴다
ENV_SERVER_ENC = "MM_SERVER_ENC"        # 런처가 클라이언트를 실행할 때 넘기는 **가린** 서버 주소 (common/addrcode.py 의 토큰). MM_SERVER 보다 먼저 쓴다
ENV_FINGERPRINT = "MM_FINGERPRINT"      # 서버 인증서 지문. 개발용(같은 PC)과 옛 런처. 런처는 가린 값(MM_FINGERPRINT_ENC)을 넘긴다
ENV_FINGERPRINT_ENC = "MM_FINGERPRINT_ENC"      # 런처가 클라이언트를 실행할 때 넘기는 **가린** 지문 (common/addrcode.py 의 토큰). MM_FINGERPRINT 보다 먼저 쓴다


def config_with_env(config, environ=None):
    """런처가 환경변수로 넘긴 서버 주소와 지문을 설정에 덮어쓴다 (런처와 클라이언트가 같은 서버 정보를 쓰게).

    - `MM_SERVER_ENC`: 가린 `host:port`(런처가 넘긴다). `MM_SERVER`: 가리지 않은 `host` 또는 `host:port`(개발용, 옛 런처). 둘 다 있으면 가린 쪽이다.
      `MM_FINGERPRINT`: 서버 인증서의 SHA-256 지문.
    - 값이 틀리면 그 값은 무시하고 `problems`에 이유를 적는다 (환경변수 때문에 클라이언트가 못 뜨는 일이 없게).
    - 로그인 화면의 입력란을 미리 채우는 값일 뿐이고 사용자가 고칠 수 있다. 여기서는 파일에 저장하지 않는다(로그인에 성공하면 그때 저장된다).
    - 지문은 **믿을 수 있는 경로로 받은 값**이어야 한다 (docs/PROTOCOL.md "암호화"). 런처가 서명으로 검증한 설정에서 오는 값을 넘기는 것이 전제다.
    """
    environ = os.environ if environ is None else environ
    server, problems = config.server, list(config.problems)
    address, fingerprint = environ.get(ENV_SERVER, "").strip(), environ.get(ENV_FINGERPRINT, "").strip()
    name = ENV_SERVER
    encoded = environ.get(ENV_SERVER_ENC, "").strip()
    if encoded:
        try:
            address = addrcode.decode(encoded)
            name = ENV_SERVER_ENC
        except ValueError:                                          # 깨진 값은 무시하고(가리지 않은 MM_SERVER 가 있으면 그것을 쓴다) 값을 문구에 넣지 않는다
            problems.append(f"환경변수 {ENV_SERVER_ENC} 를 무시했습니다: 가려진 주소가 올바르지 않습니다")
    if address:
        try:
            server = server.with_address(address)
        except SettingsError as e:
            problems.append(f"환경변수 {name} 를 무시했습니다: {e}")
    fp_name = ENV_FINGERPRINT
    encoded_fp = environ.get(ENV_FINGERPRINT_ENC, "").strip()
    if encoded_fp:
        try:
            fingerprint = addrcode.decode(encoded_fp)
            fp_name = ENV_FINGERPRINT_ENC
        except ValueError:                                          # 깨진 값은 무시하고(가리지 않은 MM_FINGERPRINT 가 있으면 그것을 쓴다) 값을 문구에 넣지 않는다
            problems.append(f"환경변수 {ENV_FINGERPRINT_ENC} 를 무시했습니다: 가려진 지문이 올바르지 않습니다")
    if fingerprint:
        try:
            server = replace(server, fingerprint=fingerprint)
        except SettingsError as e:
            problems.append(f"환경변수 {fp_name} 를 무시했습니다: {e}")
    return replace(config, server=server, problems=tuple(problems))


def save_config(config, path=None):
    """설정을 저장한다 (임시 파일에 쓴 뒤 바꿔치기해서, 쓰다가 끊겨도 옛 파일이 남는다). 비밀번호는 이 구조에 없다."""
    path = path or config_path()
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".client.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(config.to_json(), f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
