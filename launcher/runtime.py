"""실행 환경(runtime) 검증: 서명된 파일 목록으로 설치된 `설치폴더/runtime` 을 확인한다. 표준 라이브러리만 쓴다.

runtime 은 임베디드 파이썬 + 고정 의존성(약 330MB, 3천여 개 파일)이고 exe 안의 zip 에서 풀려 설치 폴더에 놓인다. 프로그램 파일(client, sim, ...)처럼
서버가 내려 주지 않으므로(크기) **exe 가 품은 서명된 목록**이 기준이다. 목록은 `launcher/runtime_manifest.json` 과 `runtime_manifest.sig`(서버 PC 가
업데이트와 같은 키로 서명한다)이고 exe 를 만들 때 공개키와 함께 들어간다. 설치 폴더의 파일을 지우거나 바꿔도 이 목록은 건드릴 수 없다.

확인하는 것(실행 전마다):
- **파일 집합이 목록과 같다**: 목록에 없는 낯선 파일(.py, .pyd, .dll, `__pycache__` 의 .pyc 포함)과 링크는 지우고(`remove_extra`), 빠진 파일이 있으면 실패한다.
- **크기가 같다**, 그리고 내용(SHA-256)이 같다. 전부 해시하면 약 4초가 걸려서 두 단계로 나눈다:
  - 처음(또는 목록이 바뀐 뒤)에는 **전부** 해시하고, 통과하면 파일마다 (크기, 수정 시각)을 `설치폴더/runtime.check.json` 에 적어 둔다.
  - 그 뒤에는 **코드를 직접 싣는 파일**(`.py .pyc .pth .exe .zip .bat ...`, `python*.dll`, `vcruntime*.dll`)은 매번 해시하고, 큰 `.dll`/`.pyd` 는 (크기, 수정 시각)이 적어 둔 값과 다를 때만 해시한다.

한계(정직하게): 사용자 PC 에서 파일을 쓸 수 있는 프로그램은 같은 크기로 `.dll` 을 바꾸고 수정 시각과 `runtime.check.json` 까지 맞출 수 있다. 이것은 **실수로 깨진 파일,
낯선 파일을 떨어뜨리는 식의 바꿔치기, 반쯤 풀린 설치**를 잡는 것이고, 그 PC 의 관리자 권한을 가진 공격자나 exe 자체의 바꿔치기(exe 코드 서명이 막는다)는 막지 못한다.
"""
import base64
import hashlib
import json
import os
import re
import sys
import time
import zipfile

from . import _paths  # noqa: F401
from . import ed25519
from . import manifest as appmanifest
from .connection import LauncherError

FORMAT = 1
PRODUCT = "machinemusume-runtime"
MANIFEST_NAME, SIG_NAME = "runtime_manifest.json", "runtime_manifest.sig"
CACHE_NAME = "runtime.check.json"
MARKER = ".runtime_id"           # 클라이언트의 창이 runtime 폴더 맨 위에 적는 표식(목록에 없다): 검사에서 뺀다
MAX_FILES = 50_000
MAX_TOTAL = 4 * 1024 ** 3
MAX_PATH_CHARS = 240             # 윈도우 경로 한도(260자)에서 설치 폴더 앞부분을 뺀 값
MAX_CACHE_BYTES = 16 * 1024 * 1024

_SEGMENT = re.compile(r"[A-Za-z0-9_@+\-~(),=][A-Za-z0-9_.@+\-~(),= ]*")   # ASCII 만. 점으로 시작하는 이름과 앞뒤 공백은 받지 않는다
_RUNTIME_ID = re.compile(r"[A-Za-z0-9_.+\-]{1,100}")
_WINDOWS_RESERVED = appmanifest._WINDOWS_RESERVED
_ALWAYS_SUFFIXES = (".py", ".pyw", ".pyc", ".pyz", ".zip", ".pth", "._pth", ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".cfg")
_ALWAYS_PREFIXES = ("python", "vcruntime", "msvcp", "ucrtbase")      # python312.dll, vcruntime140.dll 같은 것(.dll 일 때만)


class RuntimeManifestError(ValueError):
    """runtime 목록이 규칙에 어긋나거나 서명이 틀렸다."""


