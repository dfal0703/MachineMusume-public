"""client/training/records.py (훈련 랭킹의 기록)와 ModelStore 의 기록 저장, 훈련장이 판마다 기록을 남기는 것의 시험.
실행: python -m unittest discover -s client/training -t .   numpy, wasmtime, mujoco 가 없으면 건너뛴다."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = all(importlib.util.find_spec(m) is not None for m in ("numpy", "wasmtime", "mujoco"))

if HAVE:
    import numpy as np
    from sim import ACT_DIM
    from sim.arena import WEATHERS, ArenaConfig
    from client.training import ModelStore, StoreError, TrainingGround
    from client.training import records
    from client.training.test_store import mlp

SHORT = 2.0


def rec(weather="clear", finished=True, time=21.2, distance=55.0, generation=3, seed=7, at=1700000000.0):
    return records.make(weather, seed, finished, time, distance, generation, at)


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class RecordRulesTests(unittest.TestCase):
    def test_공식_조건은_경기의_기본값과_같다(self):
        cfg = ArenaConfig()
        self.assertEqual((records.OFFICIAL_TRACK_LENGTH, records.OFFICIAL_DURATION), (cfg.track_length, cfg.duration))
        self.assertEqual(set(records.WEATHERS), set(WEATHERS))

    def test_공식_조건인지(self):
        self.assertTrue(records.is_official("clear", 50.0, 30.0))
        self.assertTrue(records.is_official("rain", 50, 30))
        for args in (("fog", 50.0, 30.0), ("clear", 100.0, 30.0), ("clear", 50.0, 10.0), ("clear", "50", 30.0), ("clear", 50.0, None),
                     ("clear", float("nan"), 30.0), ("clear", True, 30.0), (None, 50.0, 30.0)):
            with self.subTest(args=args):
                self.assertFalse(records.is_official(*args))

    def test_만든_기록은_검사를_통과하고_그대로_돌아온다(self):
        r = rec(time=21.234, distance=55.12345)
        self.assertEqual(records.clean(r), r)
        self.assertEqual(r["time"], 21.23)
        self.assertEqual(r["distance"], 55.123)
        self.assertEqual(records.clean(json.loads(json.dumps(r))), r, "JSON 을 거쳐도 같다")

    def test_못_넘은_기록의_시각은_항상_마이너스_1(self):
        r = rec(finished=False, time=17.3, distance=20.0)
        self.assertEqual(r["time"], -1.0)
        self.assertEqual(records.clean(r), r)

    def test_올바르지_않은_기록은_None(self):
        good = rec()
        bad = [None, 5, [], "x", {}, {**good, "weather": "fog"}, {**good, "track_length": 60.0}, {**good, "duration": 10.0}, {**good, "seed": -1},
               {**good, "seed": 2 ** 31}, {**good, "seed": 1.5}, {**good, "seed": True}, {**good, "finished": 1}, {**good, "time": 0.0},
               {**good, "time": 30.5}, {**good, "time": float("nan")}, {**good, "time": "빠름"}, {**good, "distance": 1e9}, {**good, "distance": float("inf")},
               {**good, "generation": -1}, {**good, "generation": 10 ** 10}, {**good, "generation": True}, {**good, "recorded_at": -5},
               {**good, "finished": False, "time": 12.0}]
        for b in bad:
            with self.subTest(record=b):
                self.assertIsNone(records.clean(b))
        for key in good:
            with self.subTest(missing=key):
                self.assertIsNone(records.clean({k: v for k, v in good.items() if k != key}))

    def test_기록의_좋고_나쁨(self):
        fast, slow = rec(time=20.0), rec(time=25.0)
        far, near = rec(finished=False, distance=40.0), rec(finished=False, distance=10.0)
        self.assertTrue(records.better(fast, slow))
        self.assertFalse(records.better(slow, fast))
        self.assertFalse(records.better(fast, rec(time=20.0, seed=99)), "같으면 먼저 세운 쪽을 남긴다")
        self.assertTrue(records.better(slow, far), "결승선을 넘은 기록이 못 넘은 기록보다 낫다")
        self.assertFalse(records.better(far, slow))
        self.assertTrue(records.better(far, near))
        self.assertFalse(records.better(near, far))
        self.assertTrue(records.better(near, None))
        self.assertEqual(sorted([near, slow, far, fast], key=records.sort_key), [fast, slow, far, near])

    def test_한_줄_글(self):
        self.assertEqual(records.label(rec(time=21.24)), "완주 21.2초")
        self.assertEqual(records.label(rec(finished=False, distance=42.55)), "미완주 42.5m")


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class StoreRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ModelStore(os.path.join(self.tmp.name, "models"))
        self.a = self.store.create("가", bundle=mlp(1))
        self.b = self.store.create("나", bundle=mlp(2))

    def path(self, model_id):
        return os.path.join(self.store.path(model_id), "records.json")

    def test_처음에는_기록이_없고_파일도_만들지_않는다(self):
        self.assertEqual(self.store.records(self.a.id), {})
        self.assertFalse(os.path.exists(self.path(self.a.id)))
        self.assertEqual(self.store.best_records(), {})

    def test_더_좋을_때만_바뀐다(self):
        self.assertTrue(self.store.update_record(self.a.id, rec(time=25.0)))
        self.assertFalse(self.store.update_record(self.a.id, rec(time=25.0, seed=2)), "같은 기록은 바꾸지 않는다")
        self.assertFalse(self.store.update_record(self.a.id, rec(time=26.0)))
        self.assertFalse(self.store.update_record(self.a.id, rec(finished=False, distance=49.0)))
        self.assertEqual(self.store.records(self.a.id)["clear"]["time"], 25.0)
        self.assertTrue(self.store.update_record(self.a.id, rec(time=23.5, seed=9)))
        self.assertEqual((self.store.records(self.a.id)["clear"]["time"], self.store.records(self.a.id)["clear"]["seed"]), (23.5, 9))

    def test_못_넘은_기록은_멀리_갈수록_낫고_넘으면_그것이_낫다(self):
        self.assertTrue(self.store.update_record(self.a.id, rec(finished=False, distance=10.0)))
        self.assertTrue(self.store.update_record(self.a.id, rec(finished=False, distance=20.0)))
        self.assertFalse(self.store.update_record(self.a.id, rec(finished=False, distance=15.0)))
        self.assertTrue(self.store.update_record(self.a.id, rec(time=29.0)))
        self.assertTrue(self.store.records(self.a.id)["clear"]["finished"])

    def test_날씨마다_따로_남는다(self):
        self.store.update_record(self.a.id, rec("clear", time=30.0))
        self.store.update_record(self.a.id, rec("rain", time=29.0))
        self.assertEqual(sorted(self.store.records(self.a.id)), ["clear", "rain"])
        self.assertFalse(self.store.update_record(self.a.id, rec("rain", time=29.5)))
        self.assertTrue(self.store.update_record(self.a.id, rec("clear", time=29.0)))

    def test_다른_저장소_객체가_읽어도_같다(self):
        self.store.update_record(self.a.id, rec(time=30.0))
        again = ModelStore(self.store.root)
        self.assertEqual(again.records(self.a.id), self.store.records(self.a.id))

    def test_모양이_틀린_기록은_StoreError(self):
        for bad in ({}, {**rec(), "weather": "fog"}, None, {**rec(), "time": float("nan")}):
            with self.subTest(bad=bad):
                with self.assertRaises(StoreError) as c:
                    self.store.update_record(self.a.id, bad)
                self.assertEqual(c.exception.code, "bad_record")
        self.assertFalse(os.path.exists(self.path(self.a.id)))

    def test_없는_모델은_StoreError(self):
        for fn in (self.store.records, lambda m: self.store.update_record(m, rec())):
            with self.assertRaises(StoreError) as c:
                fn("m99")
            self.assertEqual(c.exception.code, "no_such_model")

    def test_저장_파일이_망가져도_읽기는_죽지_않는다(self):
        self.store.update_record(self.a.id, rec("clear", time=30.0))
        self.store.update_record(self.a.id, rec("rain", time=29.0))
        with open(self.path(self.a.id), encoding="utf-8") as f:
            good = json.load(f)
        for text in ("", "{", "[]", "5", "null", json.dumps({"clear": 5, "rain": good["rain"]}), json.dumps({"clear": good["rain"], "rain": good["rain"]}),
                     json.dumps({"clear": {**good["clear"], "time": "빠름"}})):
            with self.subTest(text=text[:40]):
                with open(self.path(self.a.id), "w", encoding="utf-8") as f:
                    f.write(text)
                out = self.store.records(self.a.id)
                self.assertIsInstance(out, dict)
                for weather, r in out.items():
                    self.assertEqual(r["weather"], weather)

    def test_망가진_파일_위에도_새_기록을_쓸_수_있다(self):
        with open(self.path(self.a.id), "w", encoding="utf-8") as f:
            f.write("{망가짐")
        self.assertTrue(self.store.update_record(self.a.id, rec(time=30.0)))
        self.assertEqual(self.store.records(self.a.id)["clear"]["time"], 30.0)

    def test_모든_모델을_통틀어_날씨마다_가장_좋은_기록(self):
        self.store.update_record(self.a.id, rec("clear", time=30.0))
        self.store.update_record(self.b.id, rec("clear", time=25.0, generation=8))
        self.store.update_record(self.a.id, rec("rain", finished=False, distance=12.0))
        best = self.store.best_records()
        self.assertEqual({w: (m.id, r["time"]) for w, (m, r) in best.items()}, {"clear": (self.b.id, 25.0), "rain": (self.a.id, -1.0)})

    def test_같은_기록이면_번호가_앞선_모델(self):
        self.store.update_record(self.b.id, rec("clear", time=25.0))
        self.store.update_record(self.a.id, rec("clear", time=25.0))
        self.assertEqual(self.store.best_records()["clear"][0].id, self.a.id)

    def test_모델을_지우면_기록도_사라진다(self):
        self.store.update_record(self.a.id, rec(time=25.0))
        self.store.delete(self.a.id)
        self.assertEqual(self.store.best_records(), {})

    def test_이름을_바꾸거나_세대가_올라도_기록은_남는다(self):
        self.store.update_record(self.a.id, rec(time=25.0, generation=3))
        self.store.rename(self.a.id, "새 이름")
        self.store.bump_generation(self.a.id, 5)
        r = self.store.records(self.a.id)["clear"]
        self.assertEqual((r["time"], r["generation"]), (25.0, 3), "기록에는 세운 때의 세대가 남는다")


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class GroundRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ModelStore(os.path.join(self.tmp.name, "models"))
        self.a = self.store.create("가", bundle=mlp(1))
        self.b = self.store.create("나", bundle=mlp(2))

    def episode(self, g, seed=1):
        g.reset(seed)
        shape = (ACT_DIM,) if g.units == 1 else (g.units, ACT_DIM)
        done = False
        while not done:
            _, done, info = g.step(np.zeros(shape))
        return info

    def official_short(self):
        """짧은 판(2초)을 공식 조건으로 만든다 (진짜 30초 판은 시험에 너무 느리다)."""
        return mock.patch.multiple(records, OFFICIAL_DURATION=SHORT)

    def test_공식_조건이_아닌_판은_기록이_되지_않는다(self):
        g = TrainingGround(self.store, [self.a.id], duration=SHORT)
        self.episode(g)
        self.assertEqual(self.store.records(self.a.id), {})
        self.assertEqual(g.last_records, {})
        self.assertFalse(os.path.exists(os.path.join(self.store.path(self.a.id), "records.json")))

    def test_공식_조건의_판은_끝나면_최고_기록이_된다(self):
        with self.official_short():
            g = TrainingGround(self.store, [self.a.id], duration=SHORT, weather="rain")
            info = self.episode(g, seed=4)
            r = self.store.records(self.a.id)["rain"]
            self.assertEqual((r["finished"], r["time"], r["seed"], r["generation"], r["weather"]), (False, -1.0, 4, info["generations"][self.a.id], "rain"))
            self.assertAlmostEqual(r["distance"], info["distance"], places=2)
            self.assertEqual(g.last_records, {self.a.id: r})

    def test_더_나쁜_판은_기록을_바꾸지_않고_새_기록도_알리지_않는다(self):
        with self.official_short():
            g = TrainingGround(self.store, [self.a.id], duration=SHORT)
            self.episode(g, seed=1)
            first = self.store.records(self.a.id)["clear"]
            with mock.patch.object(g, "_update_record", wraps=g._update_record):
                self.episode(g, seed=1)             # 같은 시드, 같은 행동: 같은 결과 = 더 좋지 않다
            self.assertEqual(self.store.records(self.a.id)["clear"], first)
            self.assertEqual(g.last_records, {})

    def test_모델마다_자기_기록을_남긴다(self):
        with self.official_short():
            g = TrainingGround(self.store, [self.a.id, self.b.id], duration=SHORT)
            self.episode(g)
            self.assertEqual(sorted(g.last_records), [self.a.id, self.b.id])
            for m in (self.a, self.b):
                self.assertEqual(self.store.records(m.id)["clear"]["generation"], 1)

    def test_훈련_데이터를_저장하지_않아도_기록은_남는다(self):
        with self.official_short():
            g = TrainingGround(self.store, [self.a.id], duration=SHORT, record=False)
            self.episode(g)
            self.assertIn("clear", self.store.records(self.a.id))
            self.assertEqual(self.store.episodes(self.a.id), [])

    def test_중단한_판은_기록이_되지_않는다(self):
        with self.official_short():
            g = TrainingGround(self.store, [self.a.id], duration=SHORT)
            g.reset(1)
            g.step(np.zeros(ACT_DIM))
            g.abort()
            self.assertEqual(self.store.records(self.a.id), {})

    def test_기록을_못_써도_훈련은_계속된다(self):
        with self.official_short():
            g = TrainingGround(self.store, [self.a.id], duration=SHORT)
            with mock.patch.object(self.store, "update_record", side_effect=OSError("디스크가 가득 찼다")):
                info = self.episode(g)
            self.assertEqual(info["generations"][self.a.id], 1)
            self.assertEqual(g.last_records, {})

    # 진짜 30초 판을 돌리지 않고 결승선 판정만 본다 (공식 조건인 기본 설정의 훈련장)

    def test_결승선을_넘은_시각은_처음_넘은_스텝이다(self):
        g = TrainingGround(self.store, [self.a.id])
        g.reset(3)
        improved = {}
        dist = np.array([0.0, 20.0, 49.9, 50.2, 51.0, 49.0, 30.0], dtype=np.float32)       # 넘었다가 다시 뒤로 갔다
        g._update_record(0, self.a.id, 5, dist, 30.0, False, 0.14, improved)
        r = improved[self.a.id]
        self.assertTrue(r["finished"], "한 번이라도 넘었으면 넘은 것이다 (경기와 같다)")
        self.assertEqual(r["time"], round(4 / 50, 2))
        self.assertEqual((r["distance"], r["generation"], r["weather"]), (30.0, 5, "clear"))

    def test_못_넘으면_마지막_거리로_남는다(self):
        g = TrainingGround(self.store, [self.a.id])
        g.reset(3)
        improved = {}
        g._update_record(0, self.a.id, 1, np.array([0.0, 5.0, 12.5], dtype=np.float32), 12.5, False, 30.0, improved)
        r = improved[self.a.id]
        self.assertEqual((r["finished"], r["time"], r["distance"]), (False, -1.0, 12.5))

    def test_모델_둘의_결승선_판정은_따로다(self):
        g = TrainingGround(self.store, [self.a.id, self.b.id])
        g.reset(3)
        improved = {}
        g._update_record(0, self.a.id, 1, np.array([0.0, 60.0], dtype=np.float32), 60.0, True, 0.04, improved)
        g._update_record(1, self.b.id, 1, np.array([0.0, 10.0], dtype=np.float32), 10.0, False, 0.04, improved)
        self.assertEqual((improved[self.a.id]["finished"], improved[self.b.id]["finished"]), (True, False))


if __name__ == "__main__":
    unittest.main()
