"""머신무스메 제거(언인스톨러): 프로그램과 설정, **내 모델까지** 지운다. 화면(tkinter)과 상관없는 부분이다 (화면은 app.py).

무엇을 지우는가 (사용자 결정: 설치 폴더 + 설정 + 내 모델까지 전부):

| 이름 | 위치 (윈도우 기본) | 내용 |
|---|---|---|
| 프로그램 | `%LOCALAPPDATA%\\MM\\app` | 서명된 프로그램 파일과 파이썬 실행 환경(runtime). 설치 폴더를 따로 정했으면 그 폴더 |
| 런처 설정 | `%LOCALAPPDATA%\\MM` | `code/`(런처 코드 갱신), `launcher.json`, `server.mm`(가린 서버 주소), `code.lock`, 로그 |
| 내 데이터 | `%APPDATA%\\MachineMusume` | `client.json`(설정), `models/`(**내 모델과 훈련 데이터. 되돌릴 수 없다**), `replays/`(받은 경기 기록) |
| 런처 exe | exe 가 있는 곳 | 끝난 뒤에 스스로 지운다(실행 중인 exe 는 지금 못 지우므로 잠깐 기다렸다 지우는 명령을 띄운다) |

**서버의 계정과 서버에 올린 대표 모델은 지워지지 않는다.**

안전 규칙 (지우는 일은 되돌릴 수 없으므로 좁게 잡는다):
- **알고 있는 이름만 지운다.** 설정 폴더와 내 데이터 폴더는 폴더째 지우지 않고, 이 프로그램이 만드는 파일과 폴더(위 표)만 지운다. 모르는 파일은 남기고 알려 준다(폴더에 다른 것이 있으면 폴더도 남는다).
- 폴더마다 **이 프로그램의 폴더라는 표식**(`launcher.json` 같은 우리 파일)이 있어야 한다. 이름이 같은 다른 프로그램의 폴더를 지우지 않으려는 것이다.
- 드라이브 루트, 홈 폴더, 홈 폴더의 윗 폴더, 시스템 폴더는 어떤 경우에도 지우지 않는다.
- **링크(심볼릭 링크, 정션)는 따라가지 않는다.** 링크 자체만 지운다.
- 이 PC의 실제 폴더를 지우는 시험은 없다 (시험은 임시 폴더만 쓴다).
"""
import fnmatch
import os
import shutil
import stat
import subprocess
import sys
import time

EXE_NAME = "MachineMusume.exe"

# 설정 폴더(런처): 이 프로그램이 만드는 것
LAUNCHER_FILES = ("launcher.json", "server.mm", "code.lock", "launcher-gui.log", "launcher-code.log", "launcher-crash.log")
LAUNCHER_DIRS = ("code",)
LAUNCHER_PATTERNS = (".server.*.tmp", "launcher.json.tmp")
LAUNCHER_MARKERS = ("launcher.json", "server.mm", "launcher-gui.log", "launcher-code.log", "launcher-crash.log", "code.lock", "code")
# 내 데이터 폴더(클라이언트)
CLIENT_FILES = ("client.json",)
CLIENT_DIRS = ("models", "replays")
CLIENT_PATTERNS = (".client.*.tmp",)
CLIENT_MARKERS = ("client.json", "models", "replays")
# 프로그램 폴더(설치 폴더): 런처가 서명으로 관리하는 폴더라서 표식이 둘 다 있어야 한다
SWEEP_FILES = ('code.lock', 'launcher-code.log')    # 제거 뒤에 런처 코드 갱신 기록이 다시 만들 수 있는 파일
PROGRAM_MARKERS = ("manifest.json", "manifest.sig")


def _file_name(path):
    """경로의 마지막 이름. 윈도우 경로도 윈도우가 아닌 곳에서 이름만 떼어 낸다(`os.path.basename` 은 그 곳의 구분자만 안다)."""
    return str(path).replace(chr(92), "/").rstrip("/").rsplit("/", 1)[-1]


