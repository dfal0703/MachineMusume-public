"""프로그램 파일 목록(매니페스트): 만들기, 서명, 검증, 설치된 폴더와 대조. 표준 라이브러리만 쓴다.

한 릴리스의 클라이언트 프로그램 파일(client/, sim/, sdk/, common/)을 `{path, size, sha256}` 로 적은 JSON 이다.
릴리스 때 서버 PC 가 만들어 Ed25519 로 서명하고(서명 개인키는 root 만 읽는 파일), 런처는 공개키로 서명을 확인한 뒤에만 이 목록을 믿는다.
그 목록으로 파일마다 SHA-256 을 대조해서 어긋난 것만 다시 받고, 실행 전에 설치된 폴더 전체를 같은 방식으로 검사한다.

**목록에 없는 파일도 위반이다.** 파이썬은 import 경로에 `.py` 가 하나 더 생기거나 `__pycache__` 의 `.pyc` 가 바뀌면 그 코드를 그대로 실행한다.
그래서 관리하는 폴더 안의 낯선 파일(`__pycache__` 포함)은 지우고, 실행은 `-B`(바이트코드를 쓰지 않음)로 한다.

같은 형식이 두 가지 목록(product)에 쓰인다: 클라이언트 프로그램 파일(`machinemusume`: client sim sdk common)과 런처 자신의 코드
(`machinemusume-code`: launcher launcher_gui, launcher/SELF_UPDATE.md). 어느 쪽인지는 목록의 `product` 가 정하고, 경로 규칙과 낯선 파일 검사는 그 product 의
폴더에만 적용된다. 옛 런처는 클라이언트 목록만 알아서 코드 목록을 받지 않는다(채널이 다르다).

서명하는 바이트는 `canonical()` 의 결과다(키를 정렬한 JSON). 서버는 그 바이트를 그대로 `manifest.json` 으로 내려 주고 런처는 받은 바이트에 서명을 검증한 뒤에
파싱한다(파싱한 결과를 다시 직렬화해서 비교하지 않는다).
"""
import base64
import hashlib
import json
import os
import re

from . import ed25519

FORMAT = 1
PRODUCT = "machinemusume"
CODE_PRODUCT = "machinemusume-code"
MANAGED_DIRS = ("client", "sim", "sdk", "common")   # 런처가 관리하는(= 사용자가 고치면 안 되는) 폴더
CODE_DIRS = ("launcher", "launcher_gui")            # 런처 코드 목록의 폴더 (서버 PC 의 launcher/ 와 tools/launcher_gui/)
PRODUCT_DIRS = {PRODUCT: MANAGED_DIRS, CODE_PRODUCT: CODE_DIRS}
# 런처 코드 묶음에서 뺀다: 신뢰의 뿌리(공개키)와 exe 안의 runtime 과 짝인 목록은 exe 와 함께만 바뀐다. 만드는 도구와 exe 진입 파일, 창 아이콘 원본도 필요 없다
CODE_EXCLUDED_NAMES = ("update_public_key.txt", "runtime_manifest.json", "runtime_manifest.sig", "build_exe.bat", "exe_entry.py", "entry.py")
MAX_PATH_CHARS = 200
MAX_FILES = 200_000
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+\-]*")  # 점으로 시작하는 이름(.git, .env 등)과 공백, 한글, 특수문자는 받지 않는다


class ManifestError(ValueError):
    """매니페스트가 규칙에 어긋나거나 서명이 틀렸다."""


def dirs_of(product):
    """product 의 관리하는 폴더들. 모르는 product 면 ManifestError."""
    try:
        return PRODUCT_DIRS[product]
    except (KeyError, TypeError):
        raise ManifestError(f"지원하지 않는 매니페스트다 (product={product!r})") from None


