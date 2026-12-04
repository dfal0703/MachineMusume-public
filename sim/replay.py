"""리플레이: 경기를 끝까지 계산한 서버가 보내고, 클라이언트가 받아서 그리기만 하는 몸체 자세의 기록.

형식 (little-endian):
    헤더 16바이트: magic "MMRP", version(u16 = 1), n_units(u16), n_bodies(u16), hz(u16), n_frames(u32)
    본문: zlib 으로 압축한 [위치 int16 x (n_frames, n_units, n_bodies, 3)] + [쿼터니언 int16 x (..., 4)]
위치는 1cm 단위의 정수(범위 +-327m), 쿼터니언은 성분 x 32767 이다. 몸체 순서는 sim.unit.BODY_NAMES.
읽는 쪽은 압축 폭탄과 이상한 헤더를 막는다 (서버가 보낸 것이라도 크기를 먼저 검증하고, 풀 때 상한을 둔다).
"""
import struct
import zlib
from dataclasses import dataclass

import numpy as np

MAGIC = b"MMRP"
VERSION = 1
_HEADER = struct.Struct("<4sHHHHI")
MAX_UNITS = 64
MAX_BODIES = 64
MAX_FRAMES = 200_000
MAX_RAW_BYTES = 64 * 1024 * 1024        # 풀었을 때의 상한
POS_SCALE = 100.0                        # 1cm
QUAT_SCALE = 32767.0


class ReplayError(ValueError):
    pass


@dataclass(frozen=True)
class Replay:
    hz: int
    pos_cm: np.ndarray    # (frames, units, bodies, 3) int16
    quat: np.ndarray      # (frames, units, bodies, 4) int16

    @property
    def n_frames(self):
        return self.pos_cm.shape[0]

    @property
    def positions(self):
        """위치(m), float32."""
        return self.pos_cm.astype(np.float32) / POS_SCALE

    @property
    def quaternions(self):
        """쿼터니언(w, x, y, z), float32."""
        return self.quat.astype(np.float32) / QUAT_SCALE

    @staticmethod
    def from_poses(frames, hz):
        """frames: (n_frames, n_units, n_bodies, 7) 또는 그 배열의 리스트(위치 3 + 쿼터니언 4)."""
        a = np.asarray(frames, dtype=np.float32)
        if a.ndim != 4 or a.shape[3] != 7 or a.shape[0] == 0:
            raise ReplayError(f"자세 배열의 모양이 맞지 않는다: {a.shape}")
        pos = np.clip(np.rint(a[..., :3] * POS_SCALE), -32767, 32767).astype("<i2")
        quat = np.clip(np.rint(a[..., 3:] * QUAT_SCALE), -32767, 32767).astype("<i2")
        return Replay(hz=int(hz), pos_cm=pos, quat=quat)

    def to_bytes(self, level=6):
        f, n, b, _ = self.pos_cm.shape
        raw = np.ascontiguousarray(self.pos_cm, dtype="<i2").tobytes() + np.ascontiguousarray(self.quat, dtype="<i2").tobytes()
        return _HEADER.pack(MAGIC, VERSION, n, b, self.hz, f) + zlib.compress(raw, level)

    @staticmethod
    def from_bytes(data):
        if len(data) < _HEADER.size:
            raise ReplayError("헤더보다 짧다")
        magic, version, n, b, hz, f = _HEADER.unpack_from(data)
        if magic != MAGIC:
            raise ReplayError("리플레이가 아니다 (magic 불일치)")
        if version != VERSION:
            raise ReplayError(f"지원하지 않는 버전 {version}")
        if not (1 <= n <= MAX_UNITS and 1 <= b <= MAX_BODIES and 1 <= f <= MAX_FRAMES and hz >= 1):
            raise ReplayError(f"헤더 값이 범위를 벗어났다 (유닛 {n}, 몸체 {b}, 프레임 {f}, hz {hz})")
        expected = f * n * b * 7 * 2
        if expected > MAX_RAW_BYTES:
            raise ReplayError("풀었을 때의 크기가 상한을 넘는다")
        d = zlib.decompressobj()
        try:
            raw = d.decompress(data[_HEADER.size:], expected + 1)   # 한 바이트라도 더 나오면 거부하려고 +1
        except zlib.error:
            raise ReplayError("압축이 깨져 있다") from None
        if len(raw) != expected or d.unconsumed_tail or d.unused_data or not d.eof:
            raise ReplayError(f"풀린 크기가 헤더와 다르거나 압축 뒤에 남는 데이터가 있다 ({len(raw)} != {expected})")
        pos_bytes = f * n * b * 3 * 2          # 위치는 3성분, 쿼터니언은 4성분이라 둘은 같은 길이가 아니다
        pos = np.frombuffer(raw[:pos_bytes], dtype="<i2").reshape(f, n, b, 3)
        quat = np.frombuffer(raw[pos_bytes:], dtype="<i2").reshape(f, n, b, 4)
        return Replay(hz=hz, pos_cm=pos, quat=quat)
