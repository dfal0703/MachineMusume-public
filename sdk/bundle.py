"""모델 번들을 만들고 안전하게 읽는다. 형식은 docs/MODEL_INTERFACE.md 와 sdk/README.md.

번들은 zip 파일 하나이고 안에는 이름이 정해진 항목만 있다.
    manifest.json   모델 설명 (kind, abi, interface, name, obs_dim, act_dim)
    policy.wasm     모델 본체 (WASM)
    data.bin        (선택) 가중치 등 데이터

번들은 **남이 올린 파일**이다. 읽을 때는 압축을 풀어 디스크에 쓰지 않고, 항목을 이름으로만 찾고, 크기 한도를 먼저 확인한다.
"""
import hashlib
import io
import json
import os
import struct
import zipfile
from dataclasses import dataclass

import numpy as np

MANIFEST_NAME = "manifest.json"
WASM_NAME = "policy.wasm"
DATA_NAME = "data.bin"

KIND = "wasm"
ABI_VERSION = 1
INTERFACE_VERSION = 1

# 한도 (docs/MODEL_INTERFACE.md 의 제안값)
MAX_MANIFEST_BYTES = 16 * 1024
MAX_WASM_BYTES = 8 * 1024 * 1024
MAX_DATA_BYTES = 8 * 1024 * 1024
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
MAX_VECTOR_DIM = 4096          # manifest 가 말할 수 있는 obs_dim / act_dim 의 상한
MAX_NAME_CHARS = 64
MAX_GENERATION = 1_000_000_000   # 세대 표시의 상한 (훈련장에서 한 판을 거칠 때마다 1씩 오른다)

# 신경망 코어(nn_core)의 한계. nn_core/src/lib.rs 의 상수와 같아야 한다.
NN_MAX_DIM = 1024
NN_MAX_LAYERS = 16
NN_MAX_DATA = 8 * 1024 * 1024
ACTIVATIONS = {"identity": 0, "tanh": 1, "relu": 2, "sigmoid": 3}

_SDK_DIR = os.path.dirname(os.path.abspath(__file__))
_FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)  # 같은 입력이면 같은 번들이 나오도록 시각을 고정한다


