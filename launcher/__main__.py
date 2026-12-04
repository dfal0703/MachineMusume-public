"""머신무스메 런처: 서버에서 최신 프로그램 파일을 받아 서명과 해시를 확인하고, 클라이언트를 실행한다.

    python -m launcher                       # 설정(launcher.json)대로. 처음에는 서버 주소를 물어본다
    python -m launcher --server host:7979 --no-launch     # 업데이트만 한다

종료 코드: 클라이언트의 종료 코드(실행했을 때), 2 설정 문제, 3 서버 인증서 지문 불일치(보안 경고, 실행하지 않음),
4 설치된 프로그램을 믿을 수 없어서 실행하지 않음, 5 실행 환경(파이썬)이 없음,
6 설치된 실행 환경(runtime)이 서명된 목록과 달라서 실행하지 않음(runtime 을 다시 풀어야 한다).

정책 (docs/PROTOCOL.md "클라이언트 업데이트", launcher/README.md):
- 업데이트는 **서명이 맞는 목록**만 믿고, 어긋난 파일만 받고, 목록에 없는 낯선 파일(__pycache__ 포함)은 지운다.
- 실행하기 **전마다** 설치된 폴더를 저장된 서명된 목록과 대조한다. 어긋나면 실행하지 않는다(서버에서 복구한 뒤에만).
- 서버에 닿지 못하거나 서버의 업데이트를 믿을 수 없으면(서명이 틀림 등) 업데이트는 하지 않고, 이미 설치된 것이 **검증을 통과할 때만** 그것을 실행한다.
- 서버 인증서 지문이 다르면(중간자 공격 가능성) 아무것도 보내지 않고 실행도 하지 않는다.
- 설치 폴더에 `runtime/` 이 있고 런처에 서명된 runtime 목록이 내장돼 있으면 **실행하기 전마다** runtime 도 그 목록과 대조한다(launcher/runtime.py).
- 클라이언트는 `-E -s -B`(환경변수, 사용자 사이트 패키지, 바이트코드 캐시를 쓰지 않음)로 실행한다.
"""
import argparse
import os
import subprocess
import sys

from . import config, keys, pins, runtime, scrub, updater
from .connection import LauncherError, PinMismatch, UpdateConnection

EXIT_CONFIG, EXIT_PIN, EXIT_UNTRUSTED, EXIT_NO_PYTHON, EXIT_RUNTIME = 2, 3, 4, 5, 6


def find_python(install_dir, explicit=None):
    """클라이언트를 돌릴 파이썬. 지정한 것 > 설치 폴더의 runtime > (exe 가 아닐 때) 지금 파이썬."""
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    for rel in (("runtime", "python.exe"), ("runtime", "bin", "python3")):
        candidate = os.path.join(install_dir, *rel)
        if os.path.isfile(candidate):
            return candidate
    return None if getattr(sys, "frozen", False) else sys.executable


def _creationflags():
    """클라이언트(콘솔 프로그램 python.exe)를 띄울 때의 윈도우 생성 플래그. 런처 자신에게 콘솔이 없을 때(창 모드 exe, pythonw: 표준 출력이 None)만
    CREATE_NO_WINDOW 를 준다. 안 주면 윈도우가 빈 명령 창을 새로 만든다. 사람이 콘솔에서 돌린 런처는 클라이언트의 출력이 그 콘솔에 보여야 해서 건드리지 않는다.
    윈도우 밖에는 이 상수가 없어서 0 이다(POSIX 에서 0 이 아니면 오류)."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.stdout is None else 0


def launch(install_dir, python, server=None, fingerprint=None):
    """클라이언트를 실행하고 종료 코드를 돌려준다. 환경변수 중 PYTHON* 은 넘기지 않는다.

    server("host:port")를 주면 클라이언트의 로그인 화면이 같은 서버로 채워지도록 `MM_SERVER` 로 넘긴다(바깥에서 물려받은 값은 덮어쓴다).
    fingerprint 는 런처가 서버 접속에 쓴 인증서 지문(`MM_FINGERPRINT`, 목록이면 목록 그대로): 주지 않으면(TLS 없는 개발 서버) 물려받은 값도 지운다.
    server 를 안 주면 MM_* 는 건드리지 않는다. 런처에 콘솔이 없으면 클라이언트도 빈 명령 창 없이 띄운다(`_creationflags`)."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PYTHON")}
    if server:
        env["MM_SERVER"] = server
        if fingerprint:
            env["MM_FINGERPRINT"] = fingerprint
        else:
            env.pop("MM_FINGERPRINT", None)
    return subprocess.call([python, "-E", "-s", "-B", "-m", "client"], cwd=install_dir, env=env, creationflags=_creationflags())


