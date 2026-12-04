"""런처 코드 갱신(launcher/SELF_UPDATE.md 1단계): exe 안의 런처 코드(baseline)보다 서버의 서명된 새 코드를 쓴다. 표준 라이브러리만 쓴다.

exe 의 진입 파일(`tools/launcher_gui/entry.py`)이 **창을 만들기 전에** 한 번 부른다:

    session = bootstrap.use_newest_code(sys.argv[1:], bundle_dir)       # 절대 예외를 올리지 않는다. 실패하면 exe 안의 코드로 남는다
    from launcher_gui.app import main                                    # 새 코드를 골랐다면 디스크의 것이다 (이미 import 되어 있다)
    code = main()
    session.commit(code)                                                  # 정상 종료(코드 0)면 이 코드를 믿을 만한 것으로 기록한다

순서:
1. **sync**: 서버의 `code` 채널에 짧은 제한 시간으로 묻는다. 서버가 없거나 모르거나(옛 서버) 같은 버전이면 아무 일도 없다. 다르면 받아서 서명, 해시를 확인하고
   `<설정 폴더>/code/` 를 바꾼다(updater.sync 와 같은 절차: 스테이징에 다 받은 뒤 바꿔치기, 낯선 파일 삭제, 낮은 버전 거절).
2. **고르기**: 저장된 목록의 서명이 맞고, 설치된 파일이 목록과 같고, 버전이 exe 에 든 코드(baseline) 이상이고, exe 가 충분히 새것이고(`min_exe`),
   지난번에 이 버전이 시작만 하고 죽은 적이 없으면(`state.json`) 디스크의 코드를 쓴다. 하나라도 아니면 exe 안의 코드를 쓴다(복구는 다음 sync 가 한다).
3. **갈아 끼우기**: 디스크 코드를 `sys.path` 맨 앞에 넣고, 이미 올라온 `launcher*`, `launcher_gui*` 를 `sys.modules` 에서 지운 뒤 `launcher_gui.app` 을 import 한다
   (PyInstaller 6 에서 확인: 이렇게 하면 exe 안의 모듈보다 디스크의 것이 쓰인다). import 가 안 되거나 디스크의 파일이 아니면 모두 되돌리고 그 버전을 bad 로 적는다.
   **받기부터 import 까지는 `code.lock`(프로세스 사이의 배타 잠금) 안에서 한다.** 창을 두 개 띄워도 한쪽이 `code/` 를 바꾸는 동안 다른 쪽이 반쯤 바뀐 트리를 import 하지 않는다.
   코드 묶음의 **모든 모듈을 이 안에서 한꺼번에 import** 해서 나중에 늦게 불러오는 모듈이 다른 버전을 보는 일도 없다. 잠금을 시간 안에 못 잡으면 코드 갱신을 건너뛰고 exe 안의 코드로 뜬다.
4. **commit**: 고른 직후 `pending` 을 적는다. 10초 동안 살아 있거나 정상 종료하면 지운다. 지워지지 않고 끝났으면(시작하다 죽음) 다음 시작은 그 버전을 bad 로 적고 baseline 으로 간다.

신뢰: 서명 확인에 쓰는 코드(ed25519, manifest, 공개키)는 이 모듈을 부른 쪽, 곧 exe 안의 것이다. 디스크의 코드는 클라이언트 프로그램 파일과 같은 키, 같은 해시 검사를 거친다.
`--public-key-file`(시험용 키)로 돌린 실행과 환경변수 `MM_NO_CODE_UPDATE` 가 있는 실행은 건드리지 않는다.
"""
import argparse
import importlib
import json
import os
import sys
import threading
import time

from . import config, keys, manifest as manifestmod, updater
from .connection import CHANNEL_CODE, ChannelUnsupported, LauncherError, PinMismatch, UpdateConnection

CODE_DIRNAME = "code"
STATE_NAME = "state.json"
LOG_NAME = "launcher-code.log"
PACKAGES = ("launcher", "launcher_gui")
SYNC_TIMEOUT = 3.0          # 창을 여는 것을 기다리게 하므로 짧게. 서버가 안 보이면 이 시간만큼만 늦어진다
COMMIT_AFTER = 10.0         # 이만큼 살아 있으면 믿을 만한 코드로 본다
MAX_LOG_BYTES = 64 * 1024
MAX_BAD = 20
LOCK_NAME = "code.lock"
LOCK_TIMEOUT = 5.0          # 다른 런처가 코드를 바꾸는 동안 기다리는 최대 시간


