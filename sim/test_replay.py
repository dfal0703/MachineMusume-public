"""sim/replay.py 단위 테스트. 실행: python3 -m unittest discover -s sim"""
import os
import struct
import sys
import unittest
import zlib

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sim import replay  # noqa: E402

HEADER = replay._HEADER


def random_frames(f=10, n=3, b=9, seed=0):
    rng = np.random.default_rng(seed)
    pos = rng.uniform(-50, 120, (f, n, b, 3)).astype(np.float32)
    q = rng.standard_normal((f, n, b, 4)).astype(np.float32)
    q /= np.linalg.norm(q, axis=-1, keepdims=True)
    return np.concatenate([pos, q], axis=-1)


def pack(f, n, b, hz, payload):
    return HEADER.pack(replay.MAGIC, replay.VERSION, n, b, hz, f) + payload


class RoundTripTests(unittest.TestCase):
    def test_왕복하면_양자화_오차_안에서_같다(self):
        frames = random_frames()
        r = replay.Replay.from_bytes(replay.Replay.from_poses(frames, 25).to_bytes())
        self.assertEqual((r.hz, r.n_frames), (25, 10))
        self.assertEqual(r.positions.shape, (10, 3, 9, 3))
        self.assertLessEqual(float(np.max(np.abs(r.positions - frames[..., :3]))), 0.005 + 1e-6)     # 0.5cm
        self.assertLessEqual(float(np.max(np.abs(r.quaternions - frames[..., 3:]))), 1 / 32767 + 1e-6)

    def test_같은_입력은_같은_바이트(self):
        frames = random_frames()
        self.assertEqual(replay.Replay.from_poses(frames, 25).to_bytes(), replay.Replay.from_poses(frames, 25).to_bytes())

    def test_리스트도_받는다(self):
        frames = random_frames(f=4)
        a = replay.Replay.from_poses(list(frames), 10)
        self.assertEqual(a.n_frames, 4)

    def test_범위를_넘는_위치는_자른다(self):
        frames = random_frames(f=1, n=1, b=1)
        frames[..., 0] = 1000.0
        r = replay.Replay.from_poses(frames, 25)
        self.assertEqual(int(r.pos_cm[0, 0, 0, 0]), 32767)

    def test_모양이_틀리면_거부(self):
        for bad in (np.zeros((3, 9, 7)), np.zeros((2, 3, 9, 6)), np.zeros((0, 3, 9, 7))):
            with self.subTest(shape=bad.shape), self.assertRaises(replay.ReplayError):
                replay.Replay.from_poses(bad, 25)

    def test_경기_한_판의_크기(self):
        """유닛 10개, 30초, 25Hz = 751프레임. 프로토콜의 메시지 한도(64KiB)와 비교하려고 크기를 본다."""
        rng = np.random.default_rng(1)
        base = rng.uniform(0, 100, (10, 9, 3))
        frames = []
        for k in range(751):   # 매끄럽게 움직이는 값으로 만든다 (실제 리플레이는 훨씬 더 잘 압축된다)
            f = np.zeros((10, 9, 7), dtype=np.float32)
            f[..., :3] = base + 0.05 * k
            f[..., 3] = 1.0
            frames.append(f)
        blob = replay.Replay.from_poses(np.stack(frames), 25).to_bytes()
        raw = 751 * 10 * 9 * 7 * 2
        print(f"\n    리플레이 비압축 {raw:,}바이트 -> 압축 후 {len(blob):,}바이트 (매끄러운 합성 데이터)", end="")
        self.assertLess(len(blob), raw)


class RejectTests(unittest.TestCase):
    def reject(self, data, msg=""):
        with self.assertRaises(replay.ReplayError, msg=msg):
            replay.Replay.from_bytes(data)

    def good(self):
        return replay.Replay.from_poses(random_frames(f=3), 25).to_bytes()

    def test_너무_짧다(self):
        self.reject(b"")
        self.reject(self.good()[:10])

    def test_magic과_version(self):
        g = bytearray(self.good())
        g[0:4] = b"XXXX"
        self.reject(bytes(g))
        g = bytearray(self.good())
        g[4:6] = struct.pack("<H", 2)
        self.reject(bytes(g))

    def test_헤더_값이_범위를_벗어나면_거부(self):
        for f, n, b, hz in ((0, 3, 9, 25), (replay.MAX_FRAMES + 1, 3, 9, 25), (3, 0, 9, 25), (3, replay.MAX_UNITS + 1, 9, 25),
                            (3, 3, 0, 25), (3, 3, replay.MAX_BODIES + 1, 25), (3, 3, 9, 0)):
            with self.subTest(f=f, n=n, b=b, hz=hz):
                self.reject(pack(f, n, b, hz, zlib.compress(b"\0" * 100)))

    def test_풀었을_때_상한을_넘는_선언은_압축을_풀기_전에_거부(self):
        # 헤더가 거대한 크기를 선언해도 메모리를 잡지 않고 거부해야 한다.
        self.reject(pack(replay.MAX_FRAMES, replay.MAX_UNITS, replay.MAX_BODIES, 25, zlib.compress(b"\0" * 10)))

    def test_압축_폭탄은_선언한_크기까지만_푼다(self):
        # 헤더는 작게 선언하고 실제로는 훨씬 큰 데이터를 압축해 둔다.
        bomb = zlib.compress(b"\0" * (50 * 1024 * 1024), 9)
        self.assertLess(len(bomb), 100 * 1024)
        self.reject(pack(2, 2, 2, 25, bomb))

    def test_압축이_깨졌으면_거부(self):
        g = bytearray(self.good())
        for i in range(HEADER.size + 4, min(len(g), HEADER.size + 24)):
            g[i] ^= 0xFF
        self.reject(bytes(g))

    def test_본문이_모자라거나_남으면_거부(self):
        f, n, b = 3, 3, 9
        expected = f * n * b * 14
        self.reject(pack(f, n, b, 25, zlib.compress(b"\0" * (expected - 2))))
        self.reject(pack(f, n, b, 25, zlib.compress(b"\0" * (expected + 2))))
        self.assertEqual(replay.Replay.from_bytes(pack(f, n, b, 25, zlib.compress(b"\0" * expected))).n_frames, 3)

    def test_압축_뒤에_쓰레기가_붙으면_거부(self):
        f, n, b = 3, 3, 9
        self.reject(pack(f, n, b, 25, zlib.compress(b"\0" * (f * n * b * 14)) + b"garbage"))


if __name__ == "__main__":
    unittest.main()
