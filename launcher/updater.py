"""업데이트 본체: 서명을 확인하고, 설치된 폴더를 목록과 대조하고, 어긋난 파일만 받아서 바꾼다. 표준 라이브러리만 쓴다.

    result = sync(connection, install_dir, public_key)       # 서버에서 최신 목록을 받아 맞춘다 (UpToDate / Updated)
    manifest = verify_installed(install_dir, public_key)     # 서버 없이: 저장해 둔 서명된 목록으로 설치된 폴더를 검사한다 (오프라인 실행 전)

순서가 안전의 전부다:
1. **서명이 맞는 목록만 믿는다.** 받은 바이트 그대로 공개키로 검증한 뒤에 파싱한다 (manifest.parse_verified).
2. 목록과 어긋난 파일(빠짐, 다름)만 받는다. 받은 파일은 크기와 SHA-256 이 목록과 같아야 하고, 먼저 **스테이징 폴더**에 모두 받는다.
3. 다 받아서 검증한 뒤에야 설치 폴더의 파일을 바꾼다(파일마다 os.replace). 받다가 실패하면 설치 폴더는 그대로다.
4. 목록에 없는 낯선 파일(`__pycache__` 포함)을 지운다. 파이썬이 그것을 실행할 수 있기 때문이다.
5. 끝나면 설치 폴더 전체를 한 번 더 검사하고, 그래도 어긋나면 실패로 본다. 그 뒤에야 새 목록을 저장한다.

설치 폴더 구조: `client/ sim/ sdk/ common/`(관리하는 폴더), `manifest.json`, `manifest.sig`(마지막으로 성공한 목록), `.u/`(스테이징, 끝나면 지운다).
사용자의 모델과 설정은 관리하는 폴더 밖(사용자 데이터 폴더)에 둔다. 관리하는 폴더 안은 사용자가 고칠 수 없다(고치면 되돌린다).
"""
import json
import os
import re
import shutil

from . import manifest as manifestmod
from .connection import ChannelUnsupported, IntegrityError, LauncherError

MANIFEST_NAME, SIGNATURE_NAME, STAGING = "manifest.json", "manifest.sig", ".u"
MAX_MANIFEST_BYTES = 8 * 1024 * 1024


class UpToDate:
    def __init__(self, manifest):
        self.manifest = manifest
        self.version = manifest["version"]


class Updated(UpToDate):
    def __init__(self, manifest, downloaded, removed, previous):
        super().__init__(manifest)
        self.downloaded = downloaded   # 받은 파일 경로들
        self.removed = removed         # 지운 낯선 파일 경로들
        self.previous = previous       # 이전에 설치돼 있던 버전(없으면 None)


def _full(root, rel):
    return os.path.join(root, *rel.split("/"))


