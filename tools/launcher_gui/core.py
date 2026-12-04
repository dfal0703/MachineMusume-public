"""게임 런처(GUI)의 화면과 상관없는 부분: 실행 환경(runtime)을 exe 안의 zip 에서 풀기, 런처 출력에서 진행률 읽기.

runtime 은 임베디드 파이썬 + 고정 의존성(tools/runtime/build_runtime.ps1)이고 약 327MB / 3,520개 파일이다. 만들 때 zip 으로 묶어 exe 안에 넣고
(make_launcher.ps1), 첫 실행에 이 모듈이 `설치폴더\\runtime` 으로 푼다. 다 풀린 뒤에야 제자리에 놓으므로 중간에 멈춰도 쓰다 만 runtime 이 남지 않는다.
exe 에 든 zip 의 식별값(runtime_id)을 `runtime\\.runtime_id` 에 적어 두어서, 새 exe 의 runtime 이 다르면 다시 푼다.
"""
import hashlib
import os
import re
import shutil
import tempfile
import zipfile

from launcher import config as launcher_config
from launcher_gui import addrcode

SERVER_FILE = "server.mm"            # 창에서 사람이 바꿔 저장한 서버 주소 (가려서 쓴다, common/addrcode.py)
FINGERPRINT_FILE = "fingerprint.mm"  # 사람이 `--fingerprint` 로 정해 저장된 서버 인증서 지문 (가려서 쓴다). 지문으로 인터넷 스캔 기록에서 서버를 찾을 수 있다
_FINGERPRINT = re.compile(r"[0-9a-fA-F]{64}")
# 지문 하나, 또는 `주,예비,...`(쉼표로 이은 지문 최대 4개). 예비 지문은 서버가 인증서를 예비 것으로 갈아도 exe 를 다시 나눠 주지 않으려고 미리 넣어 둔다.
# (이 파일은 exe 안에서 도는 코드라서 client 쪽 모듈을 가져오지 않고 모양만 같게 본다: client/net/settings.py 의 parse_pins)
_PINS = re.compile(r"[0-9a-fA-F]{64}(?:,[0-9a-fA-F]{64}){0,3}")
_FINGERPRINT_IN_TEXT = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")
_MASKED_PORT = re.compile(re.escape(addrcode.MASK) + r":\d{1,5}(?!\d)")
MARK = ".runtime_id"
PYTHON = "python.exe"
_PROGRESS = re.compile(r"받는 중 (\d{1,3})%")


class RuntimeInstallError(Exception):
    pass


