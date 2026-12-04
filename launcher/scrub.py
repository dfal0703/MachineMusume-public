"""옛 서버 IP 청소: 런처를 실행할 때, 이 PC 의 설정 폴더에 **옛 서버 IP**(공인 IP 주소 형태의 서버 주소)가 남아 있으면 찾아서 지운다.

**왜**: 서버를 도메인 이름으로 옮긴 뒤에도, 옛 프로그램이 평문으로 남긴 IP 가 `launcher.json`, `client.json`, 로그 같은 파일에 그대로 있다.
설정 폴더를 압축해 보내거나 화면을 공유하면 그 IP 가 새고, 옛 IP 가 저장돼 있으면 새 프로그램이 도메인 대신 그것을 쓰기도 한다.

**옛 IP 가 무엇인가**: 코드에 IP 를 적어 둘 수 없으므로(저장소와 업데이트 묶음은 누구나 받는다) 값을 알지 못한다. 대신 **모양**으로 가린다:
도메인 이름이 아니라 **공인 IP 주소 형태**(IPv4 점 넷, IPv6)인 서버 주소는 이제 저장해 두지 않는다. 루프백(127.x, ::1), 사설망(10.x, 172.16~31.x, 192.168.x),
링크 로컬, 같은 망 공유 주소(100.64~127.x)는 서버의 공인 IP 일 수 없어 건드리지 않는다.

**무엇을 보나** (설정 폴더 **바로 아래의 파일만**. 하위 폴더 `app/`, `code/`, `models/`, `replays/` 와 큰 파일, 글이 아닌 파일, 링크는 건드리지 않는다):
- 런처 설정 폴더(`%LOCALAPPDATA%\\MM`, 그 밖 `~/.local/share/machinemusume`)와 클라이언트 설정 폴더(`%APPDATA%\\MachineMusume`, 그 밖 `~/.config/machinemusume`,
  `MACHINEMUSUME_CONFIG_DIR`). 런처 설정 폴더를 `--config-dir` 로 바꿔 준 실행(시험, 개발)은 클라이언트 설정 폴더를 건드리지 않는다(`MACHINEMUSUME_CONFIG_DIR` 이 있으면 그 폴더는 본다).
- `*.json`(`launcher.json`, `client.json`): 서버 주소 자리(`server`, `host`)와 가려서 저장한 주소(`host_enc`)가 옛 IP 면 **그 항목만** 지운다(나머지 설정은 그대로).
  다른 글 속의 IP 는 `(서버 주소)` 로 바꾼다. JSON 이 깨졌으면 글로 본다.
- `server.mm`(창이 가려서 저장한 서버 주소): 풀어서 옛 IP 면 파일을 지운다. 풀 수 없으면(다른 PC나 다른 계정의 파일) 그대로 둔다.
- 그 밖의 글 파일(`*.log`, `*.txt` ...): IPv4 주소를 `(서버 주소)` 로 바꾼다. 실행 중인 프로그램이 쓰고 있어 못 고치면 건너뛴다.

**안 하는 것**: 프로그램 폴더의 서명된 파일(고치면 검증에 걸린다), exe 안에 박힌 주소(새 exe 를 만들어 나눠 줘야 사라진다), 파이썬 바깥(셸 기록, 이 폴더 밖에 복사해 둔 파일).
**절대 주소를 출력하지 않는다**: 결과에는 파일 이름과 한 일만 있다. 어떤 오류도 올리지 않는다(청소가 실패해서 런처가 멈추는 일은 없다).

표준 라이브러리 중 `os`, `re`, `json`, `importlib` 만 쓴다(이미 나간 exe 에 없는 모듈을 부르면 코드 갱신 전체가 거절된다: bootstrap 의 selftest 참고).
"""
import importlib
import json
import os
import re

MASK = "(서버 주소)"
MAX_FILE = 1024 * 1024
SERVER_FILE = "server.mm"
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?![\w.])")
_IPV6 = re.compile(r"[0-9a-f:.]+")
_ADDRESS_KEYS = ("server", "host")


def is_previous_ip(host):
    """`host` 가 공인 IP 주소 형태인가(도메인 이름이면 False). 대괄호로 감싼 IPv6 도 본다."""
    if not isinstance(host, str):
        return False
    host = host.strip().strip("[]").lower()
    if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", host):
        a, b, c, d = (int(x) for x in host.split("."))
        if max(a, b, c, d) > 255:
            return False
        return not (a in (0, 10, 127) or a >= 224 or (a == 169 and b == 254) or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or (a == 100 and 64 <= b <= 127))
    if host.count(":") >= 2 and _IPV6.fullmatch(host):
        return not (host in ("::", "::1") or host.startswith(("fe8", "fe9", "fea", "feb", "fc", "fd", "::ffff:")))
    return False


def _host_of(server):
    """`host`, `host:포트`, `[host]`, `[host]:포트` 에서 host."""
    server = server.strip()
    if server.startswith("["):
        return server[1:].partition("]")[0]
    return server.partition(":")[0] if server.count(":") == 1 else server


def is_previous_server(server):
    """서버 주소 글(`host[:포트]`)이 공인 IP 주소 형태인가."""
    return isinstance(server, str) and is_previous_ip(_host_of(server))


