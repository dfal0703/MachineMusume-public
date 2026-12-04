"""클라이언트 업데이트 파일 제공(서버 쪽). 소켓과 시계를 모르고, 디스크는 시작할 때 한 번만 읽는다.

릴리스를 배포할 때 서버 PC 가 프로그램 파일 목록(매니페스트)을 만들어 서명한다(launcher/make_update.py, 서명 개인키는 root 만 읽는다).
로비 서버는 그 결과(`<update_dir>/update/manifest.json`, `manifest.sig`)와 목록의 파일들을 **메모리에 올려 두고** 요청에 답하기만 한다.
**서명을 검증하거나 만들지 않는다**(공개키도 개인키도 모른다). 서명은 런처가 자기에게 내장된 공개키로 확인한다. 그래서 이 서버가 뚫려도 서명 개인키가
없으면 위조된 업데이트를 뿌릴 수 없다(런처가 거절한다). 서버가 하는 일은 시작할 때 파일이 목록의 해시와 같은지 확인하는 것(배포가 깨졌는지 보려는 것)과,
목록에 있는 이름만 내주는 것(경로 조작 방지)이다.

메모리에 올리므로 프로그램 파일의 합이 MAX_TOTAL(64MiB)을 넘으면 거절한다. 큰 것(파이썬 실행 환경)은 이 경로로 보내지 않는다.

채널마다 저장소가 하나다: 클라이언트 프로그램 파일(`update/`, product `machinemusume`)과 런처 자신의 코드(`update-code/`, product `machinemusume-code`,
launcher/SELF_UPDATE.md). 어느 쪽이든 하는 일은 같고 목록의 product 만 다르다.
"""
import hashlib
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소(릴리스) 루트: launcher 패키지를 찾는다
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import manifest as manifestmod  # noqa: E402

MAX_TOTAL = 64 * 1024 * 1024
CODE_PRODUCT = manifestmod.CODE_PRODUCT   # 런처 코드 채널 목록의 product


class UpdateError(Exception):
    """업데이트 파일 묶음이 올바르지 않다 (서버는 업데이트 제공만 끄고 계속 돈다)."""


class UpdateReadError(Exception):
    """code: no_such_file | bad_range"""

    def __init__(self, code, total=None):
        super().__init__(code)
        self.code = code
        self.total = total


class UpdateStore:
    def __init__(self, manifest_bytes, signature, files, product=manifestmod.PRODUCT):
        """manifest_bytes: 서명된 매니페스트 바이트. signature: base64 문자열. files: {경로: 바이트} (목록의 파일 전부). product: 어느 목록인가."""
        try:
            manifest = json.loads(manifest_bytes.decode("ascii"))
            manifestmod.validate(manifest, product)
        except (ValueError, UnicodeDecodeError, manifestmod.ManifestError) as e:
            raise UpdateError(f"매니페스트가 올바르지 않다: {e}") from None
        if manifestmod.canonical(manifest) != bytes(manifest_bytes):
            raise UpdateError("매니페스트가 표준 형식이 아니다 (서명한 바이트 그대로여야 한다)")
        if not isinstance(signature, str) or not signature or len(signature) > 200:
            raise UpdateError("서명이 없거나 이상하다")
        wanted = {f["path"]: f for f in manifest["files"]}
        if set(files) != set(wanted):
            raise UpdateError("파일 묶음이 목록과 다르다")
        for path, entry in wanted.items():
            data = files[path]
            if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise UpdateError(f"파일이 목록의 해시와 다르다: {path}")
        self._manifest = manifest
        self._manifest_bytes = bytes(manifest_bytes)
        self._signature = signature
        self._files = {p: bytes(d) for p, d in files.items()}
        self._info = {"available": True, "version": manifest["version"], "commit": manifest["commit"], "files": len(manifest["files"]),
                      "total_size": manifest["total_size"], "manifest_size": len(self._manifest_bytes),
                      "manifest_sha256": hashlib.sha256(self._manifest_bytes).hexdigest(), "signature": signature}

    @classmethod
    def load(cls, update_dir, files_root, product=manifestmod.PRODUCT):
        """update_dir 의 manifest.json 과 manifest.sig, files_root 아래의 파일들로 만든다. 업데이트 묶음이 없으면 None. 깨졌으면 UpdateError."""
        mpath, spath = os.path.join(update_dir, "manifest.json"), os.path.join(update_dir, "manifest.sig")
        if not os.path.isfile(mpath):
            return None
        if not os.path.isfile(spath):
            raise UpdateError("manifest.sig 가 없다")
        with open(mpath, "rb") as f:
            data = f.read(1 << 22)
        with open(spath, "r", encoding="ascii") as f:
            signature = f.read(1024).strip()
        try:
            manifest = json.loads(data.decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            raise UpdateError("manifest.json 이 JSON 이 아니다") from None
        total = manifest.get("total_size") if isinstance(manifest, dict) else None
        if type(total) is not int or total > MAX_TOTAL:
            raise UpdateError(f"프로그램 파일의 합이 한도({MAX_TOTAL:,}바이트)를 넘거나 알 수 없다: {total!r}")
        files = {}
        for entry in manifest.get("files") or []:
            try:
                path = manifestmod.check_path(entry["path"], manifestmod.PRODUCT_DIRS.get(product, manifestmod.MANAGED_DIRS))
            except (KeyError, TypeError, manifestmod.ManifestError) as e:
                raise UpdateError(f"목록의 경로가 올바르지 않다: {e}") from None
            full = os.path.join(files_root, *path.split("/"))
            try:
                with open(full, "rb") as f:
                    files[path] = f.read(MAX_TOTAL + 1)
            except OSError as e:
                raise UpdateError(f"파일을 읽지 못했다: {path} ({e.__class__.__name__})") from None
        return cls(data, signature, files, product)

    @property
    def version(self):
        return self._manifest["version"]

    def info(self):
        """update_info 응답의 본문(복사본)."""
        return dict(self._info)

    def read(self, name, offset, length):
        """(바이트 조각, 전체 길이). name 은 "manifest" 이거나 매니페스트의 경로. 없는 이름이면 UpdateReadError('no_such_file'),
        offset 이 범위 밖이면 'bad_range'. (빈 파일은 offset 0, length 요청에 빈 바이트를 돌려준다)"""
        if name == "manifest":
            data = self._manifest_bytes
        elif isinstance(name, str) and name in self._files:
            data = self._files[name]
        else:
            raise UpdateReadError("no_such_file")
        total = len(data)
        if not (0 <= offset <= total) or (offset == total and total > 0) or length < 1:
            raise UpdateReadError("bad_range", total)
        return data[offset:offset + length], total
