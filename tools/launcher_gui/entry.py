"""PyInstaller 가 묶는 진입 파일 (app.py 가 launcher 와 launcher_gui 패키지를 부른다).

콘솔이 없는 exe 는 시작하다 예외가 나면 아무것도 보이지 않으므로, 예외를 `launcher-crash.log` 에 적고 오류 창으로 알린다.
"""
import os
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if not getattr(sys, "frozen", False):                # 저장소에서 돌릴 때만. exe 에는 launcher*, common 이 이미 묶여 있고,
    for p in (os.path.dirname(os.path.dirname(HERE)), os.path.dirname(HERE)):      # 여기서 __file__ 은 임시 폴더(_MEI...) 안이라 부모(%TEMP%, %LOCALAPPDATA%)가 sys.path 맨 앞에 들어간다
        if p not in sys.path:
            sys.path.insert(0, p)


def _masked(text):
    """충돌 기록과 오류 창의 글에서 서버 주소를 가린다: 알고 있는 주소(**도메인도**: 일반적인 가림은 IPv4 만 알아본다)와 모르는 IPv4. 가리지 못해도 기록은 남긴다."""
    try:
        import re
        from launcher_gui import addrcode
        masked = addrcode.mask_text(text, known_server(sys.argv[1:]))
        return re.sub(re.escape(addrcode.MASK) + r":\d{1,5}(?!\d)", addrcode.MASK, masked)         # 포트를 모르는 주소 뒤에 남은 `:포트` 도 지운다
    except Exception:
        return text


def crash(text):
    text = _masked(text)
    folder = os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "MM")
    path = os.path.join(folder, "launcher-crash.log")
    try:
        os.makedirs(folder, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        path = "(로그를 쓰지 못했습니다)"
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, "런처가 예상하지 못한 오류로 멈췄습니다.\n\n" + text[-1500:] + "\n\n로그: " + path, "머신무스메 런처", 0x10)
    except (AttributeError, OSError):
        pass


def option(argv, name):
    """`--name 값` 의 값. 없으면 None."""
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return None


def selftest(argv):
    """`MachineMusume.exe --selftest <폴더> [--selftest-out <파일>]`: `launcher/make_update.py assemble` 이 만든 코드 트리의 모든 모듈이 **이 exe 의 표준 라이브러리로**
    import 되는지 본다(새 코드가 exe 에 없는 모듈을 쓰면 걸린다). 콘솔이 없는 exe 는 출력을 읽을 수 없어서 결과는 파일과 종료 코드(0 통과, 1 실패)로 알린다.
    make_launcher.ps1 이 exe 를 만든 직후 부른다. 창을 열지 않고 갱신도 하지 않는다."""
    folder, out = option(argv, "--selftest"), option(argv, "--selftest-out")
    if not folder:
        result = "--selftest 에는 코드 트리 폴더가 필요합니다"
    else:
        try:
            from launcher import bootstrap
            result = bootstrap.selftest(folder)
        except Exception:
            result = traceback.format_exc()
    if out:
        try:
            with open(out, "w", encoding="utf-8") as f:
                f.write("통과\n" if result is None else str(result).rstrip() + "\n")
        except OSError:
            return 1
    return 0 if result is None else 1