def check_runtime(args, install_dir, public_key):
    """설치된 runtime 을 서명된 목록과 대조한다: 요약(dict), 대조할 것이 없으면 None, 믿을 수 없으면 runtime.RuntimeIntegrityError.
    목록은 `--runtime-manifest`(옆에 같은 이름의 .sig)이고, 없으면 런처에 내장된 것이다. 내장된 목록은 내장된 공개키로만 쓴다:
    시험용으로 `--public-key-file` 을 준 실행은 건드리지 않는다(그 키로는 내장된 목록의 서명을 확인할 수 없다)."""
    if args.runtime_manifest:
        files = (args.runtime_manifest, os.path.splitext(args.runtime_manifest)[0] + ".sig")
    elif args.public_key_file is None:
        files = runtime.embedded_files()
    else:
        return None
    return runtime.check_installed(install_dir, public_key, files)


def make_progress(out):
    last = [-1]

    def progress(stage, done, total):
        pct = 100 if total == 0 else done * 100 // total
        if pct // 10 != last[0]:
            last[0] = pct // 10
            out(f"  받는 중 {pct}% ({done:,} / {total:,} 바이트)")
    return progress


def _stdin_is_tty():
    """표준 입력이 사람이 치는 콘솔인가. 창 모드 exe 처럼 표준 입력이 없는(None) 환경이나 닫힌 입력도 '아니다'로 본다."""
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except (AttributeError, ValueError, OSError):
        return False


NO_SERVER_MESSAGE = "서버 주소가 없습니다. --server 호스트:포트 로 알려 주세요."