class UninstallError(Exception):
    """지울 수 없는 상태. 메시지는 사용자에게 그대로 보여 줄 수 있는 한국어 설명이다."""


# ----------------------------------------------------------------- 위치

def default_client_dir():
    """클라이언트가 설정과 모델을 두는 폴더 (client/net/settings.py 의 config_dir 과 같은 규칙. exe 에는 client 가 없어서 여기에 다시 적는다)."""
    override = os.environ.get("MACHINEMUSUME_CONFIG_DIR")
    if override:
        return override
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
        return os.path.join(base, "MachineMusume")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "machinemusume")


# ----------------------------------------------------------------- 안전 검사

def _is_link(path):
    """심볼릭 링크 또는 윈도우 정션."""
    try:
        if os.path.islink(path):
            return True
        isj = getattr(os.path, "isjunction", None)
        return bool(isj and isj(path))
    except OSError:
        return False


def _protected_paths():
    """어떤 경우에도 지우면 안 되는 폴더들 (그 폴더 자신, 그리고 그 윗 폴더들은 `_is_protected` 가 따로 본다)."""
    keys = ("USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA", "WINDIR", "SYSTEMROOT", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "TEMP", "TMP", "SYSTEMDRIVE")
    out = {os.path.expanduser("~")}
    for k in keys:
        v = os.environ.get(k)
        if v:
            out.add(v)
    return {os.path.normcase(os.path.abspath(p)) for p in out if p}


def _is_protected(path):
    """루트, 홈 폴더, 홈 폴더의 윗 폴더, 시스템 폴더인가."""
    p = os.path.normcase(os.path.abspath(path))
    if os.path.dirname(p) == p:                                  # 드라이브 루트
        return True
    home = os.path.normcase(os.path.abspath(os.path.expanduser("~")))
    for guard in _protected_paths():
        if p == guard:
            return True
    try:
        if os.path.commonpath([p, home]) == p:                   # 홈 폴더의 윗 폴더(C:\Users 등)
            return True
    except ValueError:                                           # 다른 드라이브
        pass
    return False


def _has_marker(folder, markers):
    return any(os.path.lexists(os.path.join(folder, m)) for m in markers)


# ----------------------------------------------------------------- 계획

# 주의: 이 파일은 런처 코드 갱신으로 이미 나간 exe 에서도 떠야 한다. 그 exe 에 확실히 있는 표준 라이브러리만 쓴다 (dataclasses 같은 것은 쓰지 않는다).
class Item:
    """지울 것 하나: 폴더 안의 항목(파일 또는 폴더)이거나 폴더 전체."""

    def __init__(self, path, is_dir, size=0, link=False):
        self.path, self.is_dir, self.size = path, is_dir, size
        self.link = link                                         # 링크라서 링크만 지운다


class Target:
    """지울 곳 하나 (프로그램, 런처 설정, 내 데이터)."""

    def __init__(self, key, label, path, whole):
        self.key = key                                           # "program" | "launcher" | "data"
        self.label = label
        self.path = path
        self.whole = whole                                       # True: 폴더째 지운다(프로그램). False: 알려진 항목만 지우고 폴더는 비면 지운다
        self.items = []
        self.unknown = []                                        # 이 프로그램의 것이 아니라서 남기는 것들
        self.problem = ""                                        # 비어 있지 않으면 지우지 않는다 (이유)

    @property
    def exists(self):
        return os.path.lexists(self.path)

    @property
    def size(self):
        return sum(i.size for i in self.items)


class Plan:
    def __init__(self, targets, exe="", models=0):
        self.targets = targets
        self.exe = exe                                           # 지우도록 예약할 런처 exe (없으면 빈 글)
        self.models = models                                     # 지워질 내 모델 수

    @property
    def empty(self):
        return not any(t.exists and not t.problem and t.items for t in self.targets) and not self.exe

    @property
    def problems(self):
        return [f"{t.label}: {t.problem}" for t in self.targets if t.problem]