class BundleError(ValueError):
    """번들이 규칙에 맞지 않는다. code 는 짧은 영문 식별자, 메시지는 사람이 읽는 설명이다."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Bundle:
    manifest: dict
    wasm: bytes
    data: bytes  # data.bin 이 없으면 b""


# ---------- 읽기 ----------

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_manifest(m):
    """manifest 를 검사한다. 통과하면 그대로 돌려주고, 아니면 BundleError."""
    if not isinstance(m, dict):
        raise BundleError("bad_manifest", "manifest.json 의 최상위는 JSON 객체여야 한다")
    if m.get("kind") != KIND:
        raise BundleError("unsupported_kind", f"kind 는 {KIND!r} 이어야 한다 (받은 값: {m.get('kind')!r})")
    if m.get("abi") != ABI_VERSION or not _is_int(m.get("abi")):
        raise BundleError("unsupported_abi", f"abi 는 {ABI_VERSION} 이어야 한다 (받은 값: {m.get('abi')!r})")
    if m.get("interface") != INTERFACE_VERSION or not _is_int(m.get("interface")):
        raise BundleError("unsupported_interface", f"interface 는 {INTERFACE_VERSION} 이어야 한다 (받은 값: {m.get('interface')!r})")
    name = m.get("name")
    if not isinstance(name, str) or not (1 <= len(name) <= MAX_NAME_CHARS) or not name.isprintable():
        raise BundleError("bad_manifest", f"name 은 1~{MAX_NAME_CHARS}자의 출력 가능한 문자열이어야 한다")
    for key in ("obs_dim", "act_dim"):
        v = m.get(key)
        if not _is_int(v) or not (1 <= v <= MAX_VECTOR_DIM):
            raise BundleError("bad_manifest", f"{key} 는 1~{MAX_VECTOR_DIM} 의 정수여야 한다 (받은 값: {v!r})")
    if "generation" in m:       # 선택: 모델의 세대 표시. 훈련장에서 한 판을 거칠 때마다 1씩 오른다. 경기 결과에는 영향이 없다.
        g = m["generation"]
        if not _is_int(g) or not (0 <= g <= MAX_GENERATION):
            raise BundleError("bad_manifest", f"generation 은 0~{MAX_GENERATION} 의 정수여야 한다 (받은 값: {g!r})")
    return m


def _reject_constant(name):
    raise ValueError(f"허용되지 않는 값: {name}")


def read_bundle(blob):
    """zip 바이트에서 Bundle 을 읽는다. 규칙에 어긋나면 BundleError."""
    if not isinstance(blob, (bytes, bytearray)):
        raise BundleError("bad_bundle", "번들은 바이트여야 한다")
    if len(blob) > MAX_BUNDLE_BYTES:
        raise BundleError("bundle_too_large", f"번들이 {MAX_BUNDLE_BYTES:,}바이트를 넘는다")
    try:
        z = zipfile.ZipFile(io.BytesIO(bytes(blob)))
    except zipfile.BadZipFile:
        raise BundleError("bad_bundle", "zip 파일이 아니다") from None
    infos = z.infolist()
    names = [i.filename for i in infos]
    if len(set(names)) != len(names):
        raise BundleError("bad_bundle", "같은 이름의 항목이 둘 이상 있다")
    allowed = {MANIFEST_NAME, WASM_NAME, DATA_NAME}
    extra = [n for n in names if n not in allowed]
    if extra:
        raise BundleError("bad_bundle", f"허용되지 않는 항목이 있다: {extra[:3]!r}")
    for required in (MANIFEST_NAME, WASM_NAME):
        if required not in names:
            raise BundleError("bad_bundle", f"{required} 가 없다")
    limits = {MANIFEST_NAME: MAX_MANIFEST_BYTES, WASM_NAME: MAX_WASM_BYTES, DATA_NAME: MAX_DATA_BYTES}
    out = {}
    for info in infos:
        if info.flag_bits & 0x1:
            raise BundleError("bad_bundle", f"{info.filename} 가 암호화돼 있다")
        limit = limits[info.filename]
        if info.file_size > limit:  # 압축을 풀기 전에 선언된 크기로 먼저 거른다
            raise BundleError("entry_too_large", f"{info.filename} 가 {limit:,}바이트를 넘는다")
        try:
            with z.open(info) as f:
                content = f.read(limit + 1)
        except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError) as e:
            raise BundleError("bad_bundle", f"{info.filename} 를 읽을 수 없다 ({type(e).__name__})") from None
        if len(content) > limit:
            raise BundleError("entry_too_large", f"{info.filename} 가 {limit:,}바이트를 넘는다")
        out[info.filename] = content
    try:
        manifest = json.loads(out[MANIFEST_NAME].decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise BundleError("bad_manifest", "manifest.json 이 UTF-8 JSON 이 아니다") from None
    validate_manifest(manifest)
    return Bundle(manifest=manifest, wasm=out[WASM_NAME], data=out.get(DATA_NAME, b""))


# ---------- 쓰기 ----------

def write_bundle(manifest, wasm, data=b""):
    """Bundle 을 zip 바이트로 만든다. 같은 입력이면 같은 바이트가 나온다."""
    validate_manifest(manifest)
    parts = [(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")),
             (WASM_NAME, bytes(wasm))]
    if data:
        parts.append((DATA_NAME, bytes(data)))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in parts:
            info = zipfile.ZipInfo(name, date_time=_FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            z.writestr(info, content)
    blob = buf.getvalue()
    # 우리가 만든 것도 같은 규칙으로 다시 읽어 본다 (한도를 넘는 번들을 만들지 않도록)
    read_bundle(blob)
    return blob


# ---------- 신경망 코어(nn_core)용 데이터 ----------

def core_wasm(path=None):
    """미리 빌드된 신경망 코어(sdk/core.wasm)를 읽는다. 기록된 sha256 과 다르면 BundleError.

    path: 다른 위치의 코어를 읽게 한다 (시험용. 같은 폴더의 `<path>.sha256` 과 대조한다).
    저장소 파일을 시험하려고 고치지 않도록 하려는 것이다. 배포본은 읽기 전용일 수 있다.
    """
    path = path or os.path.join(_SDK_DIR, "core.wasm")
    with open(path, "rb") as f:
        wasm = f.read()
    with open(path + ".sha256", "r", encoding="ascii") as f:
        expected = f.read().strip()
    actual = hashlib.sha256(wasm).hexdigest()
    if actual != expected:
        raise BundleError("core_mismatch", f"sdk/core.wasm 이 기록된 sha256 과 다르다 ({actual[:12]} != {expected[:12]}). python sdk/nn_core/build.py 로 다시 만든다")
    return wasm


def _f32_bytes(a):
    return np.ascontiguousarray(a, dtype="<f4").tobytes()


def mlp_data(layers, obs_mean=None, obs_std=None):
    """MLP 를 nn_core 의 data.bin 형식으로 만든다.

    layers: [(W, b, activation), ...]  W 는 (출력, 입력) 모양, b 는 (출력,), activation 은 identity|tanh|relu|sigmoid
    obs_mean, obs_std: (선택) 관측 정규화. 코어가 (obs - mean) / std 를 먼저 계산한다.
    """
    if not layers:
        raise BundleError("bad_model", "레이어가 하나도 없다")
    if len(layers) > NN_MAX_LAYERS:
        raise BundleError("bad_model", f"레이어는 {NN_MAX_LAYERS}개까지다 (받은 개수: {len(layers)})")
    norm = (obs_mean is None) != (obs_std is None)
    if norm:
        raise BundleError("bad_model", "obs_mean 과 obs_std 는 함께 주거나 둘 다 생략한다")
    prepared = []
    for k, (w, b, act) in enumerate(layers):
        w = np.asarray(w, dtype=np.float64)
        b = np.asarray(b, dtype=np.float64)
        if w.ndim != 2 or b.ndim != 1 or b.shape[0] != w.shape[0]:
            raise BundleError("bad_model", f"레이어 {k}: W 는 (출력, 입력), b 는 (출력,) 모양이어야 한다 (받은 모양: {w.shape}, {b.shape})")
        if act not in ACTIVATIONS:
            raise BundleError("bad_model", f"레이어 {k}: 알 수 없는 활성화 {act!r} (가능: {sorted(ACTIVATIONS)})")
        out_dim, in_dim = w.shape
        if not (1 <= in_dim <= NN_MAX_DIM and 1 <= out_dim <= NN_MAX_DIM):
            raise BundleError("bad_model", f"레이어 {k}: 차원은 1~{NN_MAX_DIM} 이어야 한다 (받은 값: {in_dim} -> {out_dim})")
        if not (np.isfinite(w).all() and np.isfinite(b).all()):
            raise BundleError("bad_model", f"레이어 {k}: 가중치에 NaN 이나 무한대가 있다")
        if k > 0 and in_dim != prepared[-1][0].shape[0]:
            raise BundleError("bad_model", f"레이어 {k}: 입력 {in_dim} 이 앞 레이어의 출력 {prepared[-1][0].shape[0]} 과 다르다")
        prepared.append((w, b, act))
    obs_dim = prepared[0][0].shape[1]
    act_dim = prepared[-1][0].shape[0]

    body = bytearray()
    flags = 0
    if obs_mean is not None:
        mean = np.asarray(obs_mean, dtype=np.float64)
        std = np.asarray(obs_std, dtype=np.float64)
        if mean.shape != (obs_dim,) or std.shape != (obs_dim,):
            raise BundleError("bad_model", f"obs_mean/obs_std 는 ({obs_dim},) 모양이어야 한다")
        if not (np.isfinite(mean).all() and np.isfinite(std).all() and (std > 0).all()):
            raise BundleError("bad_model", "obs_std 는 모두 0 보다 큰 유한한 값이어야 하고, obs_mean 도 유한해야 한다")
        flags |= 1
        body += _f32_bytes(mean) + _f32_bytes(1.0 / std)
    for w, b, act in prepared:
        out_dim, in_dim = w.shape
        body += struct.pack("<4I", 0, in_dim, out_dim, ACTIVATIONS[act]) + _f32_bytes(w) + _f32_bytes(b)
    total = 32 + len(body)
    if total > NN_MAX_DATA:
        raise BundleError("bad_model", f"data.bin 이 {NN_MAX_DATA:,}바이트를 넘는다 ({total:,})")
    header = struct.pack("<8I", 0x314E4D4D, 1, total, obs_dim, act_dim, len(prepared), flags, 0)
    return bytes(header) + bytes(body), obs_dim, act_dim


def read_mlp(blob):
    """`pack_mlp` 의 반대: 번들에서 MLP 를 읽어 (layers, obs_mean, obs_std) 로 돌려준다. 이어서 학습하려고 가중치를 꺼낼 때 쓴다.

    layers: [(W, b, 활성화 이름), ...] (W 는 (출력, 입력), 모두 float64). 관측 정규화가 없으면 obs_mean, obs_std 는 None.
    신경망 코어(sdk/core.wasm)로 만든 번들만 읽는다. 직접 컴파일한 모델이거나 data.bin 이 이상하면 BundleError("not_mlp")."""
    b = read_bundle(blob)
    if b.wasm != core_wasm():
        raise BundleError("not_mlp", "신경망 코어로 만든 모델이 아니라서 가중치를 꺼낼 수 없다 (직접 컴파일한 모델)")
    data = b.data
    try:
        magic, version, total, obs_dim, act_dim, n_layers, flags, _ = struct.unpack_from("<8I", data, 0)
        if magic != 0x314E4D4D or version != 1 or total != len(data) or not 1 <= n_layers <= NN_MAX_LAYERS:
            raise ValueError("머리가 맞지 않는다")
        pos = 32
        mean = std = None
        if flags & 1:
            mean = np.frombuffer(data, dtype="<f4", count=obs_dim, offset=pos).astype(np.float64)
            inv_std = np.frombuffer(data, dtype="<f4", count=obs_dim, offset=pos + 4 * obs_dim).astype(np.float64)
            std = 1.0 / inv_std
            pos += 8 * obs_dim
        names = {v: k for k, v in ACTIVATIONS.items()}
        layers = []
        for _ in range(n_layers):
            kind, n_in, n_out, act = struct.unpack_from("<4I", data, pos)
            if kind != 0 or act not in names:
                raise ValueError("지원하지 않는 층이다")
            pos += 16
            w = np.frombuffer(data, dtype="<f4", count=n_out * n_in, offset=pos).astype(np.float64).reshape(n_out, n_in)
            pos += 4 * n_out * n_in
            bias = np.frombuffer(data, dtype="<f4", count=n_out, offset=pos).astype(np.float64)
            pos += 4 * n_out
            layers.append((w, bias, names[act]))
        if pos != len(data):
            raise ValueError("끝에 남는 바이트가 있다")
    except (struct.error, ValueError) as e:
        raise BundleError("not_mlp", f"data.bin 을 MLP 로 읽을 수 없다: {e}") from None
    return layers, mean, std


def pack_mlp(layers, obs_mean=None, obs_std=None, name="mlp", generation=None):
    """MLP 가중치를 모델 번들(zip 바이트)로 만든다. 코어는 sdk/core.wasm 을 쓴다.

    generation: (선택) 모델의 세대 표시. 주면 manifest 에 들어가고, 생략하면 manifest 에 이 항목이 없다.
    """
    data, obs_dim, act_dim = mlp_data(layers, obs_mean, obs_std)
    manifest = {"kind": KIND, "abi": ABI_VERSION, "interface": INTERFACE_VERSION,
                "name": name, "obs_dim": obs_dim, "act_dim": act_dim}
    if generation is not None:
        manifest["generation"] = generation
    return write_bundle(manifest, core_wasm(), data)


# ---------- 세대 표시 ----------

def generation_of(manifest):
    """manifest 의 세대 표시. 항목이 없으면 0."""
    return manifest.get("generation", 0)


def bump_generation(blob, by=1):
    """번들의 세대 표시를 by 만큼 올린 **새 번들**을 돌려준다. 모델 본체와 데이터는 한 바이트도 바뀌지 않는다.

    훈련장에서 한 판을 거칠 때마다 부른다. by 는 0 이상의 정수이고, 결과가 MAX_GENERATION 을 넘으면 BundleError 다.
    같은 입력이면 같은 바이트가 나온다.
    """
    if not _is_int(by) or by < 0:
        raise BundleError("bad_generation", f"올리는 세대는 0 이상의 정수여야 한다 (받은 값: {by!r})")
    b = read_bundle(blob)
    manifest = dict(b.manifest)
    new = generation_of(manifest) + by
    if new > MAX_GENERATION:
        raise BundleError("bad_generation", f"세대가 상한({MAX_GENERATION})을 넘는다")
    manifest["generation"] = new
    return write_bundle(manifest, b.wasm, b.data)
