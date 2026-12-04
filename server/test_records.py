"""records.py 단위 테스트: 기록 검사(validate), 좋고 나쁨, 저장소(날씨마다 하나, 순위표, 다시 열기, 스레드).
실행: cd server && python3 -m unittest"""
import os
import tempfile
import threading
import unittest

import records as recordsmod
from records import RecordStore, better, validate

WEATHERS = ("clear", "dust", "rain")


def msg(**kw):
    base = {"type": "record_submit", "weather": "clear", "track_length": 50.0, "duration": 30.0, "seed": 1234, "finished": True, "time": 21.2,
            "distance": 55.0, "generation": 12, "recorded_at": 1700000000.0, "model_name": "내 모델", "rid": "L9"}
    base.update(kw)
    return base


def rec(finished=True, time=20.0, distance=55.0, weather="clear", name="모델", generation=1):
    return validate(msg(finished=finished, time=time if finished else -1, distance=distance, weather=weather, model_name=name, generation=generation), WEATHERS)[0]


class ValidateTests(unittest.TestCase):
    def code(self, **kw):
        record, error = validate(msg(**kw), WEATHERS)
        self.assertIsNone(record, kw)
        return error[0]

    def test_올바른_기록은_통과하고_필드가_정리된다(self):
        record, error = validate(msg(), WEATHERS)
        self.assertIsNone(error)
        self.assertEqual(record, {"weather": "clear", "seed": 1234, "finished": True, "time": 21.2, "distance": 55.0, "generation": 12,
                                  "recorded_at": 1700000000.0, "model_name": "내 모델"})  # rid, type, 조건은 저장하지 않는다

    def test_정수로_보낸_수도_받는다(self):
        record, _ = validate(msg(track_length=50, duration=30, time=21, distance=55, recorded_at=0), WEATHERS)
        self.assertEqual((record["time"], record["distance"], record["recorded_at"]), (21.0, 55.0, 0.0))

    def test_날씨(self):
        for bad in ("snow", "", None, 5, ["clear"], "CLEAR"):
            self.assertEqual(self.code(weather=bad), "bad_weather", bad)
        self.assertEqual(validate({k: v for k, v in msg().items() if k != "weather"}, WEATHERS)[1][0], "bad_weather")
        for ok in WEATHERS:
            self.assertIsNotNone(validate(msg(weather=ok), WEATHERS)[0])

    def test_공식_조건이_아니면_record_conditions(self):
        self.assertEqual(self.code(track_length=100.0), "record_conditions")
        self.assertEqual(self.code(duration=60.0), "record_conditions")
        self.assertEqual(self.code(track_length=50.5), "record_conditions")

    def test_조건이_수가_아니면_bad_record(self):
        for bad in ("50", None, True, float("nan"), float("inf"), 10 ** 400):
            self.assertEqual(self.code(track_length=bad), "bad_record", bad)
            self.assertEqual(self.code(duration=bad), "bad_record", bad)

    def test_시드(self):
        for bad in (-1, 2 ** 31, 1.5, "1", None, True):
            self.assertEqual(self.code(seed=bad), "bad_record", bad)
        for ok in (0, 2 ** 31 - 1):
            self.assertIsNotNone(validate(msg(seed=ok), WEATHERS)[0])

    def test_finished_는_불리언이어야_한다(self):
        for bad in (1, 0, "true", None):
            self.assertEqual(self.code(finished=bad), "bad_record", bad)

    def test_완주한_기록의_시각(self):
        for bad in (0, -1, 30.01, 100, "21", None, True, float("nan"), float("inf")):
            self.assertEqual(self.code(time=bad), "bad_record", bad)
        for ok in (30, 30.0, 0.01 + 4.2, 20):
            self.assertIsNotNone(validate(msg(time=ok), WEATHERS)[0], ok)

    def test_완주하지_못한_기록의_시각은_정확히_마이너스_1(self):
        self.assertIsNotNone(validate(msg(finished=False, time=-1), WEATHERS)[0])
        self.assertIsNotNone(validate(msg(finished=False, time=-1.0), WEATHERS)[0])
        for bad in (0, 12.5, -2, None, "-1", float("nan")):
            self.assertEqual(self.code(finished=False, time=bad), "bad_record", bad)

    def test_완주_속도가_말이_안_되면_거른다(self):
        self.assertEqual(self.code(time=4.0), "bad_record")      # 50m / 4초 = 12.5m/s
        self.assertEqual(self.code(time=0.5), "bad_record")
        self.assertIsNotNone(validate(msg(time=4.2), WEATHERS)[0])   # 11.9m/s
        # 못 넘은 기록에는 속도 검사가 없다
        self.assertIsNotNone(validate(msg(finished=False, time=-1, distance=40.0), WEATHERS)[0])

    def test_거리(self):
        for bad in (1000.1, -1000.1, "5", None, True, float("nan"), float("inf"), 10 ** 400):
            self.assertEqual(self.code(distance=bad), "bad_record", bad)
        for ok in (1000, -1000, 0, -2.5):
            self.assertIsNotNone(validate(msg(distance=ok), WEATHERS)[0], ok)

    def test_세대(self):
        for bad in (-1, 10 ** 9 + 1, 1.5, "1", None, True):
            self.assertEqual(self.code(generation=bad), "bad_record", bad)
        self.assertIsNotNone(validate(msg(generation=0), WEATHERS)[0])
        self.assertIsNotNone(validate(msg(generation=10 ** 9), WEATHERS)[0])

    def test_기록한_시각(self):
        for bad in (-0.001, "now", None, True, float("nan"), float("inf")):
            self.assertEqual(self.code(recorded_at=bad), "bad_record", bad)

    def test_모델_이름(self):
        for bad in ("", "x" * 65, "줄\n바꿈", "탭\t", "\x00", "\ud800", None, 5, ["a"], "​숨김"):
            self.assertEqual(self.code(model_name=bad), "bad_record", repr(bad))
        for ok in ("a", "x" * 64, "빠른 모델 2호", "<b>태그</b>", "emoji \U0001F600"):
            self.assertEqual(validate(msg(model_name=ok), WEATHERS)[0]["model_name"], ok)

    def test_필드가_빠지면_bad_record(self):
        for key in ("seed", "finished", "time", "distance", "generation", "recorded_at", "model_name", "track_length", "duration"):
            m = msg()
            del m[key]
            self.assertEqual(validate(m, WEATHERS)[1][0], "bad_record", key)

    def test_에러에는_사람이_읽을_설명이_있다(self):
        _, (code, text) = validate(msg(seed=-1), WEATHERS)
        self.assertTrue(isinstance(text, str) and "seed" in text)