def _tree_size(path):
    total = 0
    if _is_link(path):
        return 0
    if os.path.isfile(path):
        try:
            return os.lstat(path).st_size
        except OSError:
            return 0
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if not _is_link(os.path.join(root, d))]
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def _known_name(name, files, dirs, patterns):
    return name in files or name in dirs or any(fnmatch.fnmatch(name, p) for p in patterns)


def _plan_listed(key, label, path, files, dirs, patterns, markers):
    t = Target(key, label, os.path.abspath(path), whole=False)
    if not os.path.lexists(t.path):
        return t
    if _is_link(t.path):
        t.problem = "폴더가 링크라서 지우지 않습니다 (링크가 가리키는 곳을 직접 정리해 주세요)"
        return t
    if not os.path.isdir(t.path):
        t.problem = "폴더가 아니라서 지우지 않습니다"
        return t
    if _is_protected(t.path):
        t.problem = "지우면 안 되는 폴더라서 지우지 않습니다"
        return t
    if not _has_marker(t.path, markers):
        t.problem = "머신무스메의 폴더가 아닌 것 같아서 지우지 않습니다 (이 프로그램이 만든 파일이 없습니다)"
        return t
    try:
        names = sorted(os.listdir(t.path))
    except OSError as e:
        t.problem = f"폴더를 읽을 수 없습니다: {e.strerror or type(e).__name__}"
        return t
    for name in names:
        full = os.path.join(t.path, name)
        if _known_name(name, files, dirs, patterns):
            link = _is_link(full)
            t.items.append(Item(full, os.path.isdir(full) and not link, _tree_size(full), link))
        else:
            t.unknown.append(full)
    return t


def _plan_program(path):
    t = Target("program", "프로그램", os.path.abspath(path), whole=True)
    if not os.path.lexists(t.path):
        return t
    if _is_link(t.path):
        t.problem = "폴더가 링크라서 지우지 않습니다 (링크가 가리키는 곳을 직접 정리해 주세요)"
    elif not os.path.isdir(t.path):
        t.problem = "폴더가 아니라서 지우지 않습니다"
    elif _is_protected(t.path):
        t.problem = "지우면 안 되는 폴더라서 지우지 않습니다"
    elif not all(os.path.isfile(os.path.join(t.path, m)) for m in PROGRAM_MARKERS):
        t.problem = "머신무스메가 설치한 폴더가 아닌 것 같아서 지우지 않습니다 (manifest.json 과 manifest.sig 가 없습니다)"
    else:
        t.items.append(Item(t.path, True, _tree_size(t.path)))
    return t


def _inside(child, parent):
    c, p = os.path.normcase(os.path.abspath(child)), os.path.normcase(os.path.abspath(parent))
    try:
        return os.path.commonpath([c, p]) == p
    except ValueError:
        return False


def count_models(data_dir):
    """내 데이터 폴더의 models/ 에 있는 모델 수 (m1, m2, ...)."""
    folder = os.path.join(data_dir, "models")
    try:
        return sum(1 for n in os.listdir(folder) if n.startswith("m") and n[1:].isdigit() and os.path.isdir(os.path.join(folder, n)))
    except OSError:
        return 0