def _read_defaults(bundle_dir=None):
    """exe 에 든 기본값(`defaults.json`). 없거나 깨졌으면 {}."""
    import json
    bundle_dir = bundle_dir or getattr(sys, "_MEIPASS", None) or HERE
    try:
        with open(os.path.join(bundle_dir, "defaults.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def known_server(argv=(), bundle_dir=None):
    """사용자가 정한 서버 주소를 가려 둔 곳에서 푼다: `--server` > 창에서 바꿔 저장한 `server.mm`(이 계정에 묶어 가림) > exe 의 `server_enc`. 없거나 못 풀면 빈 글. 예외를 올리지 않는다.
    `launcher_gui` 를 불러오지 않는다(코드 갱신 전에 불러 두면 디스크의 새 코드로 갈아 끼울 수 없다)."""
    try:
        argv = list(argv)
        if "--server" in argv and option(argv, "--server"):
            return option(argv, "--server")
        from common import addrcode
        from launcher import config as launcher_config
        config_dir = option(argv, "--config-dir") or launcher_config.default_config_dir()
        try:
            with open(os.path.join(config_dir, "server.mm"), "r", encoding="ascii") as f:      # 창에서 바꿔 저장한 주소
                server = addrcode.decode(f.read().strip())
            if server:
                return server
        except (OSError, ValueError):
            pass
        enc = _read_defaults(bundle_dir).get("server_enc")
        if isinstance(enc, str):
            try:
                return addrcode.decode(enc)
            except ValueError:
                pass
    except Exception:
        pass
    return ""


def known_fingerprint(argv=(), bundle_dir=None):
    """서버 인증서 지문(소문자 16진수 64자): `--fingerprint` > exe 에 가려서 든 `fingerprint_enc`(옛 exe 의 평문 `fingerprint` 도) > 창이 가려 저장한 `fingerprint.mm`. 없거나 못 풀면 빈 글.
    지문도 주소처럼 파일과 exe 에 그대로 두지 않는다(지문으로 서버를 찾을 수 있다). 예외를 올리지 않는다. `launcher_gui` 를 불러오지 않는다(`known_server` 와 같은 이유)."""
    import re
    shape = re.compile(r"[0-9a-fA-F]{64}")
    try:
        argv = list(argv)
        given = option(argv, "--fingerprint") if "--fingerprint" in argv else ""
        if given:
            return given
        from common import addrcode
        defaults = _read_defaults(bundle_dir)
        text = ""
        enc = defaults.get("fingerprint_enc")
        if isinstance(enc, str):
            try:
                text = addrcode.decode(enc)
            except ValueError:
                text = ""
        elif isinstance(defaults.get("fingerprint"), str):
            text = defaults["fingerprint"]
        if shape.fullmatch(text):
            return text.lower()
        from launcher import config as launcher_config
        config_dir = option(argv, "--config-dir") or launcher_config.default_config_dir()
        try:
            with open(os.path.join(config_dir, "fingerprint.mm"), "r", encoding="ascii") as f:      # 창이 가려 저장한 지문
                text = addrcode.decode(f.read().strip())
            if shape.fullmatch(text):
                return text.lower()
        except (OSError, ValueError):
            pass
    except Exception:
        pass
    return ""


def code_update_argv(argv, bundle_dir=None):
    """런처 코드 갱신(`launcher.bootstrap.use_newest_code`)에 줄 인자.

    **왜 필요한가**: 갱신은 서버 주소를 `--server`, `launcher.json` 의 평문 `server`, 묶음(`defaults.json`)의 평문 `server` 에서만 찾는다. 이 exe 는 주소를 **가려서만** 두고
    (`server_enc`, 창이 저장한 `server.mm`, 창이 `launcher.json` 의 평문을 지운다) 그래서 주소를 못 찾아 **코드 갱신이 조용히 건너뛰어졌다.** 가린 주소를 풀어서 이 프로세스의
    인자(메모리 안의 목록, 명령줄이 아니다)로만 넘긴다. 지문도 exe 에 가려서 든 것(`-Fingerprint`, `fingerprint_enc`)이나 창이 가려 저장한 `fingerprint.mm` 이 있으면 준다: 그래야 `launcher.json` 에 남은 옛 인증서의 지문보다 앞선다.
    이미 `--server`, `--fingerprint` 가 있으면 건드리지 않는다. 어떤 일이 있어도 예외를 올리지 않는다(못 풀면 인자 그대로).

    `launcher_gui` 를 불러오지 않는다: 코드 갱신 전에 불러 두면 디스크의 새 코드로 갈아 끼울 수 없다.
    """
    out = list(argv)
    try:
        if "--server" not in out:
            server = known_server(out, bundle_dir)
            if server:
                out += ["--server", server]
        if "--fingerprint" not in out:
            fingerprint = known_fingerprint(out, bundle_dir)
            if fingerprint:
                out += ["--fingerprint", fingerprint]
    except Exception:
        return list(argv)
    return out


def run():
    argv = sys.argv[1:]
    if "--selftest" in argv:
        return selftest(argv)
    session = None
    if "--uninstall" not in argv:                            # 지우러 왔으면 서버에서 새 코드를 받지 않는다 (곧 지울 폴더에 파일을 만들 뿐이다)
        try:
            from launcher import bootstrap
            session = bootstrap.use_newest_code(code_update_argv(argv), getattr(sys, "_MEIPASS", None))      # 창을 열기 전에: 서버의 새 런처 코드가 있으면 디스크의 것으로 갈아 끼운다
        except Exception:
            session = None                                   # 어떤 일이 있어도 exe 안의 코드로 창은 뜬다
    try:
        from launcher_gui import app as gui_app
        code = gui_app.main()
    except Exception:
        crash(traceback.format_exc())                        # commit 하지 않는다: 디스크의 코드가 원인이면 다음 시작은 exe 안의 코드로 돌아간다
        return 1
    removed_from = getattr(gui_app, "UNINSTALLED_CONFIG_DIR", None)
    if removed_from:                                         # 제거했다: 런처 코드 갱신 기록(commit)이 지운 폴더를 다시 만들지 못하게 하고, 이미 만들어졌으면 치운다
        try:
            from launcher_gui import uninstall
            uninstall.sweep(removed_from)
        except Exception:
            pass
        return code
    if session is not None:
        try:
            session.commit(code)
        except Exception:
            pass
    return code


if __name__ == "__main__":
    sys.exit(run())
