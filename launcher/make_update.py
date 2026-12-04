"""릴리스 도구(서버 PC 에서 배포할 때 deploy.sh 가 부른다): 서명 키 만들기, 프로그램 파일 목록을 만들어 서명하기. 표준 라이브러리만 쓴다.

    python3 launcher/make_update.py genkey /etc/machinemusume/update-signing.key       # 새 서명 키(파일은 소유자만 읽는다). 공개키(16진수)를 출력한다
    python3 launcher/make_update.py pubkey /etc/machinemusume/update-signing.key       # 키 파일의 공개키를 출력한다
    python3 launcher/make_update.py build --root <릴리스 폴더> --version v0.3.0 --commit <커밋> --key <키 파일>
                                                                                        # <릴리스 폴더>/update/manifest.json 과 manifest.sig 를 만든다
    python3 launcher/make_update.py build --channel code --root <릴리스 폴더> --version v0.7.0 --commit <커밋> --key <키 파일> [--min-exe N]
                                                                                        # 런처 자신의 코드 묶음(launcher/ 와 tools/launcher_gui/)을 <릴리스 폴더>/update-code/ 에 만든다
                                                                                        # (manifest.json, manifest.sig, files/launcher/..., files/launcher_gui/...). launcher/SELF_UPDATE.md

**개인키는 서버 운영 계정(mmserver)이 읽지 못하는 곳에 둔다**(root 소유 0600). 로비 서버는 결과(목록, 서명)와 파일만 읽어서 내주고 서명은 못 한다.
공개키는 비밀이 아니고 런처에 내장된다(`launcher/update_public_key.txt`). 키를 바꾸면 이미 설치된 런처는 새 업데이트를 받지 못한다.

**개인키를 암호로 보호한다**(C-49 D①): 키 파일을 `mmkey1$...` 형식으로 암호화해 두면 서버에 root 로 침입해도 **파일만으로는 서명할 수 없다**(암호는 배포할 때만 사람이 넣는다).
    python3 launcher/make_update.py protect /etc/machinemusume/update-signing.key --passphrase-stdin     # 지금 평문 키를 암호로 보호한다(제자리, 공개키는 그대로). 암호는 12자 이상
    python3 launcher/make_update.py genkey 새키 --encrypt --passphrase-stdin                             # 처음부터 암호로 보호된 키(예비 서명 키를 서버 밖에서 만들 때)
`build`, `pubkey`, `make_runtime.py sign` 은 암호로 보호된 키를 받으면 **`--passphrase-stdin`**(표준 입력의 첫 줄)이나 키보드(터미널일 때)로 암호를 받는다. 틀리면 끝낸다.
형식: 암호에서 scrypt(N=2^17, r=8, p=1, 솔트 16바이트)로 64바이트를 만들어 앞 32바이트는 HMAC-SHA256 으로 만든 패드로 키를 가리고(XOR), 뒤 32바이트로 HMAC-SHA256 인증 값을 붙인다
(암호가 틀리거나 파일이 바뀌면 인증 값이 맞지 않는다). 표준 라이브러리만 쓴다. **암호를 잃으면 키를 쓸 수 없다**(그러면 예비 서명 키로 갈아야 한다: launcher/README.md).
"""
import argparse
import base64
import getpass
import hashlib
import hmac
import os
import shutil
import sys

if __package__ in (None, ""):  # `python3 launcher/make_update.py` 로 직접 실행하는 경우
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "launcher"

from . import ed25519, manifest  # noqa: E402


KEY_PREFIX = "mmkey1$"
KDF_N, KDF_R, KDF_P = 2 ** 17, 8, 1
KDF_MAX_N = 2 ** 20                    # 파일이 요구하는 비용의 상한(깨진 파일이 메모리를 쓰게 하지 않는다)
MIN_PASSPHRASE = 12
PASSPHRASE = None                       # `--passphrase-stdin` 으로 받은 암호(CLI 가 정한다)


def set_passphrase(text):
    global PASSPHRASE
    PASSPHRASE = text


def _kdf(passphrase, salt, n, r, p):
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=128 * r * (n + p + 2) + (1 << 20), dklen=64)