def make_plan(config_dir, install_dir, client_dir=None, exe=None):
    """지울 것을 정한다 (아무것도 지우지 않는다). config_dir: 런처 설정 폴더, install_dir: 프로그램 폴더, client_dir: 내 데이터 폴더(생략하면 기본 위치),
    exe: 지금 실행 중인 런처 exe 의 경로(exe 로 실행 중일 때만. 이름이 `MachineMusume.exe` 가 아니면 지우지 않는다)."""
    client_dir = default_client_dir() if client_dir is None else client_dir
    targets = []
    program = _plan_program(install_dir)
    targets.append(program)
    launcher = _plan_listed("launcher", "런처 설정", config_dir, LAUNCHER_FILES, LAUNCHER_DIRS, LAUNCHER_PATTERNS, LAUNCHER_MARKERS)
    if program.exists and _inside(program.path, launcher.path):
        launcher.unknown = [u for u in launcher.unknown if not _inside(program.path, u) and not _inside(u, program.path)]   # 프로그램 폴더는 위에서 따로 지운다
        launcher.items = [i for i in launcher.items if not _inside(program.path, i.path) and not _inside(i.path, program.path)]
    targets.append(launcher)
    data = _plan_listed("data", "내 데이터", client_dir, CLIENT_FILES, CLIENT_DIRS, CLIENT_PATTERNS, CLIENT_MARKERS)
    targets.append(data)
    exe_path = ""
    if exe and _file_name(exe) == EXE_NAME and os.path.isfile(exe) and not _is_link(exe):
        exe_path = os.path.abspath(exe)
    return Plan(targets=targets, exe=exe_path, models=count_models(data.path) if data.exists and not data.problem else 0)


def _mb(n):
    return f"{n / 1024 / 1024:,.0f}MB" if n >= 1024 * 1024 else f"{max(1, n // 1024):,}KB"


def describe(plan):
    """확인 창에 보여 줄 글: 무엇이 지워지고, 무엇이 남는지."""
    lines = ["머신무스메를 이 PC에서 완전히 지웁니다. 아래를 모두 지우고 되돌릴 수 없습니다.", ""]
    for t in plan.targets:
        if not t.exists:
            continue
        if t.problem:
            lines.append(f"· {t.label}: 지우지 않음 — {t.problem}")
            continue
        if not t.items:
            continue
        extra = f" (내 모델 {plan.models}개와 훈련 데이터 포함)" if t.key == "data" and plan.models else ""
        lines.append(f"· {t.label}: {t.path}  ({_mb(t.size)}){extra}")
    if plan.exe:
        lines.append(f"· 런처 프로그램: {plan.exe}  (끝난 뒤에 지웁니다)")
    left = [u for t in plan.targets for u in t.unknown]
    if left:
        lines += ["", f"머신무스메의 것이 아닌 파일 {len(left)}개는 지우지 않습니다."]
    lines += ["", "서버의 계정과 서버에 올려 둔 대표 모델은 지워지지 않습니다.", "계속할까요?"]
    return "\n".join(lines)


# ----------------------------------------------------------------- 지우기