def mask_ips(text):
    """글 속의 공인 IPv4 주소(포트 포함)를 `(서버 주소)` 로 바꾼다."""
    def repl(m):
        return MASK if is_previous_ip(m.group(0).partition(":")[0]) else m.group(0)
    return _IPV4.sub(repl, text)


def _addrcode():
    for name in ("launcher_gui.addrcode", "common.addrcode"):        # 창이 쓰는 복사본(exe 에 있다) > 클라이언트가 쓰는 것(저장소에서 돌릴 때)
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


def _decoded(token):
    """가려서 저장한 주소 토큰을 푼 글. 못 풀거나 풀이를 모르면 None."""
    ac = _addrcode()
    if ac is None:
        return None
    try:
        return ac.decode(token.strip())
    except Exception:
        return None


def _read_text(path):
    """링크가 아닌 일반 파일이고 너무 크지 않고 UTF-8 글이면 그 글, 아니면 None."""
    try:
        if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > MAX_FILE:
            return None
        with open(path, "rb") as f:
            raw = f.read()
        return None if b"\0" in raw else raw.decode("utf-8")
    except (OSError, ValueError):
        return None


def _write_text(path, text):
    """임시 파일에 쓴 뒤 바꿔치기한다. 못 쓰면 False(예외를 올리지 않는다)."""
    tmp = path + ".scrub.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(text.encode("utf-8"))
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o777)
        except OSError:
            pass
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def _scrub_json(node):
    """JSON 값 안의 옛 IP 를 고친다(제자리). 바꿨으면 True. 서버 주소 자리(`server`, `host`, `host_enc`)는 항목째 지우고, 다른 글 속의 IP 는 가린다."""
    changed = False
    if isinstance(node, dict):
        for key in list(node):
            value = node[key]
            if isinstance(value, str):
                if key in _ADDRESS_KEYS and is_previous_server(value):
                    del node[key]
                    changed = True
                    continue
                if key == "host_enc":
                    plain = _decoded(value)
                    if plain is not None and is_previous_server(plain):
                        del node[key]
                        changed = True
                        continue
                masked = mask_ips(value)
                if masked != value:
                    node[key] = masked
                    changed = True
            elif isinstance(value, (dict, list)):
                changed = _scrub_json(value) or changed
    elif isinstance(node, list):
        for i, value in enumerate(node):
            if isinstance(value, str):
                masked = mask_ips(value)
                if masked != value:
                    node[i] = masked
                    changed = True
            elif isinstance(value, (dict, list)):
                changed = _scrub_json(value) or changed
    return changed


def _clean_file(path):
    """파일 하나를 청소한다. 한 일(글)을 돌려준다, 바꾼 것이 없으면 None."""
    name = os.path.basename(path)
    text = _read_text(path)
    if text is None:
        return None
    if name == SERVER_FILE:
        plain = _decoded(text)
        if plain is not None and is_previous_server(plain):
            try:
                os.unlink(path)
            except OSError:
                return None
            return "파일을 지웠습니다"
        return None
    if name.lower().endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if data is not None:
            if not _scrub_json(data):
                return None
            return "옛 서버 주소 항목을 지웠습니다" if _write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n") else None
    masked = mask_ips(text)
    if masked == text:
        return None
    return "주소를 가렸습니다" if _write_text(path, masked) else None


def clean(dirs):
    """`dirs` 의 폴더들 바로 아래 파일에서 옛 IP 를 지운다. [(파일 이름, 한 일)] 을 돌려준다(없으면 빈 목록). 주소는 담지 않는다. 예외를 올리지 않는다."""
    done = []
    for folder in dirs:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            try:
                what = _clean_file(os.path.join(folder, name))
            except Exception:
                what = None
            if what:
                done.append((name, what))
    return done


def client_config_dir():
    """클라이언트가 설정(`client.json`)을 두는 폴더. `client/net/settings.py` 의 `config_dir()` 과 같은 규칙이다."""
    override = os.environ.get("MACHINEMUSUME_CONFIG_DIR")
    if override:
        return override
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
        return os.path.join(base, "MachineMusume")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"), "machinemusume")


def clean_previous_ip(config_dir, config_dir_given=False, out=None):
    """런처를 실행할 때 부른다: 런처 설정 폴더와 클라이언트 설정 폴더에서 옛 IP 를 지우고, 지운 것이 있으면 `out(줄)` 로 알린다(파일 이름만).
    `config_dir_given`(런처 설정 폴더를 `--config-dir` 로 바꿨다)이면 클라이언트 설정 폴더는 `MACHINEMUSUME_CONFIG_DIR` 이 있을 때만 본다(시험과 개발이 진짜 폴더를 건드리지 않게)."""
    try:
        dirs = [config_dir]
        if not config_dir_given or os.environ.get("MACHINEMUSUME_CONFIG_DIR"):
            dirs.append(client_config_dir())
        seen, unique = set(), []
        for d in dirs:
            real = os.path.realpath(d)
            if real not in seen:
                seen.add(real)
                unique.append(d)
        done = clean(unique)
    except Exception:
        return []
    if done and out:
        try:
            out("옛 서버 IP 흔적을 지웠습니다: " + ", ".join(f"{name}({what})" for name, what in done))
        except Exception:
            pass
    return done