def run(args, out=print, ask=input, progress=None):
    """런처 한 번의 전체 흐름. 종료 코드를 돌려준다(위의 EXIT_*, 클라이언트를 실행했으면 클라이언트의 종료 코드).

    out(줄): 사람이 읽는 안내를 한 줄씩 받는다. ask(질문): 서버 주소를 모를 때 묻는다(답이 없으면 EOFError 도 같은 취급).
    progress(단계, 받은 바이트, 전체 바이트): 주면 받는 진행 상황을 이 콜백으로만 알리고 `받는 중 N%` 줄은 내보내지 않는다.
    (단계는 "파일". 전체는 이번에 받아야 하는 바이트 합이고 받을 것이 없으면 이 콜백은 불리지 않는다.) 안 주면 콘솔용 줄을 out 으로 내보낸다."""
    config_dir = args.config_dir or config.default_config_dir()
    scrub.clean_previous_ip(config_dir, config_dir_given=bool(args.config_dir), out=out)       # 옛 서버 IP 가 설정 폴더의 파일에 남아 있으면 먼저 지운다(launcher/scrub.py)
    cfg = config.load(config_dir)
    server = args.server or cfg.get("server")
    if not server:
        if ask is input and not _stdin_is_tty():
            out(NO_SERVER_MESSAGE)
            return EXIT_CONFIG
        try:
            server = ask("서버 주소(예: example.com:7979): ")
        except EOFError:  # 입력이 끊긴 환경(파이프 닫힘, 윈도우의 NUL 입력). 트레이스백 대신 안내하고 끝낸다
            out(NO_SERVER_MESSAGE)
            return EXIT_CONFIG
    try:
        host, port = config.parse_server(server)
    except ValueError as e:
        out(str(e))
        return EXIT_CONFIG
    tls = cfg.get("tls", True) if args.tls is None else args.tls
    try:    # 지문은 `주,예비,...` 목록일 수 있다. 정규화한 글을 그대로 접속, 저장, 클라이언트에 넘긴다(launcher/pins.py)
        fingerprint = pins.normalize_pins(args.fingerprint or cfg.get("fingerprint") or config.DEFAULT_FINGERPRINT)
    except ValueError as e:
        out(f"서버 인증서 지문이 올바르지 않습니다: {e} (쉼표로 구분해 최대 {pins.MAX_PINS}개)")
        return EXIT_CONFIG
    install_dir = os.path.abspath(args.install_dir or cfg.get("install_dir") or os.path.join(config_dir, "app"))
    if not tls and host not in ("127.0.0.1", "::1", "localhost"):
        out("TLS 없는 접속은 같은 PC 의 서버(127.0.0.1)에서만 쓸 수 있습니다.")
        return EXIT_CONFIG
    public_key = keys.load_public_key(args.public_key_file)

    conn = UpdateConnection(host, port, fingerprint, tls=tls, timeout=args.timeout)
    trusted_offline = False
    try:
        out(f"서버 {host}:{port} 에서 최신 버전을 확인합니다.")
        result = updater.sync(conn, install_dir, public_key, progress=progress or make_progress(out))
        if isinstance(result, updater.Updated):
            out(f"업데이트했습니다: {result.previous or '(처음 설치)'} -> {result.version} (받은 파일 {len(result.downloaded)}개, 지운 낯선 파일 {len(result.removed)}개)")
        else:
            out(f"최신 버전입니다: {result.version}")
    except PinMismatch as e:
        out(f"[보안 경고] {e}")
        out("중간자 공격일 수 있어 업데이트도 실행도 하지 않습니다.")
        return EXIT_PIN
    except LauncherError as e:
        out(f"업데이트하지 못했습니다: {e}")
        trusted_offline = True
    finally:
        conn.close()

    try:  # 실행하기 전마다 설치된 폴더를 저장된 서명된 목록과 대조한다
        manifest = updater.verify_installed(install_dir, public_key)
    except LauncherError as e:
        out(f"[실행하지 않음] {e}")
        return EXIT_UNTRUSTED
    try:  # runtime 도 같은 방식으로: 낯선 파일은 지우고, 빠졌거나 바뀐 파일이 있으면 실행하지 않는다
        checked = check_runtime(args, install_dir, public_key)
    except runtime.RuntimeIntegrityError as e:
        out(f"[실행하지 않음] {e}")
        return EXIT_RUNTIME
    if checked:
        extra = f", 낯선 파일 {len(checked['removed'])}개를 지웠습니다" if checked["removed"] else ""
        out(f"실행 환경 {checked['runtime_id']} 를 확인했습니다 ({checked['files']}개 파일, 해시 확인 {checked['hashed']}개, {checked['seconds']:.1f}초{extra}).")
    if trusted_offline:
        out(f"이미 설치된 {manifest['version']} 는 검증을 통과했습니다. 업데이트 없이 실행합니다.")
    config.save(config_dir, {**({} if scrub.is_previous_ip(host) else {"server": f"{host}:{port}"}),      # 공인 IP 주소 형태의 서버 주소는 저장하지 않는다(다음 실행의 청소가 지울 것을 만들지 않는다)
                             "fingerprint": fingerprint, "tls": tls, "install_dir": install_dir,
                             **({"python": cfg["python"]} if cfg.get("python") else {})})
    if args.no_launch:
        return 0
    python = find_python(install_dir, args.python or cfg.get("python"))
    if python is None:
        out("클라이언트를 실행할 파이썬 실행 환경이 없습니다 (설치 폴더의 runtime 이 없음).")
        return EXIT_NO_PYTHON
    out(f"클라이언트 {manifest['version']} 를 실행합니다.")
    return launch(install_dir, python, server=config.format_server(host, port), fingerprint=fingerprint if tls else None)


def build_parser():
    p = argparse.ArgumentParser(description="머신무스메 런처")
    p.add_argument("--server", help="서버 주소 host[:port] (처음 한 번. 이후 launcher.json 에 저장된다)")
    p.add_argument("--fingerprint", help="서버 인증서 SHA-256 지문(16진수 64자). 쉼표로 `주,예비,...` 최대 4개까지 줄 수 있다(하나라도 같으면 통과, 접속 이름은 첫 번째 것으로). 기본은 실서버의 값")
    p.add_argument("--tls", dest="tls", action="store_true", default=None)
    p.add_argument("--no-tls", dest="tls", action="store_false", help="TLS 없이(같은 PC 의 개발 서버에서만)")
    p.add_argument("--install-dir", help="프로그램 파일을 설치할 폴더")
    p.add_argument("--config-dir", help="launcher.json 을 둘 폴더")
    p.add_argument("--public-key-file", help="업데이트 서명 공개키 파일(시험용). 기본은 런처에 내장된 것")
    p.add_argument("--python", help="클라이언트를 실행할 파이썬(기본: 설치 폴더의 runtime, 없으면 지금 파이썬)")
    p.add_argument("--runtime-manifest", help="서명된 runtime 목록(.json, 옆에 같은 이름의 .sig). 기본은 런처에 내장된 것(시험용)")
    p.add_argument("--no-launch", action="store_true", help="업데이트와 검증만 하고 클라이언트는 실행하지 않는다")
    p.add_argument("--timeout", type=float, default=15.0)
    return p


def main(argv=None):
    return run(build_parser().parse_args(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    sys.exit(main())