def check_path(path, dirs=MANAGED_DIRS):
    """매니페스트의 경로가 안전한지 본다: 관리하는 폴더(dirs) 안의 상대 경로이고 `/` 로만 나눈다. 통과하면 그대로 돌려준다.
    `..`, 절대 경로, 드라이브 글자, 역슬래시, 윈도우 예약 이름(CON, NUL...), 끝의 점이나 공백을 막는다 (파일을 다른 곳에 쓰게 하는 공격 방지)."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS:
        raise ManifestError(f"경로가 올바르지 않다: {path!r}")
    parts = path.split("/")
    if len(parts) < 2 or parts[0] not in dirs:
        raise ManifestError(f"경로는 {list(dirs)} 폴더 안이어야 한다: {path!r}")
    for part in parts:
        if not _SEGMENT.fullmatch(part) or part.endswith(".") or part in (".", ".."):
            raise ManifestError(f"경로의 이름이 올바르지 않다: {path!r}")
        if part.split(".")[0].lower() in _WINDOWS_RESERVED:
            raise ManifestError(f"윈도우 예약 이름은 쓸 수 없다: {path!r}")
    return path


def is_excluded(rel_path, product=PRODUCT):
    """릴리스 파일에서 빼는 것: 시험, 문서, 화면 캡처, 바이트코드, 버전 관리 흔적. 런처 코드(CODE_PRODUCT)는 더해서
    만드는 도구(`make_*`), CODE_EXCLUDED_NAMES, `assets/` 를 뺀다."""
    parts = rel_path.split("/")
    name = parts[-1]
    if (any(p in ("__pycache__", "screenshots", ".git") or p.startswith(".") for p in parts) or name.startswith("test_")
            or name.endswith((".pyc", ".pyo", ".md")) or name in ("conftest.py",)):
        return True
    return product == CODE_PRODUCT and (name.startswith("make_") or name in CODE_EXCLUDED_NAMES or "assets" in parts[:-1])


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build(root, version, commit, dirs=None, product=PRODUCT, min_exe=0):
    """root 아래 dirs(기본: product 의 폴더들)의 파일로 매니페스트(dict)를 만든다. 같은 입력이면 같은 결과다(정렬, 시각 없음).
    min_exe(런처 코드 목록만): 이 코드가 필요로 하는 exe 의 최소 빌드 번호. 0 이면 목록에 적지 않는다."""
    dirs = dirs if dirs is not None else dirs_of(product)
    files = []
    for top in dirs:
        base = os.path.join(root, top)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                if is_excluded(rel, product):
                    continue
                if os.path.islink(full):
                    raise ManifestError(f"심볼릭 링크는 넣을 수 없다: {rel}")
                files.append({"path": check_path(rel, dirs_of(product)), "size": os.path.getsize(full), "sha256": sha256_file(full)})
    files.sort(key=lambda f: f["path"])
    manifest = {"format": FORMAT, "product": product, "version": version, "commit": commit, "files": files,
                "total_size": sum(f["size"] for f in files)}
    if min_exe:
        manifest["min_exe"] = min_exe
    validate(manifest, product)
    return manifest


def validate(manifest, product=PRODUCT):
    """모양과 규칙을 검사한다(서명 확인과는 별개). product 가 아닌 목록은 거절한다(클라이언트 목록 자리에 코드 목록이 오는 것을 막는다).
    어긋나면 ManifestError, 통과하면 manifest 를 그대로 돌려준다."""
    if not isinstance(manifest, dict):
        raise ManifestError("매니페스트는 객체여야 한다")
    if manifest.get("format") != FORMAT or manifest.get("product") != product:
        raise ManifestError(f"지원하지 않는 매니페스트다 (format={manifest.get('format')!r}, product={manifest.get('product')!r}, 기대한 product={product!r})")
    dirs = dirs_of(product)
    if "min_exe" in manifest and (product != CODE_PRODUCT or type(manifest["min_exe"]) is not int or not (1 <= manifest["min_exe"] <= 1_000_000)):
        raise ManifestError(f"min_exe 가 올바르지 않다: {manifest['min_exe']!r}")
    for key in ("version", "commit"):
        if not isinstance(manifest.get(key), str) or not manifest[key] or len(manifest[key]) > 100:
            raise ManifestError(f"{key} 가 올바르지 않다")
    files = manifest.get("files")
    if not isinstance(files, list) or not (1 <= len(files) <= MAX_FILES):
        raise ManifestError("files 는 비어 있지 않은 목록이어야 한다")
    seen, total = set(), 0
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != {"path", "size", "sha256"}:
            raise ManifestError(f"파일 항목의 모양이 올바르지 않다: {entry!r}")
        path = check_path(entry["path"], dirs)
        if type(entry["size"]) is not int or entry["size"] < 0:
            raise ManifestError(f"크기가 올바르지 않다: {path}")
        if not isinstance(entry["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
            raise ManifestError(f"sha256 이 올바르지 않다: {path}")
        key = path.lower()  # 윈도우는 대소문자를 구분하지 않으므로 대소문자만 다른 두 경로는 한 파일이다
        if key in seen:
            raise ManifestError(f"같은 경로가 두 번 있다(대소문자 무시): {path}")
        seen.add(key)
        total += entry["size"]
    if manifest.get("total_size") != total:
        raise ManifestError("total_size 가 파일 크기의 합과 다르다")
    return manifest


def canonical(manifest):
    """서명하는 바이트: 키를 정렬한 JSON(공백 없음, ASCII)."""
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def sign(manifest, secret, product=PRODUCT):
    """(매니페스트 바이트, 서명 base64 문자열)."""
    validate(manifest, product)
    data = canonical(manifest)
    return data, base64.b64encode(ed25519.sign(secret, data)).decode("ascii")


def parse_verified(data, signature_b64, public, product=PRODUCT):
    """받은 매니페스트 바이트와 서명을 공개키로 검증한 뒤에만 파싱해서 돌려준다. 서명이 틀리거나 product 가 다르면 ManifestError."""
    try:
        signature = base64.b64decode(signature_b64, validate=True)
    except (ValueError, TypeError):
        raise ManifestError("서명 형식이 올바르지 않다") from None
    if not ed25519.verify_any(public, data, signature):       # 공개키는 하나, 또는 (지금 키, 예비 키): 하나라도 맞으면 통과
        raise ManifestError("매니페스트의 서명이 맞지 않는다 (위조되었거나 다른 키로 서명됨)")
    try:
        manifest = json.loads(data.decode("ascii"))
    except (ValueError, UnicodeDecodeError):
        raise ManifestError("매니페스트가 JSON 이 아니다") from None
    if canonical(manifest) != data:  # 서명한 바이트가 표준 형식이 아니면(중복 키 등으로 파서가 다르게 읽을 수 있다) 받지 않는다
        raise ManifestError("매니페스트가 표준 형식이 아니다")
    return validate(manifest, product)


class Problems:
    """설치된 폴더와 매니페스트의 차이."""

    def __init__(self):
        self.missing, self.changed, self.extra = [], [], []

    def __bool__(self):
        return bool(self.missing or self.changed or self.extra)

    def __repr__(self):
        return f"Problems(missing={self.missing}, changed={self.changed}, extra={self.extra})"

    @property
    def need_download(self):
        return self.missing + self.changed


def verify_tree(root, manifest):
    """root 의 관리하는 폴더가 매니페스트와 같은지 본다: 빠진 파일, 내용이 다른 파일, 목록에 없는 낯선 파일(__pycache__ 포함)."""
    problems = Problems()
    dirs = PRODUCT_DIRS.get(manifest.get("product"), MANAGED_DIRS)
    wanted = {f["path"]: f for f in manifest["files"]}
    for path, entry in wanted.items():
        full = os.path.join(root, *path.split("/"))
        if os.path.islink(os.path.join(root, path.split("/")[0])):  # 관리하는 폴더가 링크면 안의 파일을 믿지 않는다 (아래에서 링크 자체를 낯선 것으로 센다)
            problems.missing.append(path)
        elif os.path.islink(full) or not os.path.isfile(full):
            (problems.changed if os.path.lexists(full) else problems.missing).append(path)
        elif os.path.getsize(full) != entry["size"] or sha256_file(full) != entry["sha256"]:
            problems.changed.append(path)
    for top in dirs:
        base = os.path.join(root, top)
        if not os.path.lexists(base):
            continue
        if os.path.islink(base):  # 관리하는 폴더 자체가 링크면 파일이 설치 폴더 밖에 있게 된다
            problems.extra.append(top)
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            for name in dirnames + filenames:
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                if os.path.islink(full):
                    problems.extra.append(rel)
                elif os.path.isfile(full) and rel not in wanted:
                    problems.extra.append(rel)
                # 빈 폴더와 파일이 있는 폴더는 위험하지 않다. 위 두 경우(낯선 파일, 링크)만 센다
    problems.missing.sort(), problems.changed.sort(), problems.extra.sort()
    return problems