def _mac(mac_key, params, salt, ct):
    return hmac.new(mac_key, b"mmkey1|" + params.encode("ascii") + b"|" + salt + ct, hashlib.sha256).digest()


def encrypt_secret(secret, passphrase):
    """32바이트 서명 키를 암호로 가려 `mmkey1$N$r$p$솔트$암호문$인증값`(한 줄)로 만든다."""
    if len(passphrase) < MIN_PASSPHRASE:
        raise SystemExit(f"암호는 {MIN_PASSPHRASE}자 이상이어야 합니다.")
    salt = os.urandom(16)
    k = _kdf(passphrase, salt, KDF_N, KDF_R, KDF_P)
    pad = hmac.new(k[:32], b"mmkey1/pad", hashlib.sha256).digest()
    ct = bytes(a ^ b for a, b in zip(secret, pad))
    params = f"{KDF_N}${KDF_R}${KDF_P}"
    mac = _mac(k[32:], params, salt, ct)
    return "$".join(["mmkey1", params, base64.b64encode(salt).decode("ascii"), base64.b64encode(ct).decode("ascii"), base64.b64encode(mac).decode("ascii")])


def decrypt_secret(text, passphrase):
    """`encrypt_secret` 의 반대. 암호가 틀렸거나 파일이 바뀌었거나 깨졌으면 SystemExit."""
    try:
        scheme, n, r, p, salt_b64, ct_b64, mac_b64 = text.strip().split("$")
        n, r, p = int(n), int(r), int(p)
        salt, ct, mac = base64.b64decode(salt_b64, validate=True), base64.b64decode(ct_b64, validate=True), base64.b64decode(mac_b64, validate=True)
        if scheme != "mmkey1" or not (2 <= n <= KDF_MAX_N and n & (n - 1) == 0 and 1 <= r <= 32 and 1 <= p <= 16) or len(ct) != 32 or len(mac) != 32:
            raise ValueError("형식")
    except (ValueError, TypeError):
        raise SystemExit("암호로 보호된 서명 키 파일이 깨졌습니다.") from None
    k = _kdf(passphrase, salt, n, r, p)
    if not hmac.compare_digest(_mac(k[32:], f"{n}${r}${p}", salt, ct), mac):
        raise SystemExit("서명 키의 암호가 틀렸거나 파일이 바뀌었습니다.")
    pad = hmac.new(k[:32], b"mmkey1/pad", hashlib.sha256).digest()
    return bytes(a ^ b for a, b in zip(ct, pad))


def _passphrase_for(path):
    if PASSPHRASE is not None:
        return PASSPHRASE
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass(f"{path} 서명 키의 암호: ")
    raise SystemExit(f"{path} 는 암호로 보호된 서명 키입니다. 암호가 필요합니다(--passphrase-stdin 으로 표준 입력의 첫 줄에 주세요).")


def is_protected(path):
    try:
        with open(path, "r", encoding="ascii") as f:
            return f.read(len(KEY_PREFIX)) == KEY_PREFIX
    except (OSError, ValueError):
        return False


def read_secret(path, passphrase=None):
    """서명 키 파일 -> 32바이트. 평문(16진수 64자 한 줄, 옛 방식)과 암호로 보호된 `mmkey1$...` 를 둘 다 읽는다. 후자는 passphrase 나 `set_passphrase`, 터미널 입력이 필요하다."""
    with open(path, "r", encoding="ascii") as f:
        text = f.read(600).strip()
    if text.startswith(KEY_PREFIX):
        return decrypt_secret(text, passphrase if passphrase is not None else _passphrase_for(path))
    try:
        secret = bytes.fromhex(text)
    except ValueError:
        secret = b""
    if len(secret) != 32:
        raise SystemExit(f"{path} 는 서명 키 파일이 아닙니다 (16진수 64자 한 줄이거나 암호로 보호된 mmkey1$ 형식이어야 합니다).")
    return secret


def _write_private(path, text):
    """소유자만 읽는 파일을 임시 파일에 써서 바꿔치기한다."""
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(text + "\n")
        f.flush()
        os.fsync(f.fileno())
    return tmp


