#!/usr/bin/env python3
"""**사용자 PC 에서** 예비 인증서(자체 서명, ECDSA P-256, 10년, 주체 이름은 무작위)와 개인키를 만들고 **지문만** 출력한다(C-49 C).

    python server/deploy/make-spare-cert.py <출력 폴더>          # 예: python server\\deploy\\make-spare-cert.py %USERPROFILE%\\mm-spare

- 출력 폴더에 `server.crt`(인증서)와 `server.key`(개인키, 소유자만 읽는다)가 생기고, 화면에는 **지문(소문자 16진수 64자)만** 나온다.
- **개인키는 서버에 올리지 않는다.** 지금 서버에는 이 키가 필요 없다: 새 exe 에 `주,예비` 지문 목록으로 **예비 지문만** 넣어 두고, 인증서를 갈아야 할 때에야 이 폴더를 서버에 올려 단계 `R` 로 시작한다
  (server/deploy/README.md "예비 인증서와 회전"). 개인키는 암호로 보호되는 볼륨이나 USB 에 오프라인으로 보관한다.
  Windows 에서는 파일 권한(0600)이 적용되지 않으므로 자기 사용자 폴더 안에 만들고, 오프라인 매체로 옮긴 뒤 원본을 지운다.
- 지문은 **사용자에게만 직접 전달**한다(저장소, 로그, 메시지에 적지 않는다).
- 안전장치: 저장소(git) 폴더 안에는 만들지 않는다(개인키가 커밋되는 사고를 막는다). 이미 `server.crt` 나 `server.key` 가 있으면 덮어쓰지 않는다.
- openssl 이 필요하다(Linux/macOS 는 기본, Windows 는 Git for Windows 의 `usr\\bin\\openssl.exe` 를 자동으로 찾는다). 표준 라이브러리만 쓴다.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)                       # common 패키지
sys.path.insert(0, os.path.join(ROOT, "server"))

import tlsutil  # noqa: E402


def inside_git_repo(path):
    cur = os.path.abspath(path)
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    out = os.path.abspath(argv[0])
    if inside_git_repo(out):
        print(f"저장소(git) 폴더 안에는 만들지 않습니다: {out}\n개인키가 커밋되는 사고를 막으려는 것입니다. 저장소 밖의 폴더를 주세요.", file=sys.stderr)
        return 1
    cert, key = os.path.join(out, tlsutil.CERT_NAME), os.path.join(out, tlsutil.KEY_NAME)
    if os.path.exists(cert) or os.path.exists(key):
        print(f"{out} 에 이미 {tlsutil.CERT_NAME} 나 {tlsutil.KEY_NAME} 가 있습니다. 덮어쓰지 않습니다.", file=sys.stderr)
        return 1
    os.makedirs(out, mode=0o700, exist_ok=True)
    try:
        tlsutil.generate_cert(cert, key)
    except (RuntimeError, OSError) as e:
        print(f"인증서를 만들지 못했습니다: {e}", file=sys.stderr)
        return 1
    print(tlsutil.fingerprint_of_pem_file(cert))
    print(f"[예비 인증서] {out}\n  - 개인키({tlsutil.KEY_NAME})는 서버에 올리지 않고 오프라인으로 보관하세요. 위 지문만 새 exe 에 `주,예비` 로 넣습니다.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