class RuntimeIntegrityError(LauncherError):
    """설치된 runtime 을 믿을 수 없다. message 는 사용자에게 보여 줄 한국어 설명이다."""


def _fold(name):
    """경로 비교용 이름. 윈도우는 대소문자를 구분하지 않아서 소문자로 맞춘다."""
    return name.lower() if os.name == "nt" else name


def check_path(path):
    """목록의 경로가 안전한지 본다: 상대 경로, `/` 로만 나눔, ASCII, `..`·드라이브·역슬래시·윈도우 예약 이름·끝의 점/공백 불가. 통과하면 그대로 돌려준다."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS:
        raise RuntimeManifestError(f"경로가 올바르지 않다: {path!r}")
    for part in path.split("/"):
        if not _SEGMENT.fullmatch(part) or part.endswith((".", " ")):
            raise RuntimeManifestError(f"경로의 이름이 올바르지 않다: {path!r}")
        if part.split(".")[0].strip().lower() in _WINDOWS_RESERVED:
            raise RuntimeManifestError(f"윈도우 예약 이름은 쓸 수 없다: {path!r}")
    return path


def validate(manifest):
    """모양과 규칙을 검사한다(서명 확인과는 별개). 통과하면 manifest 를 그대로 돌려준다."""
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT or manifest.get("product") != PRODUCT:
        raise RuntimeManifestError("지원하지 않는 runtime 목록이다")
    if not isinstance(manifest.get("runtime_id"), str) or not _RUNTIME_ID.fullmatch(manifest["runtime_id"]):
        raise RuntimeManifestError("runtime_id 가 올바르지 않다")
    files = manifest.get("files")
    if not isinstance(files, list) or not (1 <= len(files) <= MAX_FILES):
        raise RuntimeManifestError("files 는 비어 있지 않은 목록이어야 한다")
    seen, total = set(), 0
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != {"path", "size", "sha256"}:
            raise RuntimeManifestError(f"파일 항목의 모양이 올바르지 않다: {entry!r}")
        path = check_path(entry["path"])
        if type(entry["size"]) is not int or entry["size"] < 0:
            raise RuntimeManifestError(f"크기가 올바르지 않다: {path}")
        if not isinstance(entry["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
            raise RuntimeManifestError(f"sha256 이 올바르지 않다: {path}")
        key = path.lower()   # 어느 플랫폼에서 풀어도 대소문자만 다른 두 경로는 한 파일이다
        if key in seen:
            raise RuntimeManifestError(f"같은 경로가 두 번 있다(대소문자 무시): {path}")
        seen.add(key)
        total += entry["size"]
    if manifest.get("total_size") != total or total > MAX_TOTAL:
        raise RuntimeManifestError("total_size 가 파일 크기의 합과 다르거나 한도를 넘는다")
    return manifest


def _entries(source):
    """source(runtime 폴더 또는 zip 파일)의 (상대 경로, 읽는 함수) 목록. 폴더 맨 위의 표식 파일은 뺀다."""
    if os.path.isdir(source):
        for dirpath, dirnames, filenames in os.walk(source):
            dirnames.sort()
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, source).replace(os.sep, "/")
                if rel == MARKER:
                    continue
                if os.path.islink(full):
                    raise RuntimeManifestError(f"심볼릭 링크는 넣을 수 없다: {rel}")
                yield rel, full
    else:
        with zipfile.ZipFile(source) as z:
            for info in z.infolist():
                if not info.is_dir():
                    yield info.filename, (z, info)


def build(source, runtime_id):
    """source(runtime 폴더 또는 그것을 묶은 zip)의 파일로 **서명 전의** 목록(dict)을 만든다. 같은 내용이면 같은 결과다.
    exe 에 넣을 zip 을 주면 목록이 exe 안의 바이트와 정확히 맞는다(폴더를 다시 만들면 .pyc 같은 것의 해시가 달라질 수 있다)."""
    files, bad = [], []
    for rel, ref in _entries(source):
        try:
            check_path(rel)
        except RuntimeManifestError:
            bad.append(rel)
            continue
        h = hashlib.sha256()
        size = 0
        if isinstance(ref, str):
            with open(ref, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
                    size += len(chunk)
        else:
            z, info = ref
            with z.open(info) as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
                    size += len(chunk)
        files.append({"path": rel, "size": size, "sha256": h.hexdigest()})
    if bad:
        shown = ", ".join(repr(p) for p in bad[:10])
        raise RuntimeManifestError(f"규칙에 어긋나는 경로가 {len(bad)}개 있다: {shown}{' ...' if len(bad) > 10 else ''}")
    files.sort(key=lambda f: f["path"])
    manifest = {"format": FORMAT, "product": PRODUCT, "runtime_id": runtime_id, "files": files, "total_size": sum(f["size"] for f in files)}
    return validate(manifest)


def sign(manifest, secret):
    """(목록 바이트, 서명 base64 문자열)."""
    validate(manifest)
    data = appmanifest.canonical(manifest)
    return data, base64.b64encode(ed25519.sign(secret, data)).decode("ascii")


def parse_verified(data, signature_b64, public):
    """목록 바이트와 서명을 공개키로 검증한 뒤에만 파싱해서 돌려준다. 틀리면 RuntimeManifestError."""
    try:
        signature = base64.b64decode(signature_b64, validate=True)
    except (ValueError, TypeError):
        raise RuntimeManifestError("서명 형식이 올바르지 않다") from None
    if not ed25519.verify_any(public, data, signature):       # 공개키는 하나, 또는 (지금 키, 예비 키): 하나라도 맞으면 통과
        raise RuntimeManifestError("runtime 목록의 서명이 맞지 않는다 (위조되었거나 다른 키로 서명됨)")
    try:
        manifest = json.loads(data.decode("ascii"))
    except (ValueError, UnicodeDecodeError):
        raise RuntimeManifestError("runtime 목록이 JSON 이 아니다") from None
    if appmanifest.canonical(manifest) != data:
        raise RuntimeManifestError("runtime 목록이 표준 형식이 아니다")
    return validate(manifest)


def _always_hash(path):
    name = path.rsplit("/", 1)[-1].lower()
    return name.endswith(_ALWAYS_SUFFIXES) or (name.endswith(".dll") and name.startswith(_ALWAYS_PREFIXES))


def _is_link(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda p: False)(path)


def verify_tree(root, manifest, trusted=None, hash_all=False):
    """root 가 목록과 같은지 본다. (Problems, 통계)를 돌려준다: Problems 의 missing(빠짐), changed(크기나 내용이 다름), extra(낯선 파일과 링크).
    trusted: 지난번에 통과했을 때 적어 둔 {경로: [크기, 수정 시각]} (없으면 전부 해시한다). 통계: hashed(해시한 파일 수), seen(통과한 파일의 {경로: [크기, 수정 시각]})."""
    problems = appmanifest.Problems()
    wanted = {_fold(f["path"]): f for f in manifest["files"]}
    on_disk, seen, hashed = set(), {}, 0
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
        prefix = "" if rel_dir == "." else rel_dir + "/"
        for name in list(dirnames):
            if _is_link(os.path.join(dirpath, name)):   # 폴더 링크는 안을 믿을 수 없다: 낯선 것으로 세고 들어가지 않는다
                problems.extra.append(prefix + name)
                dirnames.remove(name)
        for name in filenames:
            rel = prefix + name
            full = os.path.join(dirpath, name)
            if rel == MARKER:
                continue
            key = _fold(rel)
            if _is_link(full) or key not in wanted:
                problems.extra.append(rel)
                continue
            entry = wanted[key]
            on_disk.add(key)
            st = os.stat(full)
            if st.st_size != entry["size"]:
                problems.changed.append(entry["path"])
                continue
            stamp = [st.st_size, st.st_mtime_ns]
            if hash_all or trusted is None or _always_hash(entry["path"]) or trusted.get(entry["path"]) != stamp:
                hashed += 1
                if appmanifest.sha256_file(full) != entry["sha256"]:
                    problems.changed.append(entry["path"])
                    continue
            seen[entry["path"]] = stamp
    problems.missing.extend(f["path"] for k, f in wanted.items() if k not in on_disk)
    problems.missing.sort(), problems.changed.sort(), problems.extra.sort()
    return problems, {"hashed": hashed, "seen": seen}


def _remove(path):
    try:
        os.unlink(path)
    except (IsADirectoryError, PermissionError):
        os.rmdir(path)   # 윈도우의 폴더 링크(junction)


def embedded_files():
    """런처에 내장된 (목록 경로, 서명 경로). 없으면 None. 하나만 있으면 RuntimeIntegrityError(서명 없는 목록은 믿지 않는다)."""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    manifest_path, sig_path = os.path.join(base, MANIFEST_NAME), os.path.join(base, SIG_NAME)
    has = os.path.isfile(manifest_path), os.path.isfile(sig_path)
    if not any(has):
        return None
    if not all(has):
        raise RuntimeIntegrityError("런처에 내장된 runtime 목록의 서명 파일이 없습니다. 런처가 올바르게 설치되지 않았습니다.")
    return manifest_path, sig_path


def _read_cache(path, manifest_sha256):
    try:
        if os.path.getsize(path) > MAX_CACHE_BYTES:
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    stats = data.get("stats") if isinstance(data, dict) and data.get("manifest_sha256") == manifest_sha256 else None
    return stats if isinstance(stats, dict) else None


def _write_cache(path, manifest_sha256, seen):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"manifest_sha256": manifest_sha256, "stats": seen}, f, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass   # 캐시를 못 쓰면 다음에 전부 해시할 뿐이다


def check_installed(install_dir, public_key, files=None, remove_extra=True, hash_all=False):
    """설치 폴더의 runtime 을 서명된 목록과 대조한다. 대조할 것이 없으면(목록 없음, runtime 폴더 없음) None, 통과하면 요약(dict), 아니면 RuntimeIntegrityError.

    files: (목록 경로, 서명 경로). None 이면 런처에 내장된 것. 낯선 파일은 지운다(remove_extra). 빠졌거나 바뀐 파일은 고칠 수 없다:
    runtime 을 exe 의 zip 에서 다시 풀어야 한다."""
    root = os.path.join(install_dir, "runtime")
    files = files or embedded_files()
    if files is None or not os.path.isdir(root):
        return None
    started = time.monotonic()
    try:
        with open(files[0], "rb") as f:
            data = f.read(MAX_CACHE_BYTES)
        with open(files[1], "r", encoding="ascii") as f:
            signature = f.read(1024).strip()
        manifest = parse_verified(data, signature, public_key)
    except (OSError, UnicodeDecodeError, RuntimeManifestError) as e:
        raise RuntimeIntegrityError(f"runtime 목록을 믿을 수 없습니다: {e}") from None
    digest = hashlib.sha256(data).hexdigest()
    cache_path = os.path.join(install_dir, CACHE_NAME)
    trusted = None if hash_all else _read_cache(cache_path, digest)
    problems, stats = verify_tree(root, manifest, trusted, hash_all)
    removed = []
    if problems.extra and remove_extra:
        for rel in problems.extra:
            try:
                _remove(os.path.join(root, *rel.split("/")))
                removed.append(rel)
            except OSError:
                pass
        if len(removed) < len(problems.extra):
            raise RuntimeIntegrityError(f"runtime 의 낯선 파일을 지우지 못했습니다: {sorted(set(problems.extra) - set(removed))[:5]}")
    elif problems.extra:
        raise RuntimeIntegrityError(f"runtime 에 목록에 없는 파일이 있습니다: {problems.extra[:5]}")
    if problems.missing or problems.changed:
        bad = [("빠진", problems.missing), ("바뀐", problems.changed)]
        detail = ", ".join(f"{label} 파일 {len(items)}개(예: {', '.join(items[:3])})" for label, items in bad if items)
        raise RuntimeIntegrityError(f"실행 환경(runtime)이 손상되었거나 바뀌었습니다: {detail}. 실행 환경을 다시 풀어야 합니다.")
    _write_cache(cache_path, digest, stats["seen"])
    return {"runtime_id": manifest["runtime_id"], "files": len(manifest["files"]), "hashed": stats["hashed"], "removed": removed,
            "seconds": time.monotonic() - started}