def genkey(path, encrypt=False, passphrase=None):
    if os.path.exists(path):
        raise SystemExit(f"{path} 가 이미 있습니다. 서명 키를 덮어쓰면 이미 설치된 런처가 업데이트를 받지 못합니다. 지우고 다시 하려면 직접 지우세요.")
    os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
    secret = os.urandom(32)
    if encrypt and (passphrase if passphrase is not None else PASSPHRASE) is None:
        raise SystemExit("--encrypt 는 암호가 필요합니다(--passphrase-stdin).")
    body = encrypt_secret(secret, passphrase if passphrase is not None else PASSPHRASE) if encrypt else secret.hex()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(body + "\n")
    return ed25519.public_key(secret).hex()


def protect(path, passphrase=None):
    """평문 서명 키 파일을 **제자리에서** 암호로 보호한다(공개키는 그대로). 암호화한 것을 다시 풀어 같은 키인지 확인한 뒤에야 바꾸고, 평문이던 파일의 내용은 0 으로 덮어쓴다
    (SSD 와 파일 시스템의 저널에는 옛 내용이 남을 수 있어서 완벽한 삭제는 아니다: 이미 노출됐다고 의심되면 키를 갈아야 한다). 공개키(16진수)를 돌려준다."""
    if is_protected(path):
        raise SystemExit(f"{path} 는 이미 암호로 보호돼 있습니다.")
    passphrase = passphrase if passphrase is not None else PASSPHRASE
    if passphrase is None:
        raise SystemExit("암호가 필요합니다(--passphrase-stdin).")
    secret = read_secret(path)
    body = encrypt_secret(secret, passphrase)
    if decrypt_secret(body, passphrase) != secret:        # 쓰기 전에 되풀어 본다
        raise SystemExit("암호화한 키를 다시 풀었더니 달라서 중단합니다(바꾸지 않았다).")
    tmp = _write_private(path, body)
    size = os.path.getsize(path)
    with open(path, "r+b") as old:                         # 평문 내용을 덮어쓴다
        old.write(b"0" * size)
        old.flush()
        os.fsync(old.fileno())
    os.replace(tmp, path)
    return ed25519.public_key(secret).hex()


