"""머신무스메 게임 런처 (창). 한 번 실행하면: 실행 환경(runtime)을 풀고 -> 서버에서 최신 프로그램 파일을 받아 서명을 확인하고 -> [게임 실행] 으로 클라이언트를 띄운다.

업데이트와 검증은 서버 PC 의 `launcher` 패키지(`launcher.__main__.run`, `updater`, `keys`)를 **그대로 부른다**(이 파일은 화면과 순서만 맡는다).
보안 정책(서명, 해시, 낯선 파일 삭제, 실행 전 검증, 인증서 지문 고정)은 launcher/README.md 와 같다.

    MachineMusume.exe                         창을 연다 (서버 주소가 묶음에 들어 있지 않으면 처음에 입력란이 보인다)
    MachineMusume.exe --autoplay              업데이트가 끝나면 바로 게임을 실행한다
    MachineMusume.exe --uninstall             창 없이 제거만 한다 (프로그램, 설정, 내 모델을 지운다. 먼저 무엇이 지워지는지 보여 주고 묻는다)
    그 밖의 옵션(--server --install-dir --config-dir --public-key-file --no-tls --fingerprint --timeout)은 launcher 와 같다.
"""
import argparse
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if not getattr(sys, "frozen", False):                # exe 안에서는 이미 묶여 있고 HERE 가 임시 폴더라 부모를 넣으면 안 된다 (entry.py 와 같은 이유)
    for p in (ROOT, os.path.dirname(HERE)):
        if p not in sys.path:
            sys.path.insert(0, p)

from launcher_gui import addrcode  # noqa: E402  (서버 주소를 화면과 로그와 파일에 그대로 드러내지 않는다. common/ 은 런처 코드 갱신에 실리지 않아서 복사본을 쓴다)
import launcher.__main__ as launcher_main  # noqa: E402  (PyInstaller 는 `from launcher import __main__` 를 따라가지 못해서 이렇게 쓴다)
from launcher import config as launcher_config  # noqa: E402
from launcher import keys, runtime, scrub, updater  # noqa: E402
from launcher.connection import LauncherError  # noqa: E402
from launcher.runtime import RuntimeIntegrityError  # noqa: E402

from launcher_gui import core  # noqa: E402
from launcher_gui import uninstall  # noqa: E402

BUNDLE = getattr(sys, "_MEIPASS", None) or HERE          # exe 안에서는 PyInstaller 가 푼 폴더
TITLE = "머신무스메 런처"
LOGO_SIZES = (64, 96, 128)       # 머리글의 런처 아이콘을 만들어 둔 크기(픽셀)
LOGO_BASE = 64                   # 100% 배율에서 머리글 아이콘의 크기(픽셀)
LOGO_GAP = 14                    # 제목과 아이콘 사이(픽셀)
UNINSTALLED_CONFIG_DIR = None    # 제거했으면 그 설정 폴더 (entry.py 가 끝난 뒤에 다시 만들어진 것을 한 번 더 치우고, 런처 코드 갱신 기록을 남기지 않는다)
SERVER_HINT_KEEP = "지금 쓰는 서버 주소는 화면에 표시하지 않습니다. 바꾸려면 새 주소를 입력하고, 그대로 쓰려면 비워 두세요"
SERVER_HINT_NEW = "운영자에게 받은 서버 주소를 입력하세요. 입력한 주소는 가려서 저장하고 화면과 기록에 표시하지 않습니다"
EXIT_RUNTIME = getattr(launcher_main, "EXIT_RUNTIME", 6)        # 실행 환경이 서명된 목록과 다르다 (서버 PC 의 launcher, S-14)

# 색 (어두운 배경)
BG, PANEL, FG, DIM, ACCENT, ACCENT_HOVER, OK, BAD = "#1d2b33", "#26373f", "#eceff1", "#90a4ae", "#ff7aa8", "#ff9ec0", "#81c784", "#ef9a9a"


