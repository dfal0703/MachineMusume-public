"""서버 주소가 **평문으로 남아 있는 곳**을 찾는다 (빌드한 exe 와 설정 폴더를 점검한다). 찾은 위치만 알리고 **주소는 절대 출력하지 않는다**.

    python tools/package/check_exposure.py 서버주소[:포트] [경로 ...]
    python tools/package/check_exposure.py 서버주소 dist\\launcher\\MachineMusume.exe     exe 안(PyInstaller 가 압축해 둔 항목까지)을 찾는다

경로를 주지 않으면 이 PC의 설정 폴더 둘을 본다: `%LOCALAPPDATA%\\MM`(런처 설정, 로그. 프로그램 폴더 안의 `runtime` 은 건너뛴다)과 `%APPDATA%\\MachineMusume`(클라이언트 설정).
주소가 평문으로 있으면 종료 코드 1, 없으면 0 이다. 찾는 것: 주소의 여러 표기(`host`, `host:포트`, `[host]:포트`)를 UTF-8, UTF-16, 그리고 zlib 으로 압축된 덩어리 안에서.

**이 도구가 확인하지 못하는 것**: 접속하는 순간의 주소(`netstat`, 패킷 캡처), 가린 토큰을 코드로 푸는 것(가림막은 암호화가 아니다, `common/addrcode.py`), 다른 압축 방식, 실행 중인 프로세스의 메모리.
"""
import os
import re
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from common import addrcode  # noqa: E402

SKIP_DIRS = ("runtime", "__pycache__", "site-packages", ".git")      # 이 프로그램이 주소를 적을 리 없는 곳(파이썬 실행 환경)
MAX_FILE = 1 << 30                                                  # 1GiB 보다 큰 파일은 건너뛴다
ZLIB_START = re.compile(rb"\x78[\x01\x5e\x9c\xda]")
CHUNK = 4 << 20
MAX_INFLATE = 64 << 20


def needles_for(server):
    """찾을 바이트열들: 주소의 표기마다 UTF-8 과 UTF-16 LE. (너무 짧아서 다른 글에 섞일 표기는 뺀다)"""
    out = []
    for v in addrcode.variants(server):
        if len(v) < 4:
            continue
        for enc in ("utf-8", "utf-16-le"):
            out.append((v.encode(enc), enc))
    return out


def find_in_bytes(data, needles, deep=False):
    """data 안에서 찾은 위치의 종류 목록: "평문 UTF-8", "평문 UTF-16", (deep 이면) "압축 안". 주소 자체는 돌려주지 않는다."""
    found = []
    low = data
    for needle, enc in needles:
        if needle in low:
            kind = "평문 UTF-8" if enc == "utf-8" else "평문 UTF-16"
            if kind not in found:
                found.append(kind)
    if deep and "압축 안" not in found:
        view = memoryview(data)
        for m in ZLIB_START.finditer(data):
            d = zlib.decompressobj()
            try:
                out = d.decompress(view[m.start():m.start() + CHUNK], MAX_INFLATE)
            except zlib.error:
                continue
            if len(out) >= 8 and any(n in out for n, _ in needles):
                found.append("압축 안")
                break
    return found


def scan_file(path, needles, deep=None):
    """(찾은 종류 목록, 건너뛴 이유). exe 와 dll 은 기본으로 압축 안까지 본다."""
    try:
        size = os.path.getsize(path)
        if size > MAX_FILE:
            return [], "너무 큼"
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        return [], f"읽을 수 없음: {e.strerror or type(e).__name__}"
    if deep is None:
        deep = path.lower().endswith((".exe", ".dll", ".bin", ".dat"))
    return find_in_bytes(data, needles, deep=deep), ""


def walk(paths):
    for p in paths:
        if os.path.isfile(p):
            yield p
        elif os.path.isdir(p):
            for root, dirs, files in os.walk(p, followlinks=False):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(root, d))]
                for name in sorted(files):
                    full = os.path.join(root, name)
                    if not os.path.islink(full):
                        yield full


def default_paths():
    out = []
    local = os.environ.get("LOCALAPPDATA")
    roaming = os.environ.get("APPDATA")
    if local:
        out.append(os.path.join(local, "MM"))
    if roaming:
        out.append(os.path.join(roaming, "MachineMusume"))
    if os.environ.get("MACHINEMUSUME_CONFIG_DIR"):
        out.append(os.environ["MACHINEMUSUME_CONFIG_DIR"])
    return out


def check(server, paths, out=print):
    """paths 안에서 server 의 평문을 찾는다. 찾은 (경로, 종류들)의 목록을 돌려주고 결과를 out 으로 알린다. 주소는 출력하지 않는다."""
    needles = needles_for(server)
    if not needles:
        raise ValueError("서버 주소가 너무 짧거나 비어 있다")
    hits, scanned, skipped = [], 0, []
    for path in walk(paths):
        kinds, why = scan_file(path, needles)
        scanned += 1
        if why:
            skipped.append((path, why))
        elif kinds:
            hits.append((path, kinds))
    for path, kinds in hits:
        out(f"[평문 노출] {path}  ({', '.join(kinds)})")
    for path, why in skipped:
        out(f"[건너뜀] {path}  ({why})")
    out(f"검사한 파일 {scanned}개: " + (f"평문 주소가 {len(hits)}곳에서 나왔습니다." if hits else "평문 주소는 나오지 않았습니다."))
    return hits


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    server, paths = argv[0], argv[1:] or default_paths()
    if not paths:
        print("검사할 경로가 없습니다 (경로를 주세요)", file=sys.stderr)
        return 2
    try:
        hits = check(server, paths)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