def build(root, version, commit, key_path, out=None):
    out = out or os.path.join(root, "update")
    secret = read_secret(key_path)
    m = manifest.build(root, version, commit)
    data, signature = manifest.sign(m, secret)
    manifest.parse_verified(data, signature, ed25519.public_key(secret))  # 만든 것을 곧바로 검증한다(쓰기 전에)
    os.makedirs(out, exist_ok=True)
    for name, content in (("manifest.json", data), ("manifest.sig", (signature + "\n").encode("ascii"))):
        tmp = os.path.join(out, name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(content)
        os.replace(tmp, os.path.join(out, name))
    return m, out


CODE_SOURCES = {"launcher": "launcher", "launcher_gui": "tools/launcher_gui"}   # 코드 묶음의 폴더 <- 릴리스 폴더 안의 원본 위치


def _write_signed(out, data, signature):
    os.makedirs(out, exist_ok=True)
    for name, content in (("manifest.json", data), ("manifest.sig", (signature + "\n").encode("ascii"))):
        tmp = os.path.join(out, name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(content)
        os.replace(tmp, os.path.join(out, name))


def assemble_code(root, files_dir):
    """런처 코드 묶음의 파일 트리를 만든다(서명은 하지 않는다): root 의 launcher/ 와 tools/launcher_gui/ 에서 빼는 것(시험, 문서, 공개키, 만드는 도구, exe 진입 파일,
    아이콘 원본)을 뺀 파일을 files_dir/launcher/..., files_dir/launcher_gui/... 로 복사한다. files_dir 은 먼저 비운다. 원본이 하나라도 없으면 거절한다
    (한쪽만 새 코드면 서로 어긋난다). exe 를 만들 때 이 트리가 exe 에서 import 되는지 보는 데도 쓴다(`MachineMusume.exe --selftest <files_dir>`)."""
    for top, src in CODE_SOURCES.items():
        if not os.path.isdir(os.path.join(root, *src.split("/"))):
            raise SystemExit(f"런처 코드 묶음의 원본이 없습니다: {src}")
    shutil.rmtree(files_dir, ignore_errors=True)
    for top, src in CODE_SOURCES.items():
        base = os.path.join(root, *src.split("/"))
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                rel = top + "/" + os.path.relpath(full, base).replace(os.sep, "/")
                if manifest.is_excluded(rel, manifest.CODE_PRODUCT):
                    continue
                if os.path.islink(full):
                    raise SystemExit(f"심볼릭 링크는 넣을 수 없다: {rel}")
                dest = os.path.join(files_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copyfile(full, dest)


def build_code(root, version, commit, key_path, out=None, min_exe=0):
    """런처 자신의 코드 묶음을 만든다: assemble_code 로 <out>/files/ 에 복사하고, 복사한 것으로 목록을 만들어 서명한다(서명한 파일이 곧 서버가 내줄 파일이다)."""
    out = out or os.path.join(root, "update-code")
    secret = read_secret(key_path)
    files_dir = os.path.join(out, "files")
    assemble_code(root, files_dir)
    m = manifest.build(files_dir, version, commit, product=manifest.CODE_PRODUCT, min_exe=min_exe)
    data, signature = manifest.sign(m, secret, manifest.CODE_PRODUCT)
    manifest.parse_verified(data, signature, ed25519.public_key(secret), manifest.CODE_PRODUCT)  # 만든 것을 곧바로 검증한다(쓰기 전에)
    _write_signed(out, data, signature)
    return m, out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    pw = argparse.ArgumentParser(add_help=False)
    pw.add_argument("--passphrase-stdin", action="store_true", help="서명 키의 암호를 표준 입력의 첫 줄에서 읽는다(명령행 인자나 환경변수로 주지 않는다)")
    g = sub.add_parser("genkey", parents=[pw])
    g.add_argument("path")
    g.add_argument("--encrypt", action="store_true", help="암호로 보호된 키를 만든다(--passphrase-stdin 필요)")
    sub.add_parser("pubkey", parents=[pw]).add_argument("path")
    sub.add_parser("protect", parents=[pw], help="평문 서명 키 파일을 제자리에서 암호로 보호한다").add_argument("path")
    a = sub.add_parser("assemble", help="런처 코드 묶음의 파일 트리만 만든다(서명 없음). exe 를 만들 때 --selftest 에 쓴다")
    a.add_argument("--root", required=True, help="저장소(또는 릴리스) 루트")
    a.add_argument("--out", required=True, help="만들 폴더(먼저 비운다)")
    b = sub.add_parser("build", parents=[pw])
    b.add_argument("--root", required=True)
    b.add_argument("--version", required=True)
    b.add_argument("--commit", required=True)
    b.add_argument("--key", required=True)
    b.add_argument("--out", default=None)
    b.add_argument("--channel", choices=("client", "code"), default="client", help="client: 클라이언트 프로그램 파일(기본), code: 런처 자신의 코드")
    b.add_argument("--min-exe", type=int, default=0, help="(code) 이 코드가 필요로 하는 exe 의 최소 빌드 번호(exe 의 exe_build.txt). 0 이면 적지 않는다")
    args = p.parse_args(argv)
    if getattr(args, "passphrase_stdin", False):
        line = sys.stdin.readline()
        if not line:
            raise SystemExit("--passphrase-stdin 인데 표준 입력에 암호가 없습니다.")
        set_passphrase(line.rstrip("\r\n"))
    if args.cmd == "genkey":
        print(genkey(args.path, encrypt=args.encrypt))
    elif args.cmd == "protect":
        print(protect(args.path))
    elif args.cmd == "pubkey":
        print(ed25519.public_key(read_secret(args.path)).hex())
    elif args.cmd == "assemble":
        assemble_code(args.root, args.out)
        print(f"[ASSEMBLE] 런처 코드 트리를 만들었습니다 -> {args.out}")
    elif args.channel == "code":
        m, out = build_code(args.root, args.version, args.commit, args.key, args.out, args.min_exe)
        print(f"[UPDATE] 런처 코드 {m['version']} ({len(m['files'])}개 파일, {m['total_size']:,}바이트) -> {out}")
    else:
        m, out = build(args.root, args.version, args.commit, args.key, args.out)
        print(f"[UPDATE] {m['version']} ({len(m['files'])}개 파일, {m['total_size']:,}바이트) -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