class BetterTests(unittest.TestCase):
    def test_이전_기록이_없으면_좋다(self):
        self.assertTrue(better(rec(), None))

    def test_완주한_기록이_못_넘은_기록보다_낫다(self):
        self.assertTrue(better(rec(True, 30.0), rec(False, distance=49.9)))
        self.assertFalse(better(rec(False, distance=900.0), rec(True, 30.0)))

    def test_완주끼리는_빠른_쪽이_낫다(self):
        self.assertTrue(better(rec(True, 20.0), rec(True, 20.5)))
        self.assertFalse(better(rec(True, 20.5), rec(True, 20.0)))

    def test_못_넘은_기록끼리는_멀리_간_쪽이_낫다(self):
        self.assertTrue(better(rec(False, distance=30.0), rec(False, distance=20.0)))
        self.assertFalse(better(rec(False, distance=20.0), rec(False, distance=30.0)))

    def test_같으면_엄밀하게_좋지_않다(self):
        self.assertFalse(better(rec(True, 20.0, generation=99), rec(True, 20.0)))
        self.assertFalse(better(rec(False, distance=20.0), rec(False, distance=20.0)))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "records.sqlite3")
        self.store = RecordStore(self.path)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: self.store.close() if self.store else None)

    def test_처음_올리면_저장되고_1위다(self):
        r = self.store.submit("alice", rec(True, 21.2, name="내 모델", generation=12), 100.0)
        self.assertEqual((r["improved"], r["rank"], r["total"]), (True, 1, 1))
        self.assertEqual(r["best"], {"rank": 1, "user": "alice", "model_name": "내 모델", "generation": 12, "finished": True, "time": 21.2,
                                     "distance": 55.0, "recorded_at": 1700000000.0})
        self.assertEqual(self.store.count(), 1)

    def test_더_좋은_기록만_바꾼다(self):
        self.store.submit("alice", rec(True, 25.0, name="옛"), 1.0)
        worse = self.store.submit("alice", rec(True, 26.0, name="나쁜"), 2.0)
        self.assertEqual((worse["improved"], worse["best"]["model_name"], worse["best"]["time"]), (False, "옛", 25.0))   # 저장된 것을 그대로 돌려준다
        same = self.store.submit("alice", rec(True, 25.0, name="같은"), 3.0)
        self.assertEqual((same["improved"], same["best"]["model_name"]), (False, "옛"))
        better_ = self.store.submit("alice", rec(True, 24.0, name="새"), 4.0)
        self.assertEqual((better_["improved"], better_["best"]["model_name"], better_["best"]["time"]), (True, "새", 24.0))
        self.assertEqual(self.store.count(), 1)  # 사용자마다 날씨마다 하나

    def test_날씨마다_따로_저장한다(self):
        self.store.submit("alice", rec(True, 25.0, weather="clear"), 1.0)
        self.store.submit("alice", rec(True, 28.0, weather="rain"), 2.0)
        self.assertEqual(self.store.count(), 2)
        self.assertEqual(self.store.ranking("clear", "alice")["me"]["time"], 25.0)
        self.assertEqual(self.store.ranking("rain", "alice")["me"]["time"], 28.0)
        self.assertEqual(self.store.ranking("dust", "alice"), {"entries": [], "total": 0, "me": None})

    def test_순위는_완주_시각_미완주_거리_순이다(self):
        self.store.submit("slow", rec(True, 29.0), 1.0)
        self.store.submit("far", rec(False, distance=45.0), 2.0)
        self.store.submit("fast", rec(True, 18.0), 3.0)
        self.store.submit("near", rec(False, distance=10.0), 4.0)
        board = self.store.ranking("clear", "near")
        self.assertEqual([e["user"] for e in board["entries"]], ["fast", "slow", "far", "near"])
        self.assertEqual([e["rank"] for e in board["entries"]], [1, 2, 3, 4])
        self.assertEqual(board["total"], 4)
        self.assertEqual(board["me"]["rank"], 4)
        self.assertEqual([e["time"] for e in board["entries"]], [18.0, 29.0, -1, -1])   # 못 넘으면 time 은 -1

    def test_같은_기록이면_먼저_저장한_쪽이_앞이다(self):
        self.store.submit("second", rec(True, 20.0), 20.0)
        self.store.submit("first", rec(True, 20.0), 10.0)   # 저장 시각이 더 이르다
        self.assertEqual([e["user"] for e in self.store.ranking("clear", "x")["entries"]], ["first", "second"])
        r = self.store.submit("third", rec(True, 20.0), 30.0)
        self.assertEqual((r["rank"], r["total"]), (3, 3))   # 순위는 겹치지 않는다

    def test_기록을_갱신하면_순위가_오르고_다른_사람은_밀린다(self):
        self.store.submit("a", rec(True, 20.0), 1.0)
        self.store.submit("b", rec(True, 25.0), 2.0)
        r = self.store.submit("b", rec(True, 15.0), 3.0)
        self.assertEqual((r["improved"], r["rank"], r["total"]), (True, 1, 2))
        self.assertEqual([(e["user"], e["rank"]) for e in self.store.ranking("clear", "a")["entries"]], [("b", 1), ("a", 2)])

    def test_못_넘은_기록을_완주_기록으로_바꿀_수_있다(self):
        self.store.submit("a", rec(False, distance=44.0), 1.0)
        r = self.store.submit("a", rec(True, 30.0), 2.0)
        self.assertTrue(r["improved"])
        self.assertEqual(self.store.ranking("clear", "a")["me"]["finished"], True)

    def test_상위_limit_명만_주고_내_항목은_밖이어도_준다(self):
        for i in range(8):
            self.store.submit(f"u{i}", rec(True, 10.0 + i), float(i))
        board = self.store.ranking("clear", "u6", limit=3)
        self.assertEqual([e["user"] for e in board["entries"]], ["u0", "u1", "u2"])
        self.assertEqual((board["total"], board["me"]["user"], board["me"]["rank"]), (8, "u6", 7))
        self.assertIsNone(self.store.ranking("clear", "nobody", limit=3)["me"])

    def test_기본은_상위_50명이다(self):
        for i in range(55):
            self.store.submit(f"u{i:02d}", rec(True, 10.0 + i * 0.1), float(i))
        board = self.store.ranking("clear", "u54")
        self.assertEqual((len(board["entries"]), board["total"], board["me"]["rank"]), (50, 55, 55))

    def test_다시_열어도_기록과_순위가_그대로다(self):
        self.store.submit("a", rec(True, 20.0, name="가"), 1.0)
        self.store.submit("b", rec(False, distance=30.0, name="나"), 2.0)
        self.store.submit("a", rec(True, 15.0, weather="rain"), 3.0)
        before = (self.store.ranking("clear", "a"), self.store.ranking("rain", "a"))
        self.store.close()
        self.store = RecordStore(self.path)
        self.assertEqual((self.store.ranking("clear", "a"), self.store.ranking("rain", "a")), before)
        self.assertEqual(self.store.count(), 3)
        self.assertFalse(self.store.submit("b", rec(False, distance=20.0), 9.0)["improved"])   # 다시 연 뒤에도 비교한다

    def test_파일은_소유자만_읽는다(self):
        if os.name == "nt":
            self.skipTest("POSIX 권한")
        self.assertEqual(os.stat(self.path).st_mode & 0o077, 0)

    def test_디스크에_쓰지_못하면_메모리도_바뀌지_않는다(self):
        self.store.submit("a", rec(True, 30.0), 1.0)
        self.store._db.close()   # 이후의 쓰기는 sqlite3.ProgrammingError
        with self.assertRaises(Exception):
            self.store.submit("a", rec(True, 10.0), 2.0)
        self.assertEqual(self.store.ranking("clear", "a")["me"]["time"], 30.0)
        self.store = None

    def test_여러_스레드가_동시에_올려도_순위가_일관된다(self):
        def worker(n):
            for i in range(20):
                self.store.submit(f"u{n}", rec(True, 29.0 - i * 0.1 - n * 0.01), float(n * 100 + i))

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        reads = []
        while any(t.is_alive() for t in threads):
            board = self.store.ranking("clear", "u0")
            reads.append([e["rank"] for e in board["entries"]])
        for t in threads:
            t.join()
        for ranks in reads:   # 읽는 도중에도 순위는 1, 2, 3... 이다
            self.assertEqual(ranks, list(range(1, len(ranks) + 1)))
        board = self.store.ranking("clear", "u0")
        self.assertEqual([e["user"] for e in board["entries"]], [f"u{n}" for n in (5, 4, 3, 2, 1, 0)])
        self.assertTrue(all(abs(e["time"] - (29.0 - 1.9 - int(e["user"][1]) * 0.01)) < 1e-9 for e in board["entries"]))


class ConstantsTests(unittest.TestCase):
    def test_알려진_값(self):
        self.assertEqual((recordsmod.OFFICIAL_TRACK_LENGTH, recordsmod.OFFICIAL_DURATION), (50.0, 30.0))
        self.assertEqual(recordsmod.RANKING_LIMIT, 50)


if __name__ == "__main__":
    unittest.main()