def file_id(path, block=1 << 20):
    """파일의 SHA-256 앞 16자 (runtime zip 의 식별값)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(block)
            if not b:
                break
            h.update(b)
    return h.hexdigest()[:16]


def runtime_dir(install_dir):
    return os.path.join(install_dir, "runtime")


def runtime_status(install_dir, runtime_id):
    """'ok' | 'missing' | 'outdated'. runtime_id 가 None 이면(내장된 runtime 이 없는 개발 환경) 파이썬이 있는지만 본다."""
    rt = runtime_dir(install_dir)
    if not os.path.isfile(os.path.join(rt, PYTHON)):
        return "missing"
    if runtime_id is None:
        return "ok"
    try:
        with open(os.path.join(rt, MARK), "r", encoding="ascii") as f:
            return "ok" if f.read().strip() == runtime_id else "outdated"
    except OSError:
        return "outdated"


def _safe_target(base, name):
    """zip 항목 이름이 base 밖으로 나가지 않는 경로인지 확인한다."""
    if not name or name.startswith(("/", "\\")) or ":" in name or any(p in ("..", "") for p in name.rstrip("/").split("/")):
        raise RuntimeInstallError(f"zip 의 항목 이름이 올바르지 않습니다: {name!r}")
    target = os.path.normpath(os.path.join(base, *name.split("/")))
    if os.path.commonpath([base, target]) != base:
        raise RuntimeInstallError(f"zip 의 항목이 설치 폴더 밖으로 나갑니다: {name!r}")
    return target


def install_runtime(zip_path, install_dir, runtime_id, progress=None):
    """zip 을 `install_dir\\runtime` 으로 푼다. progress(done_bytes, total_bytes) 는 파일마다 부른다(None 이면 안 부른다).
    임시 폴더(`runtime.new`)에 다 푼 뒤 바꿔치기한다. 실패하면 RuntimeInstallError 이고 이전 runtime 은 그대로다."""
    install_dir = os.path.abspath(install_dir)
    target = runtime_dir(install_dir)
    new, old = target + ".new", target + ".old"
    for leftover in (new, old):
        shutil.rmtree(leftover, ignore_errors=True)
    os.makedirs(new, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as z:
            infos = z.infolist()
            total = sum(i.file_size for i in infos) or 1
            done = 0
            for i in infos:
                dest = _safe_target(new, i.filename)
                if i.is_dir():
                    os.makedirs(dest, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(i) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                done += i.file_size
                if progress:
                    progress(done, total)
        if not os.path.isfile(os.path.join(new, PYTHON)):
            raise RuntimeInstallError("묶음의 실행 환경에 python.exe 가 없습니다")
        if runtime_id is not None:
            with open(os.path.join(new, MARK), "w", encoding="ascii") as f:
                f.write(runtime_id)
        if os.path.isdir(target):
            os.replace(target, old)
        os.replace(new, target)
    except (OSError, zipfile.BadZipFile) as e:
        shutil.rmtree(new, ignore_errors=True)
        if not os.path.isdir(target) and os.path.isdir(old):
            os.replace(old, target)                                  # 바꿔치기 도중에 실패하면 옛것을 되돌린다
        raise RuntimeInstallError(f"실행 환경을 푸는 데 실패했습니다: {e}") from e
    except RuntimeInstallError:
        shutil.rmtree(new, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)


# ---------- 서버 주소 (화면, 로그, 파일에 그대로 드러내지 않는다) ----------

def server_file(config_dir):
    return os.path.join(config_dir, SERVER_FILE)


def load_saved_server(config_dir):
    """창에서 저장해 둔 서버 주소. 없거나 깨졌으면 빈 글."""
    try:
        with open(server_file(config_dir), "r", encoding="ascii") as f:
            return addrcode.decode(f.read().strip())
    except (OSError, ValueError):
        return ""


def save_server(config_dir, server):
    """서버 주소를 가려서 저장한다 (임시 파일에 쓴 뒤 바꿔치기). 주소가 올바르지 않으면 ValueError."""
    launcher_config.parse_server(server)
    token = addrcode.encode_local(server)                       # 이 계정에 묶어 가린다 (이 PC에 남는 파일)
    os.makedirs(config_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=config_dir, prefix=".server.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(token + "\n")
        os.replace(tmp, server_file(config_dir))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def hide_saved_server(config_dir, default=""):
    """런처 라이브러리(`launcher.__main__.run`)가 `launcher.json` 에 평문으로 적어 두는 서버 주소를 거기서 지운다.
    지우기 전에, exe 에 든 기본 주소(`default`)와 다르고 가려서 저장한 주소가 아직 없으면 가려서(`server.mm`) 옮겨 둔다(옛 버전에서 사람이 입력해 저장한 주소를 잃지 않게).
    지울 것이 없으면 아무것도 하지 않는다. 지웠으면 True. 파일을 못 쓰면 OSError 가 아니라 False(주소가 평문으로 남는 것이 창이 멈추는 것보다 낫다)."""
    cfg = launcher_config.load(config_dir)
    plain = cfg.get("server")
    if not plain:
        return False
    try:
        if plain != default and not load_saved_server(config_dir):
            save_server(config_dir, plain)
        del cfg["server"]
        launcher_config.save(config_dir, cfg)
    except (OSError, ValueError):
        return False
    return True


# ---------- 서버 인증서 지문 (주소처럼 화면, 로그, 파일에 그대로 드러내지 않는다) ----------

def fingerprint_file(config_dir):
    return os.path.join(config_dir, FINGERPRINT_FILE)


def valid_pins(text):
    """서버 인증서 지문 하나, 또는 `주,예비,...`(쉼표로 이은 16진수 64자, 최대 4개) -> 소문자로 바꾼 글. 모양이 틀리면 빈 글.
    첫 번째가 주 지문이고 나머지는 예비 지문이다."""
    return text.lower() if isinstance(text, str) and _PINS.fullmatch(text) else ""


def load_saved_fingerprint(config_dir):
    """저장해 둔(가려서) 서버 인증서 지문(소문자 16진수 64자. 예비 지문이 있으면 쉼표로 이은 글). 없거나 깨졌으면 빈 글."""
    try:
        with open(fingerprint_file(config_dir), "r", encoding="ascii") as f:
            text = addrcode.decode(f.read().strip())
    except (OSError, ValueError):
        return ""
    return valid_pins(text)


def save_fingerprint(config_dir, fingerprint):
    """서버 인증서 지문(예비 지문이 있으면 쉼표로 이은 글)을 가려서 저장한다 (임시 파일에 쓴 뒤 바꿔치기). 지문이 올바르지 않으면 ValueError."""
    if not valid_pins(fingerprint):
        raise ValueError("서버 인증서 지문은 16진수 64자여야 합니다 (예비 지문은 쉼표로 잇고 최대 4개)")
    token = addrcode.encode_local(fingerprint.lower())          # 이 계정에 묶어 가린다 (이 PC 에 남는 파일)
    os.makedirs(config_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=config_dir, prefix=".fingerprint.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(token + "\n")
        os.replace(tmp, fingerprint_file(config_dir))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def hide_saved_fingerprint(config_dir, default=""):
    """런처 라이브러리(`launcher.__main__.run`)가 `launcher.json` 에 평문으로 적어 두는 서버 인증서 지문을 거기서 지운다 (`hide_saved_server` 와 같은 일).
    지우기 전에, exe 에 든 기본 지문(`default`)과 다르고 가려서 저장한 지문이 아직 없으면 가려서(`fingerprint.mm`) 옮겨 둔다(사람이 정해 둔 지문을 잃지 않게).
    지울 것이 없으면 아무것도 하지 않는다. 지웠으면 True. 파일을 못 쓰면 OSError 가 아니라 False(지문이 평문으로 남는 것이 창이 멈추는 것보다 낫다)."""
    cfg = launcher_config.load(config_dir)
    plain = cfg.get("fingerprint")
    if not plain:
        return False
    try:
        if valid_pins(plain) and plain.lower() != (default or "").lower() and not load_saved_fingerprint(config_dir):
            save_fingerprint(config_dir, plain)
        del cfg["fingerprint"]
        launcher_config.save(config_dir, cfg)
    except (OSError, ValueError):
        return False
    return True


def mask_masked_port(text):
    """가린 주소(`(서버 주소)`) 바로 뒤에 붙은 `:포트` 를 지운다. 가림막이 주소(host)만 알고 포트를 모르면(exe 를 `-Server 도메인` 으로 만들었거나 포트 없이 입력한 주소)
    런처가 붙인 기본 포트가 `(서버 주소):포트` 로 화면과 로그에 남는다. 포트도 주소와 함께 서버의 위치를 이루므로 같이 가린다."""
    return _MASKED_PORT.sub(addrcode.MASK, text) if isinstance(text, str) else text


def mask_fingerprints(text):
    """글 속의 서버 인증서 지문(16진수 64자)을 `(지문)` 으로 바꾼다 (화면과 로그에 지문을 드러내지 않는다)."""
    return _FINGERPRINT_IN_TEXT.sub("(지문)", text) if isinstance(text, str) else text


def parse_percent(line):
    """런처가 출력한 '  받는 중 50% (...)' 줄에서 퍼센트. 다른 줄이면 None."""
    m = _PROGRESS.search(line)
    return min(100, int(m.group(1))) if m else None


EXIT_TEXT = {
    2: "설정에 문제가 있습니다. 서버 주소를 확인해 주세요.",
    3: "서버 인증서가 예상과 다릅니다(보안 경고). 중간자 공격일 수 있어 아무것도 하지 않았습니다. 운영자에게 알려 주세요.",
    4: "설치된 프로그램 파일을 믿을 수 없어서 실행하지 않았습니다. 서버에 연결되면 자동으로 복구합니다. 다시 확인해 보세요.",
    5: "클라이언트를 실행할 파이썬 실행 환경이 없습니다.",
    6: "실행 환경(runtime)의 파일이 서명된 목록과 달라서 실행하지 않았습니다. 다시 풀어도 같다면 프로그램을 새로 받아야 합니다.",
}


def exit_text(code):
    return EXIT_TEXT.get(code, f"런처가 종료 코드 {code} 로 끝났습니다.")