def launch_client(install_dir, python, server=None, fingerprint=None):
    """클라이언트를 실행하고 종료 코드를 돌려준다. `launcher.__main__.launch` 와 같은 일(같은 환경변수 규칙)을 하되, **빈 명령 창(콘솔)을 띄우지 않는다.**
    창이 없는 런처 exe 가 콘솔 프로그램인 python.exe 를 그냥 실행하면 윈도우가 빈 cmd 창을 만든다. CREATE_NO_WINDOW 로 실행하면 숨겨진 콘솔을 받고,
    클라이언트가 띄우는 경기 화면과 훈련장 실행기도 그 콘솔을 물려받아 창이 생기지 않는다(윈도우 밖에서는 0 이라 아무 일도 없다).
    서버 주소와 인증서 지문은 **가려서**(`MM_SERVER_ENC`, `MM_FINGERPRINT_ENC`) 넘긴다. 같은 PC(루프백)의 개발용 서버만 `MM_SERVER`, `MM_FINGERPRINT` 로 그대로 넘긴다."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PYTHON")}
    for name in ("MM_SERVER", "MM_SERVER_ENC", "MM_FINGERPRINT_ENC"):
        env.pop(name, None)
    if server:
        loopback = addrcode.split_server(server)[0].lower() in addrcode.LOOPBACK
        if loopback:
            env["MM_SERVER"] = server                            # 같은 PC 의 개발용 서버는 숨길 것이 없다
        else:
            env["MM_SERVER_ENC"] = addrcode.encode(server)       # 프로세스 환경에도 평문 주소를 두지 않는다 (클라이언트가 푼다)
        env.pop("MM_FINGERPRINT", None)
        if fingerprint:
            if loopback:
                env["MM_FINGERPRINT"] = fingerprint
            else:
                env["MM_FINGERPRINT_ENC"] = addrcode.encode(fingerprint)       # 지문도 마찬가지 (지문으로 서버를 찾을 수 있다)
    return subprocess.call([python, "-E", "-s", "-B", "-m", "client"], cwd=install_dir, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def asset(name):
    """exe 에 든 데이터(또는 저장소의 assets/) 파일의 경로. 없으면 None(코드 갱신으로 새 창 코드가 옛 exe 에서 돌 수도 있어서 없어도 되게 쓴다)."""
    for base in (BUNDLE, os.path.join(BUNDLE, "assets"), os.path.join(HERE, "assets")):
        path = os.path.join(base, name)
        if os.path.isfile(path):
            return path
    return None


def code_source():
    """어느 런처 코드로 떴는지: `launcher.bootstrap` 이 환경변수에 적는다(예: "런처 코드: 디스크 v0.7.0"). 갱신을 쓰지 않는 실행(저장소, 시험)에서는 빈 글."""
    return os.environ.get("MM_LAUNCHER_CODE", "").strip()


def read_json(name):
    try:
        with open(os.path.join(BUNDLE, name), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def read_text(name):
    try:
        with open(os.path.join(BUNDLE, name), "r", encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return None


class Options:
    """명령행 옵션 + 묶음에 든 기본값(서버 주소, runtime)."""

    def __init__(self, argv=None):
        p = argparse.ArgumentParser(description=TITLE)
        p.add_argument("--autoplay", action="store_true", help="업데이트가 끝나면 바로 게임을 실행한다")
        p.add_argument("--log", help="로그를 적을 파일(기본: 설정 폴더의 launcher-gui.log)")
        p.add_argument("--uninstall", action="store_true", help="창 없이 제거만 한다 (프로그램, 설정, 내 모델을 지운다)")
        p.add_argument("--server")
        p.add_argument("--fingerprint")
        p.add_argument("--tls", dest="tls", action="store_true", default=None)
        p.add_argument("--no-tls", dest="tls", action="store_false")
        p.add_argument("--install-dir")
        p.add_argument("--config-dir")
        p.add_argument("--public-key-file")
        p.add_argument("--runtime-manifest", help="실행 환경 검증 목록(시험용). 기본은 exe 에 내장된 것")
        p.add_argument("--timeout", type=float, default=15.0)
        self.args = p.parse_args(sys.argv[1:] if argv is None else argv)
        self.defaults = read_json("defaults.json")
        self.runtime_zip = os.path.join(BUNDLE, "runtime.zip")
        self.runtime_id = read_text("runtime_id.txt") if os.path.isfile(self.runtime_zip) else None
        self.config_dir = self.args.config_dir or launcher_config.default_config_dir()

    def default_server(self):
        """exe 에 든 기본 서버 주소. 가려서 들어 있다(`server_enc`). 옛 exe 와 개발용의 평문 `server` 도 읽는다. 없거나 깨졌으면 빈 글."""
        enc = self.defaults.get("server_enc")
        if enc:
            try:
                return addrcode.decode(enc)
            except ValueError:
                return ""
        plain = self.defaults.get("server")
        return plain if isinstance(plain, str) else ""

    def default_fingerprint(self):
        """exe 에 든 서버 인증서 지문(빌드할 때 `-Fingerprint`). **가려서** 들어 있다(`fingerprint_enc`: 지문으로 인터넷 스캔 기록에서 서버를 찾을 수 있다).
        옛 exe 와 개발용의 평문 `fingerprint` 도 읽는다. 없거나 모양이 틀리거나 깨졌으면 빈 글: 그러면 런처의 기본값을 쓴다.
        인증서를 새로 만들 때(옛 지문은 저장소와 git 기록에 남아 있다) 새 지문을 **저장소 밖에서** 새 exe 에만 넣으려고 있다."""
        enc = self.defaults.get("fingerprint_enc")
        if enc:
            try:
                fp = addrcode.decode(enc)
            except ValueError:
                return ""
        else:
            fp = self.defaults.get("fingerprint")
        return core.valid_pins(fp)          # 지문 하나, 또는 `주,예비,...`(쉼표로 이은 글)

    def fingerprint(self):
        """쓸 서버 인증서 지문: 명령행 > exe 에 든 기본값 > 가려서 저장해 둔 것(`fingerprint.mm`). 없으면 빈 글(그러면 런처의 기본값).
        `launcher.json` 의 평문 지문은 더 읽지 않는다: 창이 지운다(`core.hide_saved_fingerprint`)."""
        return self.args.fingerprint or self.default_fingerprint() or core.load_saved_fingerprint(self.config_dir)

    def server(self):
        """쓸 서버 주소: 명령행 > 창에서 저장한 것(가려서 저장) > exe 에 든 기본값. (`launcher.json` 의 평문 주소는 더 읽지 않는다: 창이 지운다)"""
        return self.args.server or core.load_saved_server(self.config_dir) or self.default_server()

    def install_dir(self):
        cfg = launcher_config.load(self.config_dir)
        return os.path.abspath(self.args.install_dir or cfg.get("install_dir") or os.path.join(self.config_dir, "app"))

    def run_argv(self, server, install_dir):
        a = self.args
        argv = ["--no-launch", "--server", server, "--install-dir", install_dir, "--config-dir", self.config_dir, "--timeout", str(a.timeout)]
        fingerprint = self.fingerprint()                                   # 명령행 > exe 에 든 지문 > 가려서 저장해 둔 것 (> 런처의 기본값)
        if fingerprint:
            argv += ["--fingerprint", fingerprint]
        if a.tls is True:
            argv.append("--tls")
        elif a.tls is False:
            argv.append("--no-tls")
        if a.public_key_file:
            argv += ["--public-key-file", a.public_key_file]
        if a.runtime_manifest:
            argv += ["--runtime-manifest", a.runtime_manifest]
        return argv


class Backend:
    """일하는 쪽(스레드에서 부른다). 사건은 emit(종류, 값...)으로 화면에 알린다: log, status, progress(0~1 또는 None), ready(버전), failed(글), need_server, game_started, game_ended(코드)."""

    def __init__(self, opts, emit):
        self.opts, self._emit = opts, emit
        notes = []
        # 옛 서버 IP 청소는 hide_saved_server 보다 먼저: 안 그러면 옛 exe 가 launcher.json 에 남긴 IP 가 "사람이 저장한 주소"로 보여 server.mm 으로 옮겨지고, 이번 실행이 그 IP 로 접속한다 (launcher/scrub.py, S-36)
        scrub.clean_previous_ip(opts.config_dir, config_dir_given=bool(opts.args.config_dir), out=notes.append)
        self.hide_saved()                                        # 옛 버전이 launcher.json 에 평문으로 남긴 주소와 지문을 지운다
        self.server = opts.server()
        self.install_dir = opts.install_dir()
        self.version = ""
        for line in notes:                                       # log 는 self.server 를 써서 가리므로 서버 주소가 정해진 뒤에 알린다(줄에는 파일 이름만 있다)
            self.log(line)

    def hide_saved(self):
        """`run()` 이 `launcher.json` 에 평문으로 적어 둔 서버 주소와 인증서 지문을 거기서 지운다 (사람이 정한 값은 가려서 따로 옮겨 둔다)."""
        core.hide_saved_server(self.opts.config_dir, self.opts.default_server())
        core.hide_saved_fingerprint(self.opts.config_dir, self.opts.default_fingerprint())

    def mask(self, text):
        """글 속의 서버 주소와 포트, 인증서 지문(16진수 64자)을 가린다 (런처 라이브러리의 안내 줄에는 접속한 주소와 포트가 들어 있다)."""
        return core.mask_fingerprints(core.mask_masked_port(addrcode.mask_text(text, self.server, self.opts.default_server())))

    def emit(self, kind, *args):
        """화면으로 사건을 알린다. 글(log, status, failed, game_ended 의 글)은 서버 주소를 가려서 보낸다."""
        if kind in ("log", "status", "failed"):
            args = tuple(self.mask(a) if isinstance(a, str) else a for a in args)
        elif kind == "game_ended":
            args = tuple(self.mask(a) if isinstance(a, str) else a for a in args)
        self._emit(kind, *args)

    def log(self, text):
        self.emit("log", text)

    def prepare(self):
        """실행 환경 풀기 -> 업데이트와 검증. 끝나면 ready 또는 failed(또는 서버 주소가 없으면 need_server)."""
        if code_source():
            self.log(code_source())
        if not self.server:
            self.emit("need_server")
            return
        try:
            self._ensure_runtime()
            self._update()
        except core.RuntimeInstallError as e:
            self.emit("failed", str(e))
        except SystemExit as e:                                  # 공개키를 읽지 못하는 경우 등 (런처가 SystemExit 로 알린다)
            self.emit("failed", str(e) or "런처가 종료되었습니다")
        except Exception as e:                                   # 화면이 멈추지 않게: 예상 못 한 오류도 보여 준다
            self.emit("failed", f"예상하지 못한 오류: {type(e).__name__}: {e}")

    def _ensure_runtime(self):
        state = core.runtime_status(self.install_dir, self.opts.runtime_id)
        if state == "ok":
            return
        if not os.path.isfile(self.opts.runtime_zip):
            return                                               # 내장된 runtime 이 없는 개발 환경: 런처가 알아서 (지금 파이썬 또는 --python)
        self.emit("status", "실행 환경을 설치하는 중입니다 (처음 한 번)" if state == "missing" else "실행 환경을 새 버전으로 바꾸는 중입니다")
        self._extract_runtime(state)

    def _extract_runtime(self, state):
        """exe 안의 runtime zip 을 설치 폴더에 푼다 (진행 막대 포함). 실패하면 RuntimeInstallError."""
        self.log(f"실행 환경 {state}: {core.runtime_dir(self.install_dir)} 에 풉니다.")
        last = [-1.0]
        t0 = time.time()

        def progress(done, total):
            frac = done / total
            if frac - last[0] >= 0.01 or frac >= 1:
                last[0] = frac
                self.emit("progress", frac)

        core.install_runtime(self.opts.runtime_zip, self.install_dir, self.opts.runtime_id, progress)
        self.log(f"실행 환경을 풀었습니다 ({time.time() - t0:.0f}초).")

    @staticmethod
    def _checks_runtime(args):
        """run() 이 곧 실행 환경을 서명된 목록과 대조할 것인가 (launcher.__main__.check_runtime 과 같은 조건)."""
        if args.runtime_manifest:
            return True
        if args.public_key_file is not None:
            return False
        try:
            return runtime.embedded_files() is not None
        except RuntimeIntegrityError:
            return True                                          # 목록이 반쪽이면 런처가 막는다. 그 확인도 같은 자리에서 일어난다

    def _update(self):
        self.emit("status", "서버에서 최신 버전을 확인하는 중입니다")
        self.emit("progress", None)
        lines = []
        args = launcher_main.build_parser().parse_args(self.opts.run_argv(self.server, self.install_dir))
        checks_runtime = self._checks_runtime(args)

        def out(text):
            text = str(text)
            pct = core.parse_percent(text)
            if pct is not None:
                self.emit("progress", pct / 100.0)
                return
            lines.append(text)
            self.log(text)
            if text.startswith("서버 ") or text.startswith("업데이트했습니다") or text.startswith("최신 버전"):
                self.emit("status", text)
                if checks_runtime and not text.startswith("서버 "):
                    # 프로그램 파일 확인이 끝나면 런처가 이어서 실행 환경(수천 개 파일)을 해시로 대조한다. 방금 푼 직후에는 반 분 넘게 걸려서,
                    # 알리지 않으면 멈춘 것처럼 보인다.
                    self.emit("status", "실행 환경을 확인하는 중입니다 (처음에는 1분 가까이 걸릴 수 있습니다)")
                    self.emit("progress", None)

        def progress(stage, done, total):                        # 런처가 주는 진행 콜백(S-12). 줄 문구를 읽지 않아도 된다
            self.emit("progress", 1.0 if not total else min(1.0, done / total))

        rc = launcher_main.run(args, out=out, ask=lambda prompt: "", progress=progress)
        self.hide_saved()                                        # run() 이 평문으로 적은 주소와 지문을 지운다
        if rc == EXIT_RUNTIME and os.path.isfile(self.opts.runtime_zip):
            # 실행 환경(runtime)이 서명된 목록과 다르다(빠졌거나 바뀜): exe 안의 zip 에서 다시 풀고 한 번만 다시 해 본다 (낯선 파일은 런처가 이미 지웠다).
            # 두 번째에도 6 이면 zip 이 목록과 다른 것(빌드 실수)이라 그대로 실패로 알린다.
            self.emit("status", "실행 환경을 복구하는 중입니다")
            self.log("실행 환경의 파일이 서명된 목록과 다릅니다. 다시 풉니다.")
            self._extract_runtime("복구")
            self.emit("status", "서버에서 최신 버전을 확인하는 중입니다")
            rc = launcher_main.run(args, out=out, ask=lambda prompt: "", progress=progress)
            self.hide_saved()
        if rc != 0:
            detail = next((x for x in reversed(lines) if x.startswith(("[", "업데이트하지", "서버 주소", "TLS"))), "")
            self.emit("failed", core.exit_text(rc) + (f"\n{detail}" if detail else ""))
            return
        try:
            manifest = updater.verify_installed(self.install_dir, keys.load_public_key(self.opts.args.public_key_file))
            self.version = manifest.get("version", "")
        except LauncherError as e:
            self.emit("failed", f"설치된 프로그램을 확인할 수 없습니다: {e}")
            return
        self.emit("progress", 1.0)
        self.emit("ready", self.version)

    def play(self):
        """실행 직전에 한 번 더 검증하고 클라이언트를 실행한다(끝날 때까지 기다린다). 실행하면 game_started, 끝나면 game_ended(종료 코드)."""
        try:
            keys_ = keys.load_public_key(self.opts.args.public_key_file)
            updater.verify_installed(self.install_dir, keys_)
            args = launcher_main.build_parser().parse_args(self.opts.run_argv(self.server, self.install_dir))
            launcher_main.check_runtime(args, self.install_dir, keys_)          # 실행 환경도 한 번 더 (대조할 것이 없으면 None)
        except RuntimeIntegrityError as e:
            self.emit("game_ended", None, f"[실행하지 않음] {e}\n[다시 확인]을 누르면 실행 환경을 다시 풉니다.")
            return
        except (LauncherError, SystemExit) as e:
            self.emit("game_ended", None, f"[실행하지 않음] {e}")
            return
        python = launcher_main.find_python(self.install_dir, None)
        if python is None:
            self.emit("game_ended", None, core.exit_text(launcher_main.EXIT_NO_PYTHON))
            return
        saved = launcher_config.load(self.opts.config_dir)       # run() 이 접속에 성공한 서버의 TLS 여부를 저장해 둔다 (주소와 지문은 창이 지우고 가려서 따로 둔다)
        tls = saved.get("tls", True)
        fingerprint = (self.opts.fingerprint() or saved.get("fingerprint") or launcher_config.DEFAULT_FINGERPRINT) if tls else None      # run() 이 쓴 지문과 같다
        self.log(f"클라이언트 {self.version} 를 실행합니다.")
        self.emit("game_started")
        try:
            # 클라이언트 로그인 화면이 런처와 같은 서버(와 TLS 지문)로 채워지도록 넘긴다
            rc = launch_client(self.install_dir, python, server=self.server, fingerprint=fingerprint)
        except OSError as e:
            self.emit("game_ended", None, f"실행하지 못했습니다: {e}")
            return
        self.emit("game_ended", rc, "")


class App:
    def __init__(self, opts, tk_module=None):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.opts = opts
        self.events = queue.Queue()
        self.backend = Backend(opts, lambda *e: self.events.put(e))
        self.busy = False
        self.ready = False
        self.root = root = tk.Tk()
        root.title(TITLE)
        root.configure(bg=BG)
        root.resizable(False, False)
        self._icon()
        self._build()
        w, h = 600, 470
        root.geometry(f"{w}x{h}+{max(0, (root.winfo_screenwidth() - w) // 2)}+{max(0, (root.winfo_screenheight() - h) // 3)}")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.log_path = opts.args.log or os.path.join(opts.config_dir, "launcher-gui.log")
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            self.log_file = open(self.log_path, "w", encoding="utf-8")
        except OSError:
            self.log_file = None
        self._pump()
        root.after(200, self.start)

    # ----- 화면 -----

    def _icon(self):
        """제목 줄(상단바)과 작업 표시줄의 아이콘: **런처 아이콘(사각형)만**(launcher_icon.ico, 여러 크기). 게임의 둥근 아이콘과 달리기 아이콘은 쓰지 않는다.
        없으면 같은 그림의 icon.png."""
        ico = asset("launcher_icon.ico")
        if ico and os.name == "nt":
            try:
                self.root.iconbitmap(default=ico)
                return
            except self.tk.TclError:
                pass
        png = asset("icon.png")
        if png:
            try:
                img = self.tk.PhotoImage(file=png)
                if img.width() > 256:
                    img = img.subsample(max(1, img.width() // 256))        # 큰 그림은 줄여서 (창 아이콘은 작아도 된다)
                self._icon_img = img                                       # 참조를 들고 있어야 사라지지 않는다
                self.root.iconphoto(True, img)
            except self.tk.TclError:
                pass

    def _logo(self):
        """제목 옆에 넣을 런처 아이콘(사각형, launcher_logo_64/96/128.png 중 화면 배율에 맞는 것). tk 는 그림을 부드럽게 줄이지 못해서
        크기별로 만들어 둔 것을 고른다. 없으면 None."""
        try:
            scale = self.root.winfo_fpixels("1i") / 96.0
        except self.tk.TclError:
            scale = 1.0
        target = LOGO_BASE * scale
        for size in sorted(LOGO_SIZES, key=lambda s: abs(s - target)):
            path = asset(f"launcher_logo_{size}.png")
            if path:
                try:
                    return self.tk.PhotoImage(file=path)
                except self.tk.TclError:
                    return None
        return None

    def _build(self):
        tk, ttk, root = self.tk, self.ttk, self.root
        font = "Malgun Gothic"
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("MM.Horizontal.TProgressbar", troughcolor=PANEL, background=ACCENT, bordercolor=PANEL, lightcolor=ACCENT, darkcolor=ACCENT, thickness=14)
        title = tk.Label(root, text="머신무스메", bg=BG, fg=FG, font=(font, 26, "bold"))
        title.pack(pady=(26, 0))
        self.version_label = tk.Label(root, text="", bg=BG, fg=DIM, font=(font, 10))
        self.version_label.pack()
        logo = self._logo()
        self._logo_img = logo                                     # 참조를 들고 있어야 사라지지 않는다
        if logo is not None:                                      # 런처 아이콘(사각형)을 제목 왼쪽에 얹는다: 제목의 서식과 자리는 그대로이고, 아이콘은 배치에 끼어들지 않는다
            tk.Label(root, image=logo, bg=BG, bd=0).place(relx=0.5, x=-(title.winfo_reqwidth() / 2 + LOGO_GAP), y=26 + title.winfo_reqheight() / 2, anchor="e")
        self.status = tk.Label(root, text="시작하는 중입니다", bg=BG, fg=FG, font=(font, 11), wraplength=540, justify="center")
        self.status.pack(pady=(18, 6))
        self.bar = ttk.Progressbar(root, style="MM.Horizontal.TProgressbar", orient="horizontal", mode="determinate", maximum=1000, length=520)
        self.bar.pack()
        self.log = tk.Text(root, height=7, width=72, bg=PANEL, fg=DIM, relief="flat", font=("Consolas", 9), state="disabled", wrap="word", highlightthickness=0)
        self.log.pack(padx=24, pady=(14, 8))
        self.server_row = tk.Frame(root, bg=BG)
        server_line = tk.Frame(self.server_row, bg=BG)
        server_line.pack()
        tk.Label(server_line, text="서버 주소", bg=BG, fg=DIM, font=(font, 10)).pack(side="left")
        self.server_var = tk.StringVar(value="")                 # 지금 쓰는 주소를 채워 넣지 않는다 (화면에 드러내지 않는다)
        self.server_entry = tk.Entry(server_line, textvariable=self.server_var, width=30, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", font=(font, 10))
        self.server_entry.pack(side="left", padx=8, ipady=3)
        self.server_entry.bind("<Return>", lambda e: self.save_server())
        self.server_button = tk.Button(server_line, text="저장하고 확인", command=self.save_server, bg=PANEL, fg=FG, activebackground=BG, activeforeground=FG, relief="flat", font=(font, 9), padx=8)
        self.server_button.pack(side="left")
        self.server_hint = tk.Label(self.server_row, text="", bg=BG, fg=DIM, font=(font, 9))
        self.server_hint.pack(pady=(4, 0))
        self.buttons = tk.Frame(root, bg=BG)
        self.buttons.pack(pady=(4, 0))
        self.play_button = tk.Button(self.buttons, text="게임 실행", command=self.play, state="disabled", width=14, bg=PANEL, fg=DIM, disabledforeground=DIM,
                                     activebackground=ACCENT_HOVER, activeforeground="#1d2b33", relief="flat", font=(font, 14, "bold"), pady=6, cursor="hand2")
        self.play_button.pack(side="left", padx=6)
        self.again_button = tk.Button(self.buttons, text="다시 확인", command=self.start, width=9, bg=PANEL, fg=FG, activebackground=BG, activeforeground=FG,
                                      relief="flat", font=(font, 10), pady=6)
        self.again_button.pack(side="left", padx=6)
        self.change_button = tk.Button(self.buttons, text="서버 주소", command=self.show_server, width=8, bg=PANEL, fg=FG, activebackground=BG, activeforeground=FG,
                                       relief="flat", font=(font, 10), pady=6)
        self.change_button.pack(side="left", padx=6)
        self.remove_button = tk.Button(self.buttons, text="제거", command=self.uninstall, width=6, bg=PANEL, fg=DIM, activebackground=BG, activeforeground=FG,
                                       relief="flat", font=(font, 10), pady=6)
        self.remove_button.pack(side="left", padx=6)
        code = code_source()
        if code:                                                 # 어느 런처 코드로 떴는지(디스크의 새 코드인지 exe 안의 것인지). 문제를 가를 때 쓴다
            tk.Label(root, text=code, bg=BG, fg=DIM, font=(font, 8)).pack(side="bottom", pady=(0, 6))

    def set_play(self, enabled, text="게임 실행"):
        """[게임 실행] 단추: 켜졌을 때만 분홍색(눌러도 되는 모양), 꺼졌을 때는 회색."""
        self.play_button.config(state="normal" if enabled else "disabled", text=text, bg=ACCENT if enabled else PANEL, fg="#1d2b33" if enabled else DIM)

    def show_server(self):
        self.server_var.set("")
        self.server_hint.config(text=SERVER_HINT_KEEP if self.backend.server else SERVER_HINT_NEW)
        self.server_row.pack(before=self.buttons, pady=(0, 8))
        self.server_entry.focus_set()

    def set_status(self, text, color=None):
        self.status.config(text=text, fg=color or FG)

    def set_progress(self, frac):
        if frac is None:
            self.bar.config(mode="indeterminate")
            self.bar.start(14)
        else:
            self.bar.stop()
            self.bar.config(mode="determinate", value=int(frac * 1000))

    def add_log(self, text):
        self.log.config(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.config(state="disabled")
        if self.log_file:
            self.log_file.write(f"{time.strftime('%H:%M:%S')} {text}\n")
            self.log_file.flush()

    # ----- 동작 -----

    def start(self):
        if self.busy:
            return
        self.busy, self.ready = True, False
        self.set_play(False)
        self.again_button.config(state="disabled")
        self.set_status("준비하는 중입니다")
        self.set_progress(None)
        threading.Thread(target=self.backend.prepare, daemon=True).start()

    def save_server(self):
        """입력한 서버 주소를 가려서 저장하고 다시 확인한다. 비워서 저장하면 지금 주소를 그대로 쓴다(바꾸지 않는다)."""
        text = self.server_var.get().strip()
        if not text and self.backend.server:
            self.server_row.pack_forget()
            return
        try:
            core.save_server(self.opts.config_dir, text)         # 주소가 올바른지도 여기서 가린다 (틀리면 ValueError)
        except ValueError as e:
            self.set_status(self.backend.mask(str(e)), BAD)
            return
        except OSError as e:
            self.set_status(f"서버 주소를 저장하지 못했습니다: {e.strerror or type(e).__name__}", BAD)
            return
        self.backend.server = text
        self.server_var.set("")                                  # 입력란에 남겨 두지 않는다
        self.server_row.pack_forget()
        self.busy = False
        self.start()

    def uninstall(self):
        """[제거]: 무엇이 지워지는지 보여 주고 확인을 받은 뒤, 프로그램과 설정과 내 모델을 지운다. 지우는 일은 다른 스레드에서 하고 끝나면 이 창을 닫는다."""
        if self.busy:
            return
        from tkinter import messagebox
        plan = uninstall.prepare(self.opts.config_dir, self.backend.install_dir,
                                 confirm=lambda text: messagebox.askyesno("머신무스메 제거", text, icon="warning", default="no", parent=self.root),
                                 notify=lambda text: messagebox.showinfo("머신무스메 제거", text, parent=self.root),
                                 exe=uninstall.running_exe())
        if plan is None:
            return
        uninstall.disarm_code_update_commit()                    # 확인을 받았다: 이제부터는 런처 코드 갱신 기록이 지운 폴더를 다시 만들지 못하게 한다
        self.busy = True
        self.set_play(False)
        for b in (self.again_button, self.change_button, self.remove_button):
            b.config(state="disabled")
        self.set_progress(None)
        self.set_status("지우는 중입니다")
        if self.log_file:                                        # 지울 파일에 로그가 들어 있다: 열어 둔 채로는 윈도우가 지우지 못한다
            self.log_file.close()
            self.log_file = None
        threading.Thread(target=self._uninstall_worker, args=(plan,), daemon=True).start()

    def _uninstall_worker(self, plan):
        global UNINSTALLED_CONFIG_DIR
        try:
            UNINSTALLED_CONFIG_DIR = self.opts.config_dir
            uninstall.carry_out(plan, notify=lambda text: self.events.put(("uninstalled", text)),
                                on_progress=lambda text: self.events.put(("status", text)))
        except Exception as e:                                   # 화면이 멈추지 않게
            self.events.put(("uninstalled", f"지우는 도중 예상하지 못한 오류가 났습니다: {type(e).__name__}: {e}"))

    def play(self):
        if not self.ready or self.busy:
            return
        self.busy = True
        self.set_play(False, "실행 중…")
        self.again_button.config(state="disabled")
        threading.Thread(target=self.backend.play, daemon=True).start()

    def handle(self, ev):
        kind, args = ev[0], ev[1:]
        if kind == "log":
            self.add_log(args[0])
        elif kind == "status":
            self.set_status(args[0])
        elif kind == "progress":
            self.set_progress(args[0])
        elif kind == "need_server":
            self.busy = False
            self.set_progress(0)
            self.set_status("서버 주소를 입력해 주세요 (운영자에게 받은 주소, 예: 203.0.113.5:7979)")
            self.show_server()
            self.again_button.config(state="normal")
        elif kind == "ready":
            self.busy, self.ready = False, True
            self.set_progress(1.0)
            self.set_status("준비되었습니다", OK)
            self.version_label.config(text=f"클라이언트 {args[0]}" if args[0] else "")
            self.set_play(True)
            self.again_button.config(state="normal")
            if self.opts.args.autoplay:
                self.root.after(300, self.play)
        elif kind == "failed":
            self.busy = False
            self.set_progress(0)
            self.set_status(args[0], BAD)
            self.add_log(args[0])
            self.again_button.config(state="normal")
        elif kind == "uninstalled":
            from tkinter import messagebox
            self.set_progress(0)
            messagebox.showinfo("머신무스메 제거", args[0], parent=self.root)
            self.close()
        elif kind == "game_started":
            self.set_status("게임을 실행했습니다. 게임을 끄면 이 창으로 돌아옵니다.")
            self.root.iconify()
        elif kind == "game_ended":
            self.busy = False
            self.root.deiconify()
            code, msg = args
            if code is None:
                self.set_status(msg, BAD)
                self.add_log(msg)
                self.ready = False
            else:
                self.set_status("게임이 종료되었습니다" + ("" if code == 0 else f" (종료 코드 {code})"), OK if code == 0 else BAD)
                self.add_log(f"클라이언트가 종료 코드 {code} 로 끝났습니다.")
            self.set_play(self.ready or code is not None)
            self.again_button.config(state="normal")
            if self.opts.args.autoplay and code is not None:
                self.root.after(500, self.close)         # 자동 실행은 게임이 끝나면 런처도 끝낸다

    def _pump(self):
        try:
            while True:
                self.handle(self.events.get_nowait())
        except queue.Empty:
            pass
        self.root.after(80, self._pump)

    def close(self):
        """창을 닫고 로그 파일을 닫는다."""
        if self.log_file:
            self.log_file.close()
            self.log_file = None
        try:
            self.root.destroy()
        except self.tk.TclError:
            pass

    def mainloop(self):
        self.root.mainloop()
        if self.log_file:
            self.log_file.close()
            self.log_file = None


def uninstall_only(opts):
    """`--uninstall`: 런처 창 없이 제거만 한다 (확인과 결과는 대화 상자로 보인다). 지웠으면 0, 취소하거나 지울 것이 없으면 1."""
    import tkinter as tk
    from tkinter import messagebox
    global UNINSTALLED_CONFIG_DIR
    root = tk.Tk()
    root.withdraw()
    try:
        done = uninstall.run(opts.config_dir, opts.install_dir(),
                             confirm=lambda text: messagebox.askyesno("머신무스메 제거", text, icon="warning", default="no"),
                             notify=lambda text: messagebox.showinfo("머신무스메 제거", text),
                             exe=uninstall.running_exe(), before_delete=uninstall.disarm_code_update_commit)
    finally:
        root.destroy()
    if done:                                                 # 취소했거나 지울 것이 없었으면 표시하지 않는다 (entry.py 가 이것을 보고 남은 것을 치운다)
        UNINSTALLED_CONFIG_DIR = opts.config_dir
    return 0 if done else 1


def main(argv=None):
    for name in ("stdout", "stderr"):                            # 콘솔이 없는 exe 에서는 None 이다
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)           # 흐릿하지 않게
    except (AttributeError, OSError, ImportError):
        pass
    opts = Options(argv)
    if opts.args.uninstall:
        return uninstall_only(opts)
    App(opts).mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