def _write_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _remove(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def _remove_strangers(root, problems, dirs=manifestmod.MANAGED_DIRS):
    """목록에 없는 낯선 파일과 링크를 지운다. 지운 경로들을 돌려준다. 비게 된 __pycache__ 같은 폴더도 정리한다."""
    removed = []
    for rel in problems.extra:
        full = _full(root, rel)
        if os.path.lexists(full):
            _remove(full)
            removed.append(rel)
    for top in dirs:  # 비어 있는 폴더(__pycache__ 의 잔해)는 남겨 두어도 해롭지 않지만 깔끔하게 지운다
        base = os.path.join(root, top)
        for dirpath, dirnames, filenames in os.walk(base, topdown=False):
            if dirpath != base and not os.listdir(dirpath) and os.path.basename(dirpath) == "__pycache__":
                os.rmdir(dirpath)
    return removed


def installed_version(install_dir, public_key, product=manifestmod.PRODUCT):
    """마지막으로 성공한 매니페스트의 버전. **서명이 맞는 저장된 목록에서만** 읽는다(없거나 서명이 틀리면 None).
    사용자가 저장된 목록의 버전을 높여 써서 업데이트를 막는 일을 피하려는 것이다."""
    try:
        with open(os.path.join(install_dir, MANIFEST_NAME), "rb") as f:
            data = f.read(MAX_MANIFEST_BYTES)
        with open(os.path.join(install_dir, SIGNATURE_NAME), "r", encoding="ascii") as f:
            signature = f.read(1024).strip()
        return manifestmod.parse_verified(data, signature, public_key, product)["version"]
    except (OSError, UnicodeDecodeError, manifestmod.ManifestError):
        return None


def version_key(version):
    """'v0.3.0' -> (0, 3, 0). 숫자가 없으면 None(비교하지 않는다)."""
    numbers = re.findall(r"\d+", version or "")
    return tuple(int(n) for n in numbers) if numbers else None


def _inside(root, path):
    root, path = os.path.realpath(root), os.path.realpath(path)
    return os.path.commonpath([root, path]) == root


def verify_installed(install_dir, public_key, product=manifestmod.PRODUCT):
    """서버 없이, 저장해 둔 서명된 목록으로 설치된 폴더를 검사한다. 맞으면 매니페스트를, 아니면 LauncherError 를 올린다
    (목록이 없거나 서명이 틀리거나 파일이 어긋남). 실행하기 전에 항상 부른다."""
    try:
        with open(os.path.join(install_dir, MANIFEST_NAME), "rb") as f:
            data = f.read(MAX_MANIFEST_BYTES)
        with open(os.path.join(install_dir, SIGNATURE_NAME), "r", encoding="ascii") as f:
            signature = f.read(1024).strip()
    except (OSError, UnicodeDecodeError):
        raise LauncherError("설치된 프로그램의 목록이 없습니다. 업데이트가 필요합니다.") from None
    try:
        manifest = manifestmod.parse_verified(data, signature, public_key, product)
    except manifestmod.ManifestError as e:
        raise LauncherError(f"저장된 목록을 믿을 수 없습니다: {e}") from None
    problems = manifestmod.verify_tree(install_dir, manifest)
    if problems:
        raise LauncherError(f"설치된 파일이 목록과 다릅니다 (빠짐 {len(problems.missing)}, 다름 {len(problems.changed)}, 낯선 파일 {len(problems.extra)}). 업데이트(복구)가 필요합니다.")
    return manifest


def sync(connection, install_dir, public_key, progress=None, product=manifestmod.PRODUCT, accept=None):
    """서버의 최신 목록으로 install_dir 을 맞춘다. UpToDate 또는 Updated 를 돌려주고, 실패하면 LauncherError(IntegrityError 포함).
    progress(단계, 받은 바이트, 전체 바이트): 단계는 "파일". 파일을 쓰다가 운영체제가 거절하면(백신이 잡고 있음 등) LauncherError 로 알린다.
    product: 어느 목록인가(기본 클라이언트 프로그램 파일, 런처 코드는 manifest.CODE_PRODUCT 와 `channel="code"` 연결).
    accept(manifest): 서명이 확인된 새 목록을 받아 **파일을 받기 전에** 부른다. LauncherError 를 올리면 아무것도 설치하지 않고 그대로 올라간다."""
    try:
        return _sync(connection, install_dir, public_key, progress, product, accept)
    except OSError as e:
        raise LauncherError(f"설치 폴더에 파일을 쓰지 못했습니다: {e}") from None


def _sync(connection, install_dir, public_key, progress, product=manifestmod.PRODUCT, accept=None):
    dirs = manifestmod.dirs_of(product)
    info = connection.info()
    if not info.get("available"):
        if product != manifestmod.PRODUCT:
            raise ChannelUnsupported("서버가 이 업데이트 채널의 파일을 제공하지 않습니다.")
        raise LauncherError("서버가 업데이트를 제공하지 않습니다.")
    size = info.get("manifest_size")
    if type(size) is not int or not (1 <= size <= MAX_MANIFEST_BYTES):
        raise IntegrityError("서버가 알려 준 목록의 크기가 올바르지 않습니다")
    data = connection.fetch("manifest", size, info.get("manifest_sha256"))
    try:
        manifest = manifestmod.parse_verified(data, info.get("signature"), public_key, product)
    except manifestmod.ManifestError as e:
        raise IntegrityError(f"서버가 준 목록을 믿을 수 없습니다: {e}") from None
    previous = installed_version(install_dir, public_key, product)
    have, offered = version_key(previous), version_key(manifest["version"])
    if have is not None and offered is not None and offered < have:  # 롤백 공격(서명은 맞지만 옛 버전)이거나 서버를 되돌린 것: 낮은 버전으로 바꾸지 않는다
        raise IntegrityError(f"서버가 설치된 버전({previous})보다 낮은 버전({manifest['version']})을 제공합니다. 되돌림일 수 있어 받지 않습니다.")
    if accept is not None:
        accept(manifest)
    problems = manifestmod.verify_tree(install_dir, manifest)
    if not problems:
        _save_manifest(install_dir, data, info["signature"])  # 설치된 것이 맞으니 이 목록을 기준으로 삼는다
        return UpToDate(manifest)

    # 구조 자체가 위험한 것(링크, 관리하는 폴더 자리의 낯선 것)만 먼저 치운다. 링크는 어느 버전에도 정당하지 않고, 파일을 설치 폴더 밖에 쓰게 만들 수 있다.
    # 새 버전에서 사라지는 옛 파일 같은 낯선 파일은 **다 받아서 바꾼 뒤에** 지운다: 받다가 실패했을 때 옛 버전이 그대로 돌아가야 하기 때문이다.
    removed = []
    for rel in [e for e in problems.extra if "/" not in e or os.path.islink(_full(install_dir, e))]:
        _remove(_full(install_dir, rel))
        removed.append(rel)
    problems = manifestmod.verify_tree(install_dir, manifest)
    wanted = {f["path"]: f for f in manifest["files"]}
    todo = problems.need_download
    total = sum(wanted[p]["size"] for p in todo)
    done = 0
    staging = os.path.join(install_dir, STAGING)
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    try:
        def count(n):
            nonlocal done
            done += n
            if progress:
                progress("파일", done, total)

        for path in todo:
            entry = wanted[path]
            blob = connection.fetch(path, entry["size"], entry["sha256"], progress=count)
            _write_atomic(_full(staging, path), blob)
        # 다 받아서 검증했다. 이제 설치 폴더를 바꾼다.
        for path in todo:
            target = _full(install_dir, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if not _inside(install_dir, os.path.dirname(target)):  # 중간 폴더가 링크라서 설치 폴더 밖으로 나가는 경우
                raise IntegrityError(f"{path}: 설치 폴더 밖에 쓰게 됩니다")
            if os.path.lexists(target) and (os.path.islink(target) or os.path.isdir(target)):
                _remove(target)
            os.replace(_full(staging, path), target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    removed += _remove_strangers(install_dir, manifestmod.verify_tree(install_dir, manifest), dirs)
    after = manifestmod.verify_tree(install_dir, manifest)
    if after:
        raise IntegrityError(f"업데이트 뒤에도 설치된 파일이 목록과 다릅니다: {after}")
    _save_manifest(install_dir, data, info["signature"])
    return Updated(manifest, todo, removed, previous)


def _save_manifest(install_dir, data, signature):
    _write_atomic(os.path.join(install_dir, MANIFEST_NAME), data)
    _write_atomic(os.path.join(install_dir, SIGNATURE_NAME), signature.encode("ascii"))
