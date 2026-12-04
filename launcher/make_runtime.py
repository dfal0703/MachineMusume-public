"""runtime 목록 도구: runtime 의 파일 목록을 만들고(어느 PC 에서나), 서명하고(서버 PC, 서명 키), 설치된 runtime 과 대조한다. 표준 라이브러리만 쓴다.

    # 1. 클라이언트 PC(윈도우): exe 에 넣을 runtime zip 으로 목록을 만든다 (폴더로도 된다). 서명 전의 목록이라 비밀이 없다
    python launcher\\make_runtime.py list dist\\runtime.zip --id py312-20261117 --out tools\\runtime\\runtime_list.json
    # 2. 서버 PC: 같은 서명 키로 서명해서 launcher/ 에 놓는다 (runtime_manifest.json, runtime_manifest.sig). 키는 root 만 읽는다
    sudo python3 launcher/make_runtime.py sign tools/runtime/runtime_list.json --key /etc/machinemusume/update-signing.key
    # 3. 확인: 설치된(또는 풀어 둔) runtime 폴더를 서명된 목록과 대조한다 (전부 해시)
    python launcher\\make_runtime.py verify C:\\...\\app\\runtime

**목록은 exe 에 넣는 바로 그 zip 으로 만든다.** 폴더를 다시 만들면 .pyc 처럼 만들 때마다 달라지는 파일의 해시가 달라져서 검사가 실패한다.
서명한 목록(`launcher/runtime_manifest.*`)은 런처 exe 에 공개키처럼 들어간다(launcher/README.md "실행 환경 검증").
"""
import argparse
import json
import os
import sys

if __package__ in (None, ""):  # `python3 launcher/make_runtime.py` 로 직접 실행하는 경우
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "launcher"

from . import ed25519, keys, runtime  # noqa: E402
from . import manifest as appmanifest  # noqa: E402
from .make_update import read_secret, set_passphrase  # noqa: E402

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))


def _write_atomic(path, content, owner_of=None):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(content)
    os.replace(tmp, path)
    if owner_of is not None and hasattr(os, "geteuid") and os.geteuid() == 0:   # sudo 로 돌렸으면 저장소 폴더 주인의 파일로 둔다(그래야 git 이 읽고 쓴다)
        st = os.stat(owner_of)
        os.chown(path, st.st_uid, st.st_gid)


def make_list(source, runtime_id, out):
    manifest = runtime.build(source, runtime_id)
    _write_atomic(out, appmanifest.canonical(manifest))
    return manifest


def sign_list(list_path, key_path, out_dir):
    """서명 전의 목록 파일을 검사하고 서명해서 out_dir 에 runtime_manifest.json / .sig 로 쓴다. 쓰기 전에 만든 서명을 곧바로 검증한다."""
    secret = read_secret(key_path)
    with open(list_path, "rb") as f:
        data = f.read(runtime.MAX_CACHE_BYTES)
    try:
        manifest = runtime.validate(json.loads(data.decode("ascii")))
    except (ValueError, UnicodeDecodeError) as e:
        raise SystemExit(f"{list_path} 는 올바른 runtime 목록이 아닙니다: {e}") from None
    canonical, signature = runtime.sign(manifest, secret)
    if canonical != data:
        raise SystemExit(f"{list_path} 가 표준 형식이 아닙니다(`make_runtime.py list` 가 만든 파일 그대로여야 합니다).")
    runtime.parse_verified(canonical, signature, ed25519.public_key(secret))
    os.makedirs(out_dir, exist_ok=True)
    _write_atomic(os.path.join(out_dir, runtime.MANIFEST_NAME), canonical, owner_of=out_dir)
    _write_atomic(os.path.join(out_dir, runtime.SIG_NAME), (signature + "\n").encode("ascii"), owner_of=out_dir)
    return manifest


def verify_dir(root, manifest_path, sig_path, public_key):
    """(Problems, 목록). 전부 해시한다."""
    with open(manifest_path, "rb") as f:
        data = f.read(runtime.MAX_CACHE_BYTES)
    with open(sig_path, "r", encoding="ascii") as f:
        signature = f.read(1024).strip()
    manifest = runtime.parse_verified(data, signature, public_key)
    problems, _ = runtime.verify_tree(root, manifest, hash_all=True)
    return problems, manifest


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("list", help="runtime 폴더 또는 zip 으로 서명 전의 목록을 만든다")
    a.add_argument("source")
    a.add_argument("--id", required=True, dest="runtime_id", help="runtime 의 이름표(영숫자 . _ + -, 예: py312-20261117)")
    a.add_argument("--out", required=True)
    b = sub.add_parser("sign", help="목록에 서명해서 launcher/ 에 놓는다 (서버 PC)")
    b.add_argument("list")
    b.add_argument("--key", required=True)
    b.add_argument("--out-dir", default=PACKAGE_DIR)
    b.add_argument("--passphrase-stdin", action="store_true", help="서명 키가 암호로 보호돼 있으면 암호를 표준 입력의 첫 줄에서 읽는다(launcher/make_update.py 의 설명)")
    c = sub.add_parser("verify", help="runtime 폴더를 서명된 목록과 전부 대조한다")
    c.add_argument("root")
    c.add_argument("--manifest", default=os.path.join(PACKAGE_DIR, runtime.MANIFEST_NAME))
    c.add_argument("--sig", default=None, help="기본은 목록 옆의 같은 이름의 .sig")
    c.add_argument("--public-key-file", default=None)
    args = p.parse_args(argv)
    try:
        if args.cmd == "list":
            m = make_list(args.source, args.runtime_id, args.out)
            print(f"[RUNTIME] {m['runtime_id']} ({len(m['files'])}개 파일, {m['total_size']:,}바이트) -> {args.out}")
        elif args.cmd == "sign":
            if args.passphrase_stdin:
                line = sys.stdin.readline()
                if not line:
                    raise SystemExit("--passphrase-stdin 인데 표준 입력에 암호가 없습니다.")
                set_passphrase(line.rstrip("\r\n"))
            m = sign_list(args.list, args.key, args.out_dir)
            print(f"[RUNTIME] 서명했습니다: {m['runtime_id']} ({len(m['files'])}개 파일, {m['total_size']:,}바이트) -> {args.out_dir}")
        else:
            sig = args.sig or os.path.splitext(args.manifest)[0] + ".sig"
            problems, m = verify_dir(args.root, args.manifest, sig, keys.load_public_key(args.public_key_file))
            if problems:
                print(f"[RUNTIME] 다릅니다: 빠진 {len(problems.missing)}, 바뀐 {len(problems.changed)}, 낯선 {len(problems.extra)}")
                for label, items in (("빠진", problems.missing), ("바뀐", problems.changed), ("낯선", problems.extra)):
                    for item in items[:10]:
                        print(f"  {label}: {item}")
                return 1
            print(f"[RUNTIME] 같습니다: {m['runtime_id']} ({len(m['files'])}개 파일)")
    except (runtime.RuntimeManifestError, OSError) as e:
        print(f"[RUNTIME] 실패: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