class CodeNotUsable(LauncherError):
    """서버의 새 코드를 이 exe 에서는 쓸 수 없다(exe 에 든 것보다 낮은 버전, 더 새로운 exe 가 필요함). 받지 않고 건너뛴다."""


class Session:
    """use_newest_code 의 결과. source: "disk"(디스크의 새 코드를 쓴다) 또는 "baseline"(exe 안의 코드). version: 디스크 코드의 버전(source 가 disk 일 때)."""

    def __init__(self, source="baseline", version=None, state_path=None):
        self.source, self.version, self.notes = source, version, []
        self._state_path = state_path
        self._committed = state_path is None   # 되돌릴 pending 이 없으면 이미 끝난 것이다
        self._lock = threading.Lock()

    def note(self, text):
        self.notes.append(text)

    def describe(self):
        """창이 로그와 버전 줄에 보여 줄 한 줄: 어느 코드로 떴는가."""
        return f"런처 코드: 디스크 {self.version}" if self.source == "disk" else "런처 코드: exe 에 든 것"

    def commit(self, code=0):
        """이 시작을 성공으로 기록한다(pending 을 지운다). code 가 0 도 None 도 아니면(오류로 끝남) 하지 않는다. 여러 번 불러도 된다."""
        if code not in (0, None):
            return False
        with self._lock:
            if self._committed:
                return False
            self._committed = True
        state = _read_state(self._state_path)
        if state.get("pending") == self.version:
            state["pending"] = None
            _write_state(self._state_path, state)
        return True


class _Lock:
    """설정 폴더의 `code.lock` 을 timeout 초 안에 잡는다(프로세스 사이의 배타 잠금, 한 바이트). 못 잡으면 acquired 가 False 다.
    잠금을 지원하지 않는 환경이면(모듈이 없음) 잠그지 않고 acquired 는 True 다. 프로세스가 죽으면 운영체제가 풀어 준다."""

    def __init__(self, path, timeout):
        self.path, self.timeout = path, timeout
        self.acquired, self._file = False, None

    def __enter__(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self._file = open(self.path, "a+b")
            if os.name == "nt":
                import msvcrt
                lock = lambda: (self._file.seek(0), msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1))  # noqa: E731
            else:
                import fcntl
                lock = lambda: fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)  # noqa: E731
        except (OSError, ImportError):
            self.acquired = True           # 잠글 수 없는 환경: 막지 않는다
            return self
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                lock()
                self.acquired = True
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    return self
                time.sleep(0.05)

    def __exit__(self, *exc):
        if self._file is not None:
            try:
                if self.acquired:
                    if os.name == "nt":
                        import msvcrt
                        self._file.seek(0)
                        msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self._file, fcntl.LOCK_UN)
            except (OSError, ImportError):
                pass
            self._file.close()
            self._file = None


# ---- 상태 파일 (설정 폴더의 code/state.json: 시작하다 죽은 버전을 기억한다. 보안 값이 아니다) ----

def _read_state(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"pending": None, "bad": []}
    if not isinstance(data, dict):
        return {"pending": None, "bad": []}
    pending = data.get("pending")
    bad = data.get("bad")
    return {"pending": pending if isinstance(pending, str) else None,
            "bad": [b for b in bad if isinstance(b, str)][-MAX_BAD:] if isinstance(bad, list) else []}


def _write_state(path, state):
    try:
        updater._write_atomic(path, json.dumps(state, ensure_ascii=True, sort_keys=True).encode("ascii"))
    except OSError:
        pass   # 상태를 못 적어도 런처는 돈다(다음에 같은 판단을 다시 한다)


