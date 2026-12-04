"""models.py 단위 테스트: 대표 모델 저장소(사용자마다 칸 1~3, 같은 칸에 올리면 그 칸만 덮어쓰기). 실행: cd server && python3 -m unittest"""
import hashlib
import os
import random
import sqlite3
import stat
import tempfile
import threading
import unittest

from models import ModelStore

REPORT = {"name": "내모델", "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 4321, "fingerprint": "ab" * 32, "generation": 0}


class ModelStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "models.sqlite3")
        self.store = ModelStore(self.path)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.store.close()
        except sqlite3.ProgrammingError:
            pass

    def test_저장하고_읽는다(self):
        blob = b"PK\x03\x04" + b"x" * 1000
        self.assertFalse(self.store.has("alice", 1))
        self.assertIsNone(self.store.info("alice", 1))
        self.assertFalse(self.store.put("alice", 1, blob, REPORT, now=100.0))  # 처음이라 덮어쓴 것이 아니다
        self.assertTrue(self.store.has("alice", 1))
        self.assertEqual(self.store.get_blob("alice", 1), blob)
        self.assertEqual(self.store.info("alice", 1), {
            "name": "내모델", "sha256": hashlib.sha256(blob).hexdigest(), "size": len(blob), "obs_dim": 38, "act_dim": 10,
            "max_fuel_per_step": 4321, "generation": 0, "fingerprint": "ab" * 32, "uploaded_at": 100.0})

    def test_세대와_같은_모델의_지문은_워커의_보고서를_그대로_저장한다(self):
        """세대는 올린 사람이 적은 표시값이라 서버가 검증하거나 덮어쓰지 않는다 (사용자 결정, C-9). 지문은 세대가 달라도 같다."""
        self.store.put("alice", 1, b"gen0", {**REPORT, "generation": 0}, now=1.0)
        self.store.put("alice", 2, b"gen7-bytes", {**REPORT, "generation": 7}, now=1.0)
        self.assertEqual([(i["slot"], i["generation"], i["fingerprint"]) for i in self.store.infos("alice")], [(1, 0, "ab" * 32), (2, 7, "ab" * 32)])
        self.assertNotEqual(self.store.info("alice", 1)["sha256"], self.store.info("alice", 2)["sha256"])  # 바이트는 다르고 지문은 같다
        self.store.put("bob", 1, b"x", {k: v for k, v in REPORT.items() if k != "generation"}, now=1.0)  # 세대가 없는 보고서는 0
        self.assertEqual(self.store.info("bob", 1)["generation"], 0)
        with self.assertRaises(KeyError):  # 지문은 꼭 있어야 한다 (클라이언트가 같은 모델인지 보는 값)
            self.store.put("bob", 2, b"x", {k: v for k, v in REPORT.items() if k != "fingerprint"}, now=1.0)
        self.assertFalse(self.store.has("bob", 2))

    def test_사용자마다_칸_세_개이고_서로_영향이_없다(self):
        for slot in (1, 2, 3):
            self.assertFalse(self.store.put("alice", slot, f"A{slot}".encode(), {**REPORT, "name": f"a{slot}"}, now=float(slot)))
        self.assertEqual(self.store.slots("alice"), [1, 2, 3])
        self.assertEqual([self.store.get_blob("alice", s) for s in (1, 2, 3)], [b"A1", b"A2", b"A3"])
        self.assertEqual([i["slot"] for i in self.store.infos("alice")], [1, 2, 3])
        self.assertEqual([i["name"] for i in self.store.infos("alice")], ["a1", "a2", "a3"])
        self.assertEqual((self.store.slots("bob"), self.store.infos("bob")), ([], []))  # 다른 사용자는 비어 있다
        self.assertEqual(self.store.count(), 3)

    def test_같은_칸에_다시_올리면_그_칸만_덮어쓴다(self):
        self.store.put("alice", 1, b"first", REPORT, now=1.0)
        self.store.put("alice", 2, b"other-slot", REPORT, now=1.0)
        self.assertTrue(self.store.put("alice", 1, b"second-version", {**REPORT, "name": "새모델"}, now=2.0))
        self.assertEqual(self.store.get_blob("alice", 1), b"second-version")
        self.assertEqual(self.store.get_blob("alice", 2), b"other-slot")  # 다른 칸은 그대로다
        info = self.store.info("alice", 1)
        self.assertEqual((info["name"], info["size"], info["uploaded_at"]), ("새모델", 14, 2.0))
        self.assertEqual(self.store.count(), 2)

    def test_유저마다_따로_저장된다(self):
        self.store.put("alice", 1, b"A", REPORT, now=1.0)
        self.store.put("bob", 1, b"B", REPORT, now=1.0)
        self.assertEqual((self.store.get_blob("alice", 1), self.store.get_blob("bob", 1), self.store.count()), (b"A", b"B", 2))

    def test_지우기는_그_칸만(self):
        self.store.put("alice", 1, b"A", REPORT, now=1.0)
        self.store.put("alice", 3, b"C", REPORT, now=1.0)
        self.assertTrue(self.store.delete("alice", 1))
        self.assertFalse(self.store.delete("alice", 1))
        self.assertEqual((self.store.has("alice", 1), self.store.get_blob("alice", 1)), (False, None))
        self.assertEqual((self.store.slots("alice"), self.store.get_blob("alice", 3)), ([3], b"C"))

    def test_없는_유저와_칸(self):
        self.assertIsNone(self.store.get_blob("nobody", 1))
        self.assertFalse(self.store.delete("nobody", 1))
        self.store.put("alice", 1, b"A", REPORT, now=1.0)
        self.assertIsNone(self.store.get_blob("alice", 2))
        self.assertFalse(self.store.delete("alice", 2))

    def test_칸_번호는_1에서_3(self):
        for bad in (0, 4, -1, 1.0, True, "1", None):
            with self.subTest(slot=bad):
                with self.assertRaises(ValueError):
                    self.store.put("alice", bad, b"A", REPORT, now=1.0)
        self.assertEqual(self.store.count(), 0)

    def test_info_는_복사본을_준다(self):
        self.store.put("alice", 1, b"A", REPORT, now=1.0)
        self.store.info("alice", 1)["name"] = "망가뜨림"
        self.store.infos("alice")[0]["name"] = "망가뜨림"
        self.assertEqual(self.store.info("alice", 1)["name"], "내모델")

    def test_전체_용량을_센다(self):
        self.assertEqual(self.store.total_bytes(), 0)
        self.store.put("alice", 1, b"x" * 100, REPORT, now=1.0)
        self.store.put("alice", 2, b"y" * 50, REPORT, now=1.0)
        self.store.put("bob", 1, b"z" * 10, REPORT, now=1.0)
        self.assertEqual(self.store.total_bytes(), 160)
        self.store.put("alice", 1, b"x" * 30, REPORT, now=2.0)  # 덮어쓰면 차이만큼만 바뀐다
        self.assertEqual(self.store.total_bytes(), 90)
        self.store.delete("alice", 2)
        self.store.delete("alice", 2)  # 두 번 지워도 두 번 빼지 않는다
        self.assertEqual(self.store.total_bytes(), 40)

    def test_다시_열어도_남아_있고_캐시와_용량도_복원된다(self):
        self.store.put("alice", 1, b"data-A", REPORT, now=5.0)
        self.store.put("alice", 3, b"data-C!", REPORT, now=6.0)
        self.store.close()
        again = ModelStore(self.path)
        self.addCleanup(again.close)
        self.assertEqual((again.slots("alice"), again.get_blob("alice", 1), again.get_blob("alice", 3)), ([1, 3], b"data-A", b"data-C!"))
        self.assertEqual((again.info("alice", 1)["uploaded_at"], again.total_bytes(), again.count()), (5.0, 13, 2))
        self.assertEqual((again.info("alice", 1)["fingerprint"], again.info("alice", 1)["generation"]), ("ab" * 32, 0))

    def test_큰_번들도_저장된다(self):
        blob = os.urandom(16 * 1024 * 1024)
        self.store.put("alice", 2, blob, REPORT, now=1.0)
        self.assertEqual(self.store.get_blob("alice", 2), blob)

    @unittest.skipIf(os.name == "nt", "Windows 는 POSIX 파일 권한 비트를 쓰지 않는다")
    def test_파일은_소유자만_읽는다(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_동시에_덮어써도_마지막_저장이_캐시와_디스크에서_같다(self):
        barrier = threading.Barrier(8)

        def worker(i):
            barrier.wait()
            self.store.put("alice", 1, f"v{i}".encode(), {**REPORT, "name": f"m{i}"}, now=float(i))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        info, blob = self.store.info("alice", 1), self.store.get_blob("alice", 1)
        self.assertEqual(info["sha256"], hashlib.sha256(blob).hexdigest())  # 캐시가 디스크와 어긋나지 않는다
        self.assertEqual(info["name"], "m" + blob.decode()[1:])
        self.assertEqual((self.store.count(), self.store.total_bytes()), (1, len(blob)))


class ReadChunkTests(unittest.TestCase):
    """read_chunk: model_get 이 쓰는 구간 읽기 (C-32)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ModelStore(os.path.join(self.tmp.name, "models.sqlite3"))
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.store.close)

    def test_구간으로_읽어_이어_붙이면_원본과_같다(self):
        blob = random.Random(3).randbytes(100_000)
        self.store.put("alice", 2, blob, REPORT, now=1.0)
        got = b""
        while True:
            total, digest, chunk = self.store.read_chunk("alice", 2, len(got), 32768)
            self.assertEqual((total, digest), (len(blob), hashlib.sha256(blob).hexdigest()))
            got += chunk
            if len(got) >= total:
                break
        self.assertEqual(got, blob)

    def test_끝_구간과_범위_밖과_빈_칸(self):
        blob = bytes(range(256)) * 4
        self.store.put("alice", 2, blob, REPORT, now=1.0)
        self.assertEqual(self.store.read_chunk("alice", 2, len(blob) - 3, 100)[2], blob[-3:])   # 끝을 넘겨 요청해도 남은 만큼만
        self.assertEqual(self.store.read_chunk("alice", 2, 0, 5)[2], blob[:5])
        for offset in (len(blob), len(blob) + 10, -1):
            self.assertEqual(self.store.read_chunk("alice", 2, offset, 10)[2], b"", offset)       # 범위 밖이면 빈 바이트(크기와 해시는 알려 준다)
        self.assertEqual(self.store.read_chunk("alice", 2, len(blob), 10)[0], len(blob))
        self.assertIsNone(self.store.read_chunk("alice", 3, 0, 10))                               # 빈 칸
        self.assertIsNone(self.store.read_chunk("bob", 2, 0, 10))                                 # 남의 칸은 보이지 않는다
        with self.assertRaises(ValueError):
            self.store.read_chunk("alice", 9, 0, 1)

    def test_덮어쓰면_새_번들의_크기와_해시와_바이트를_준다(self):
        self.store.put("alice", 1, b"A" * 5000, REPORT, now=1.0)
        self.store.put("alice", 1, b"B" * 300, REPORT, now=2.0)
        self.assertEqual(self.store.read_chunk("alice", 1, 0, 10), (300, hashlib.sha256(b"B" * 300).hexdigest(), b"B" * 10))
        self.assertEqual(self.store.read_chunk("alice", 1, 400, 10)[2], b"")                      # 옛 크기 기준 offset 은 범위 밖이 된다

    def test_읽는_도중에_덮어써도_크기와_해시와_바이트가_같은_번들의_것이다(self):
        a, b = b"A" * 70_000, b"B" * 30_000
        self.store.put("alice", 1, a, REPORT, now=1.0)
        stop, bad = threading.Event(), []

        def writer():
            n = 0
            while not stop.is_set():
                self.store.put("alice", 1, (a, b)[n % 2], REPORT, now=float(n))
                n += 1

        t = threading.Thread(target=writer)
        t.start()
        try:
            for _ in range(300):
                total, digest, chunk = self.store.read_chunk("alice", 1, 10, 20_000)
                if (total, digest, set(chunk)) not in ((len(a), hashlib.sha256(a).hexdigest(), {65}), (len(b), hashlib.sha256(b).hexdigest(), {66})):
                    bad.append((total, digest[:8], set(chunk)))
        finally:
            stop.set()
            t.join()
        self.assertEqual(bad, [])

    def test_블롭_부분_읽기가_없는_파이썬에서도_같은_결과(self):
        """파이썬 3.10 이하에는 Connection.blobopen 이 없어서 substr 로 읽는다."""
        class NoBlobopen:
            def __init__(self, db):
                self._db = db

            def execute(self, *args):
                return self._db.execute(*args)

        blob = random.Random(4).randbytes(5000)
        self.store.put("alice", 1, blob, REPORT, now=1.0)
        expected = self.store.read_chunk("alice", 1, 1234, 777)
        real = self.store._db
        self.store._db = NoBlobopen(real)
        try:
            self.assertEqual(self.store.read_chunk("alice", 1, 1234, 777), expected)
            self.assertEqual(expected[2], blob[1234:1234 + 777])
        finally:
            self.store._db = real


if __name__ == "__main__":
    unittest.main()