def _force_remove(func, path, _error):
    """읽기 전용 파일은 쓰기를 허용한 뒤 다시 지운다 (윈도우). 그래도 안 되면 OSError 가 그대로 올라간다."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _rmtree(path):
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_remove)                 # onerror 는 3.12 에서 낡은 이름이 되었다
    else:
        shutil.rmtree(path, onerror=_force_remove)


def remove_path(path, retries=3, wait=0.5):
    """파일, 폴더(안까지), 링크 하나를 지운다. 링크는 따라가지 않고 링크만 지운다. 실패하면 이유(글)를, 성공하면 ""를 돌려준다.
    백신 등이 잠깐 잡고 있을 수 있어서 몇 번 다시 해 본다."""
    last = ""
    for attempt in range(retries):
        try:
            if _is_link(path):
                if os.path.isdir(path) and os.name == "nt":
                    os.rmdir(path)                               # 정션과 디렉터리 링크: 안을 건드리지 않고 링크만
                else:
                    os.unlink(path)
            elif os.path.isdir(path):
                _rmtree(path)
            elif os.path.lexists(path):
                try:
                    os.unlink(path)
                except PermissionError:
                    os.chmod(path, stat.S_IWRITE)
                    os.unlink(path)
            if not os.path.lexists(path):
                return ""
            last = "지워지지 않았습니다"
        except OSError as e:
            last = e.strerror or type(e).__name__
        if attempt + 1 < retries:
            time.sleep(wait)
    return last


class Result:
    def __init__(self):
        self.removed = []                                        # 지운 경로들
        self.failed = []                                         # (경로, 이유)
        self.kept = []                                           # 이 프로그램의 것이 아니라서 남긴 경로들
        self.skipped = []                                        # (곳, 이유): 안전 검사에 걸려 지우지 않은 곳

    @property
    def ok(self):
        """모든 것이 지워졌는가 (이 프로그램의 것이 아니라서 남긴 파일은 실패가 아니다)."""
        return not self.failed and not self.skipped


def execute(plan, on_progress=None):
    """plan 의 지울 것을 지운다. on_progress(글)는 항목마다 부른다. 하나가 실패해도 나머지는 계속한다. 폴더는 비었을 때만 지운다(모르는 파일이 있으면 남는다)."""
    res = Result()
    say = on_progress or (lambda text: None)
    for t in plan.targets:
        if not t.exists:
            continue
        if t.problem:
            res.skipped.append((t.label, t.problem))
            continue
        for item in t.items:
            say(f"{t.label}: {os.path.basename(item.path) or item.path} 지우는 중")
            why = remove_path(item.path)
            if why:
                res.failed.append((item.path, why))
            else:
                res.removed.append(item.path)
        res.kept += t.unknown
        if not t.whole and not t.unknown and os.path.isdir(t.path) and not os.listdir(t.path):
            why = remove_path(t.path)                            # 비었으면 폴더도 지운다 (비어 있을 때만 지우므로 rmdir 과 같다)
            if why:
                res.failed.append((t.path, why))
            else:
                res.removed.append(t.path)
    return res


# ----------------------------------------------------------------- exe 스스로 지우기

_UNSAFE_IN_CMD = set('"%^&|<>!\r\n')


def exe_removal_command(exe, delay=4):
    """실행 중인 exe 가 끝난 뒤에 그 파일을 지우는 `cmd` 명령(인자 목록). 경로에 cmd 가 해석하는 글자가 있으면 만들지 않고 None."""
    if not exe or _file_name(exe) != EXE_NAME or any(c in _UNSAFE_IN_CMD for c in exe):
        return None
    return ["cmd.exe", "/d", "/c", f'ping 127.0.0.1 -n {int(delay) + 1} >nul & del /f /q "{exe}"']


def schedule_exe_removal(exe):
    """런처 exe 를 잠시 뒤에 지우는 명령을 창 없이 띄운다. 띄웠으면 True (윈도우에서만)."""
    cmd = exe_removal_command(exe) if os.name == "nt" else None
    if cmd is None:
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        subprocess.Popen(cmd, creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


def running_exe():
    """exe 로 실행 중이면 그 경로, 아니면 ""."""
    return os.path.abspath(sys.executable) if getattr(sys, "frozen", False) else ""


# ----------------------------------------------------------------- 전체 흐름 (화면이 없어도 시험할 수 있게 확인과 알림을 받아서 쓴다)

def summarize(res, plan, exe_scheduled):
    """끝난 뒤 사용자에게 보여 줄 글."""
    lines = []
    if res.ok:
        lines.append("머신무스메를 지웠습니다.")
    else:
        lines.append("일부를 지우지 못했습니다.")
    for path, why in res.failed:
        lines.append(f"· 지우지 못함: {path} ({why}). 게임과 런처를 모두 끈 뒤 다시 해 보세요")
    for label, why in res.skipped:
        lines.append(f"· {label}: {why}")
    if res.kept:
        lines.append(f"· 머신무스메의 것이 아니라서 남긴 파일 {len(res.kept)}개: " + ", ".join(res.kept[:3]) + (" ..." if len(res.kept) > 3 else ""))
    if plan.exe:
        lines.append("· 런처 프로그램은 이 창이 닫힌 뒤에 지워집니다." if exe_scheduled else f"· 런처 프로그램은 직접 지워 주세요: {plan.exe}")
    return "\n".join(lines)


def disarm_code_update_commit():
    """제거를 **시작하기 직전**에 부른다: 런처 코드 갱신의 `commit`(끝날 때, 그리고 창이 뜬 지 10초 뒤의 타이머)이 지운 폴더에 상태 파일(`code/state`)을
    다시 쓰지 못하게 한다. 실행 중인 `launcher.bootstrap.Session` 마다 "이미 commit 했다"로 표시한다. 표시한 개수를 돌려준다(없으면 0).
    이 파일은 런처 코드 갱신으로 **이미 나간 exe 에서도** 돌지만, `entry.py`(exe 안에 고정)는 갱신되지 않으므로 옛 exe 의 `entry.py` 는 제거 뒤의 `commit` 을 막지 못한다. 그래서 여기서 막는다."""
    try:
        import gc
        from launcher import bootstrap
    except Exception:
        return 0
    marked = 0
    for obj in gc.get_objects():
        try:
            if isinstance(obj, bootstrap.Session):
                obj._committed = True
                marked += 1
        except Exception:
            continue
    return marked


def sweep(config_dir):
    """제거가 끝난 뒤 한 번 더: 런처 코드 갱신 기록(`code/` 의 상태 파일 등)이 지운 폴더를 다시 만들었으면 그것만 다시 지운다. 지운 것이 있으면 True."""
    target = _plan_listed("launcher", "런처 설정", config_dir, SWEEP_FILES, LAUNCHER_DIRS, (), LAUNCHER_MARKERS)       # 런처 코드 갱신이 만드는 것만 (그 밖의 것은 이미 지웠고, 못 지운 것은 건드리지 않는다)
    if target.problem or not target.items:
        return False
    execute(Plan([target]))
    return True


def prepare(config_dir, install_dir, confirm, notify, client_dir=None, exe=None):
    """계획을 세우고 사용자에게 확인을 받는다 (**아무것도 지우지 않는다**). 지울 계획(Plan)을 돌려준다. 지울 것이 없거나 취소했으면 None.
    confirm(글) -> 참/거짓, notify(글): 지울 것이 없을 때의 안내."""
    plan = make_plan(config_dir, install_dir, client_dir=client_dir, exe=exe)
    if plan.empty and not plan.problems:
        notify("지울 것이 없습니다. 머신무스메가 이미 지워졌거나 설치되지 않았습니다.")
        return None
    if plan.empty:
        notify("지울 수 있는 것이 없습니다.\n" + "\n".join(plan.problems))
        return None
    return plan if confirm(describe(plan)) else None


def carry_out(plan, notify, before_delete=None, on_progress=None, schedule=schedule_exe_removal):
    """확인받은 계획을 지우고 결과를 notify(글)로 알린다. exe 는 모두 지웠을 때만 예약한다(일부를 못 지웠으면 남겨서 다시 해 볼 수 있게).
    before_delete(): 지우기 직전에 한 번 부른다 (열어 둔 로그 파일을 닫는다). 다른 스레드에서 불러도 된다. 결과(Result)를 돌려준다."""
    if before_delete:
        before_delete()
    res = execute(plan, on_progress=on_progress)
    scheduled = bool(plan.exe and res.ok and schedule(plan.exe))
    notify(summarize(res, plan, scheduled))
    return res


def run(config_dir, install_dir, confirm, notify, client_dir=None, exe=None, before_delete=None, on_progress=None, schedule=schedule_exe_removal):
    """제거 전체: 계획 -> 확인 -> 지우기 -> exe 예약 -> 알림. 지우기를 시도했으면 True, 취소했거나 지울 것이 없으면 False."""
    plan = prepare(config_dir, install_dir, confirm, notify, client_dir=client_dir, exe=exe)
    if plan is None:
        return False
    carry_out(plan, notify, before_delete=before_delete, on_progress=on_progress, schedule=schedule)
    return True