def _log(config_dir, text):
    """<설정 폴더>/launcher-code.log 에 한 줄 덧붙인다(64KB 를 넘으면 뒤쪽 절반만 남긴다). 실패해도 조용히 넘어간다."""
    path = os.path.join(config_dir, LOG_NAME)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n".encode("utf-8", "replace")
    try:
        os.makedirs(config_dir, exist_ok=True)
        try:
            if os.path.getsize(path) > MAX_LOG_BYTES:
                with open(path, "rb") as f:
                    f.seek(-MAX_LOG_BYTES // 2, os.SEEK_END)
                    tail = f.read().split(b"\n", 1)[-1]
                with open(path, "wb") as f:
                    f.write(tail)
        except OSError:
            pass
        with open(path, "ab") as f:
            f.write(line)
    except OSError:
        pass


# ---- 번들(exe)이 품은 값 ----

def _read_bundle_text(bundle_dir, name):
    if not bundle_dir:
        return None
    try:
        with open(os.path.join(bundle_dir, name), "r", encoding="ascii") as f:
            return f.read(200).strip() or None
    except (OSError, ValueError):
        return None


def _bundle_server(bundle_dir):
    if not bundle_dir:
        return None
    try:
        with open(os.path.join(bundle_dir, "defaults.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
        server = data.get("server") if isinstance(data, dict) else None
        return server if isinstance(server, str) else None
    except (OSError, ValueError):
        return None


def _exe_build(bundle_dir):
    text = _read_bundle_text(bundle_dir, "exe_build.txt")
    return int(text) if text and text.isdigit() else 0


def _parse_args(argv):
    p = argparse.ArgumentParser(add_help=False, allow_abbrev=False)   # 창의 옵션과 겹치는 줄임말을 가로채지 않는다
    p.add_argument("--config-dir")
    p.add_argument("--server")
    p.add_argument("--fingerprint")
    p.add_argument("--tls", dest="tls", action="store_true", default=None)
    p.add_argument("--no-tls", dest="tls", action="store_false")
    p.add_argument("--public-key-file")
    args, _ = p.parse_known_args(list(argv or []))
    return args


# ---- 받기 ----

def code_dir_of(config_dir):
    return os.path.join(config_dir, CODE_DIRNAME)


def _sync(code_dir, public_key, host, port, fingerprint, tls, accept, timeout):
    conn = UpdateConnection(host, port, fingerprint, tls=tls, timeout=timeout, channel=CHANNEL_CODE)
    conn.retries = 1   # 창을 기다리게 하므로 되풀이하지 않는다
    try:
        return updater.sync(conn, code_dir, public_key, product=manifestmod.CODE_PRODUCT, accept=accept)
    finally:
        conn.close()


# ---- 고르기 ----

def _usable(code_dir, public_key, baseline_key, exe_build, state):
    """디스크의 코드를 쓸 수 있는가: (목록, None) 또는 (None, 이유)."""
    try:
        manifest = updater.verify_installed(code_dir, public_key, manifestmod.CODE_PRODUCT)
    except LauncherError as e:
        return None, f"디스크의 런처 코드를 쓰지 않습니다: {e}"
    version = manifest["version"]
    if version in state["bad"]:
        return None, f"디스크의 런처 코드 {version} 는 지난번에 시작하다 멈춰서 쓰지 않습니다. 더 새 버전이 오면 다시 시도합니다."
    have = updater.version_key(version)
    if baseline_key is not None and have is not None and have < baseline_key:
        return None, f"디스크의 런처 코드 {version} 가 exe 에 든 코드보다 낮아서 쓰지 않습니다."
    if manifest.get("min_exe", 0) > exe_build:
        return None, f"디스크의 런처 코드 {version} 는 더 새로운 exe(빌드 {manifest['min_exe']} 이상)가 필요합니다."
    return manifest, None


def _module_names(manifest):
    """코드 목록의 .py 파일들의 모듈 이름(`launcher/updater.py` -> `launcher.updater`, `launcher/__init__.py` -> `launcher`)."""
    names = []
    for entry in manifest["files"]:
        path = entry["path"]
        if path.endswith(".py"):
            parts = path[:-3].split("/")
            if parts[-1] == "__init__":
                parts.pop()
            names.append(".".join(parts))
    return sorted(names)


def _swap_in(code_dir, modules=()):
    """디스크 코드를 import 경로 맨 앞에 넣고 launcher*, launcher_gui* 를 다시 import 한다(`modules` 의 모든 모듈을 한꺼번에: 나중에 늦게 불러오는 모듈이 바뀐
    파일을 보지 않게). 성공하면 None, 실패하면 모두 되돌리고 이유를 돌려준다."""
    saved_path = list(sys.path)
    saved_modules = {n: m for n, m in sys.modules.items() if n in PACKAGES or n.split(".")[0] in PACKAGES}
    saved_flag = sys.dont_write_bytecode

    def restore():
        for n in [n for n in sys.modules if n in PACKAGES or n.split(".")[0] in PACKAGES]:
            del sys.modules[n]
        sys.modules.update(saved_modules)
        sys.path[:] = saved_path
        sys.dont_write_bytecode = saved_flag

    for n in saved_modules:
        del sys.modules[n]
    sys.dont_write_bytecode = True      # 디스크 코드 폴더에 .pyc 를 쓰지 않는다(낯선 파일이 된다)
    sys.path.insert(0, code_dir)
    importlib.invalidate_caches()
    try:
        app = importlib.import_module("launcher_gui.app")
        for name in modules:
            importlib.import_module(name)
        root = os.path.realpath(code_dir)
        for mod in (app, importlib.import_module("launcher")):   # 창 코드가 launcher 를 안 불러도 launcher 도 디스크의 것이어야 한다
            path = getattr(mod, "__file__", None)
            where = os.path.realpath(path) if path else None
            if not where or os.path.commonpath([root, where]) != root:
                raise ImportError(f"디스크의 코드가 쓰이지 않았다: {getattr(mod, '__name__', '?')} -> {where or '(경로 없음)'}")
    except BaseException as e:            # SystemExit 도 포함: 새 코드가 import 중에 끝내려 해도 런처는 baseline 으로 간다
        restore()
        if isinstance(e, KeyboardInterrupt):
            raise
        return f"{type(e).__name__}: {e}"
    return None


def selftest(code_dir):
    """exe 안에서 부른다(`MachineMusume.exe --selftest <폴더>`, 폴더는 `make_update.py assemble` 의 결과): 그 폴더의 launcher/ 와 launcher_gui/ 의 모든 모듈이 **이 exe 의
    표준 라이브러리로** import 되는지 본다(새 코드가 exe 에 없는 모듈을 쓰면 여기서 걸린다). 서명과 목록은 보지 않는다(만드는 쪽의 확인).
    통과하면 None, 아니면 이유. 디스크 코드로 갈아 끼운 상태로 돌아오므로 부른 쪽은 결과를 적고 프로세스를 끝낸다."""
    modules = []
    for top in manifestmod.CODE_DIRS:
        base = os.path.join(code_dir, top)
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for name in sorted(filenames):
                rel = top + "/" + os.path.relpath(os.path.join(dirpath, name), base).replace(os.sep, "/")
                if not manifestmod.is_excluded(rel, manifestmod.CODE_PRODUCT):
                    modules.append({"path": rel})
    if not any(m["path"].startswith("launcher_gui/") for m in modules) or not any(m["path"].startswith("launcher/") for m in modules):
        return f"{code_dir} 에 launcher/ 와 launcher_gui/ 가 모두 있어야 합니다."
    return _swap_in(code_dir, _module_names({"files": modules}))


# ---- 진입점 ----

def use_newest_code(argv=None, bundle_dir=None, out=None, commit_after=COMMIT_AFTER, sync_timeout=SYNC_TIMEOUT, public_key=None, lock_timeout=LOCK_TIMEOUT):
    """위 설명의 순서를 한 번 한다. Session 을 돌려주고 **예외를 올리지 않는다**. out(줄)은 안내를 받는다(없으면 로그 파일에만 남긴다).
    commit_after: 이 시간(초) 동안 살아 있으면 commit 한다(None 이면 안 한다, 시험용). public_key: 시험에서만 쓴다(시험용 키로 서명한 묶음을 확인하려고).
    exe 의 진입 파일은 주지 않는다: 그러면 exe 에 내장된 공개키(keys.load_public_key)를 쓴다."""
    session = Session()
    os.environ["MM_LAUNCHER_CODE"] = session.describe()
    config_dir = None
    try:
        args = _parse_args(argv)
        config_dir = os.path.abspath(args.config_dir or config.default_config_dir())

        def say(text):
            session.note(text)
            _log(config_dir, text)
            if out:
                out(text)

        if os.environ.get("MM_NO_CODE_UPDATE") or args.public_key_file:
            say("런처 코드 갱신을 쓰지 않습니다 (MM_NO_CODE_UPDATE 또는 --public-key-file).")
            return session
        public_key = public_key or keys.load_public_key()
        code_dir = code_dir_of(config_dir)
        state_path = os.path.join(code_dir, STATE_NAME)
        baseline_key = updater.version_key(_read_bundle_text(bundle_dir, "launcher_version.txt"))
        exe_build = _exe_build(bundle_dir)

        with _Lock(os.path.join(config_dir, LOCK_NAME), lock_timeout) as lock:
            if not lock.acquired:
                say("다른 런처가 코드를 바꾸는 중이라 이번에는 exe 에 든 코드로 뜹니다.")
                return session
            state = _read_state(state_path)
            if state["pending"]:   # 지난번에 이 버전으로 시작하다 죽었다
                if state["pending"] not in state["bad"]:
                    state["bad"].append(state["pending"])
                say(f"지난번에 런처 코드 {state['pending']} 로 시작하다 멈췄습니다. 그 버전은 쓰지 않습니다.")
                state["pending"] = None
                state["bad"] = state["bad"][-MAX_BAD:]
                _write_state(state_path, state)

            def accept(manifest):
                need, version = manifest.get("min_exe", 0), manifest["version"]
                if need > exe_build:
                    raise CodeNotUsable(f"새 런처 코드 {version} 는 더 새로운 exe(빌드 {need} 이상)가 필요합니다 (이 exe 는 {exe_build}). 받지 않습니다.")
                have = updater.version_key(version)
                if baseline_key is not None and have is not None and have < baseline_key:
                    raise CodeNotUsable(f"서버의 런처 코드 {version} 가 exe 에 든 코드보다 낮습니다. 받지 않습니다.")

            server = args.server or config.load(config_dir).get("server") or _bundle_server(bundle_dir)
            if server:
                try:
                    host, port = config.parse_server(server)
                    cfg = config.load(config_dir)
                    tls = cfg.get("tls", True) if args.tls is None else args.tls
                    fingerprint = (args.fingerprint or cfg.get("fingerprint") or config.DEFAULT_FINGERPRINT).lower()
                    if not tls and host not in ("127.0.0.1", "::1", "localhost"):
                        raise ValueError("TLS 없는 접속은 같은 PC 의 서버에서만 쓸 수 있다")
                    result = _sync(code_dir, public_key, host, port, fingerprint, tls, accept, sync_timeout)
                    if isinstance(result, updater.Updated):
                        say(f"런처 코드를 받았습니다: {result.previous or '(처음)'} -> {result.version} (파일 {len(result.downloaded)}개)")
                except ChannelUnsupported:
                    pass                       # 서버가 코드 채널을 모른다(옛 서버) 또는 제공하지 않는다: 조용히 넘어간다
                except CodeNotUsable as e:
                    say(str(e))
                except PinMismatch as e:
                    say(f"[보안 경고] {e} 런처 코드를 받지 않습니다.")
                except (LauncherError, OSError, ValueError) as e:
                    say(f"런처 코드를 확인하지 못했습니다(서버에 닿지 않음 등): {e}")

            manifest, why = _usable(code_dir, public_key, baseline_key, exe_build, state)
            if manifest is None:
                if os.path.isdir(code_dir) and os.path.isfile(os.path.join(code_dir, updater.MANIFEST_NAME)):
                    say(why)
                return session
            state = _read_state(state_path)
            failure = _swap_in(code_dir, _module_names(manifest))
            if failure:
                if manifest["version"] not in state["bad"]:
                    state["bad"].append(manifest["version"])
                _write_state(state_path, state)
                say(f"디스크의 런처 코드 {manifest['version']} 를 불러오지 못해 exe 안의 코드로 돌아갑니다: {failure}")
                return session
            state["pending"] = manifest["version"]
            _write_state(state_path, state)
        adopted = Session("disk", manifest["version"], state_path)
        adopted.notes = session.notes
        session = adopted
        say(f"디스크의 런처 코드 {manifest['version']} 를 씁니다.")
        os.environ["MM_LAUNCHER_CODE"] = session.describe()   # 창이 읽어서 보여 줄 수 있다(문제를 가를 때)
        if commit_after is not None:
            timer = threading.Timer(commit_after, session.commit)
            timer.daemon = True
            timer.start()
        return session
    except BaseException as e:   # 이 함수는 런처를 막으면 안 된다
        if isinstance(e, KeyboardInterrupt):
            raise
        session.note(f"런처 코드 갱신을 건너뜁니다: {type(e).__name__}: {e}")
        if config_dir:
            _log(config_dir, session.notes[-1])
        return session

