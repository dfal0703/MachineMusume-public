"""jobs.py 단위 테스트. numpy, mujoco, wasmtime 이 있는 환경에서 돈다:

    /opt/machinemusume/worker-venv/bin/python -I -m unittest discover -s server/worker

(의존성이 없는 환경에서는 건너뛴다.) 경기 규칙(실격 기준, 순위, 리플레이 형식)은 sim/ 의 것이고 sim/ 의 시험이 따로 있다.
여기서는 **워커가 책임지는 것**을 확인한다: 요청 검증, 설정 변환, 경기 전체의 벽시계 한도(should_stop), 방 규칙(칸, 개인당 모델 수, 봇)의 전달,
사용자 이름, 한 유닛의 실격이 경기를 망치지 않는 것.
경기 시간은 시험을 빠르게 하려고 2초(100제어 스텝)로 줄여 쓴다.
"""
import os
import signal
import sys
import threading
import time
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    import jobs
    import testbundles as tb
    from sdk import runner
    from sim.replay import Replay
    HAVE_DEPS, WHY = True, ""
except ImportError as e:  # numpy / mujoco / wasmtime 이 없는 환경
    HAVE_DEPS, WHY = False, f"워커 의존성이 없다: {e}"

needs_deps = unittest.skipUnless(HAVE_DEPS, WHY)
SPEC = {"seed": 7, "config": {"duration": 2.0}}


def unit(user, blob):
    return {"user": user, "bundle": blob}


@needs_deps
class ValidateBundleTests(unittest.TestCase):
    def test_정상_번들(self):
        payload, blobs = jobs.validate_bundle(tb.good_bundle(name="좋은모델"))
        self.assertTrue(payload["ok"])
        self.assertEqual(blobs, [])
        rep = payload["report"]
        self.assertEqual((rep["name"], rep["obs_dim"], rep["act_dim"], rep["steps"], rep["violations"]), ("좋은모델", 38, 10, 200, 0))
        self.assertGreater(rep["max_fuel_per_step"], 0)

    def test_신경망_코어_번들(self):
        payload, _ = jobs.validate_bundle(tb.mlp_bundle((32, 32)))
        self.assertTrue(payload["ok"], payload)
        self.assertGreater(payload["report"]["max_fuel_per_step"], 1000)

    def test_무한_루프는_연산량_한도에서_거부(self):
        payload, _ = jobs.validate_bundle(tb.spin_bundle())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["source"], "runner")
        self.assertIn("fuel", payload["error"]["code"])

    def test_트랩과_가짜_zip_은_이유와_함께_거부(self):
        payload, _ = jobs.validate_bundle(tb.trap_bundle())
        self.assertEqual((payload["ok"], payload["error"]["source"]), (False, "runner"))
        payload, _ = jobs.validate_bundle(b"this is not a zip")
        self.assertEqual((payload["ok"], payload["error"]["source"], payload["error"]["code"]), (False, "bundle", "bad_bundle"))

    def test_NaN_은_위반으로_세지만_통과(self):
        payload, _ = jobs.validate_bundle(tb.nan_bundle())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["report"]["violations"], 200)

    def test_경기와_차원이_다르면_거부(self):
        payload, _ = jobs.validate_bundle(tb.wrong_dims_bundle())
        self.assertEqual((payload["ok"], payload["error"]["code"]), (False, "dim_mismatch"))

    def test_등록_기준을_넘는_연산량은_too_heavy_로_거절(self):
        """스텝당 연산량이 1,000,000 을 넘으면 거절하고(경기 중 한도 5,000,000 보다 낮다), 그 이하는 통과한다 (사용자 결정)."""
        from sdk.runner import UPLOAD_MAX_FUEL_PER_STEP
        self.assertEqual(UPLOAD_MAX_FUEL_PER_STEP, 1_000_000)
        light = jobs.validate_bundle(tb.burn_bundle(100_000))[0]
        self.assertTrue(light["ok"])
        self.assertLessEqual(light["report"]["max_fuel_per_step"], UPLOAD_MAX_FUEL_PER_STEP)
        heavy = jobs.validate_bundle(tb.burn_bundle(400_000))[0]  # 경기 중 한도(5,000,000) 안이지만 등록 기준은 넘는다
        self.assertEqual((heavy["ok"], heavy["error"]["source"], heavy["error"]["code"]), (False, "runner", "too_heavy"))
        self.assertIn("1,000,000", heavy["error"]["message"])
        with_cap = jobs.validate_bundle(tb.burn_bundle(400_000), limits=runner.Limits(step_fuel=500_000))[0]  # 한도를 낮추면 먼저 트랩한다
        self.assertEqual(with_cap["error"]["code"], "out_of_fuel")

    def test_보고서에_같은_모델의_지문과_세대가_있다(self):
        from sdk import bundle
        base = tb.good_bundle(0.3, "원본")
        rep = jobs.validate_bundle(base)[0]["report"]
        self.assertEqual((rep["generation"], len(rep["fingerprint"])), (0, 64))
        bumped = jobs.validate_bundle(bundle.bump_generation(base, by=7))[0]["report"]
        self.assertEqual(bumped["generation"], 7)
        self.assertEqual(bumped["fingerprint"], rep["fingerprint"])  # 세대가 올라도 같은 모델이다
        renamed = jobs.validate_bundle(tb.good_bundle(0.3, "다른이름"))[0]["report"]
        self.assertEqual(renamed["fingerprint"], rep["fingerprint"])  # 이름만 달라도 같은 모델이다
        other = jobs.validate_bundle(tb.good_bundle(0.31, "원본"))[0]["report"]
        self.assertNotEqual(other["fingerprint"], rep["fingerprint"])  # 모델이 다르면 지문이 다르다

    def test_경기_종류(self):
        self.assertTrue(jobs.validate_bundle(tb.good_bundle(), sim_name="race")[0]["ok"])
        with self.assertRaises(jobs.JobError) as cm:
            jobs.validate_bundle(tb.good_bundle(), sim_name="nope")
        self.assertEqual(cm.exception.code, "unknown_sim")


@needs_deps
class RunMatchTests(unittest.TestCase):
    def test_정상_경기(self):
        units = [unit("alice", tb.good_bundle()), unit("bob", tb.mlp_bundle((16,), seed=1)), unit("carol", tb.mlp_bundle((16,), seed=2))]
        payload, blobs = jobs.run_match(SPEC, units)
        self.assertTrue(payload["ok"])
        self.assertEqual((payload["kind"], payload["sim"], payload["seed"]), ("match", "race", 7))
        self.assertEqual([u["user"] for u in payload["units"]], ["alice", "bob", "carol"])  # 라인 순서 = 요청 순서
        self.assertEqual([u["lane"] for u in payload["units"]], [0, 1, 2])
        self.assertEqual(sorted(payload["ranking"]), [0, 1, 2])
        self.assertEqual(payload["config"]["duration"], 2.0)
        self.assertAlmostEqual(payload["time_used"], 2.0, places=2)
        self.assertEqual(payload["replay_bytes"], len(blobs[0]))
        self.assertEqual([u["dq"] for u in payload["units"]], ["", "", ""])
        self.assertGreater(payload["units"][0]["max_fuel"], 0)
        replay = Replay.from_bytes(blobs[0])  # sim 의 리플레이 형식이다
        self.assertGreater(replay.n_frames, 1)

    def test_같은_입력은_바이트까지_같은_결과(self):
        units = [unit("a", tb.good_bundle()), unit("b", tb.mlp_bundle((16,), seed=3))]
        p1, b1 = jobs.run_match(SPEC, units)
        p2, b2 = jobs.run_match(SPEC, units)
        self.assertEqual(b1, b2)
        for key in ("units", "ranking", "time_used", "config"):
            self.assertEqual(p1[key], p2[key], key)

    def test_한_유닛의_무한_루프는_그_유닛만_실격이고_경기는_끝까지_간다(self):
        units = [unit("honest", tb.good_bundle()), unit("cheater", tb.spin_bundle()), unit("honest2", tb.mlp_bundle((16,)))]
        payload, blobs = jobs.run_match(SPEC, units)
        u = payload["units"]
        self.assertEqual((u[0]["dq"], u[2]["dq"]), ("", ""))
        self.assertIn("fuel", u[1]["dq"])
        self.assertEqual(payload["ranking"][-1], 1)  # 실격 유닛은 맨 뒤 (sim 의 순위 규칙)
        self.assertAlmostEqual(payload["time_used"], 2.0, places=2)  # 경기는 끝까지 계산됐다

    def test_트랩하는_모델도_그_유닛만_실격(self):
        payload, _ = jobs.run_match(SPEC, [unit("a", tb.good_bundle()), unit("b", tb.trap_bundle())])
        self.assertEqual((payload["units"][0]["dq"], bool(payload["units"][1]["dq"])), ("", True))

    def test_NaN_모델은_실격이_아니라_위반으로_센다(self):
        payload, _ = jobs.run_match(SPEC, [unit("a", tb.nan_bundle())])
        self.assertEqual((payload["units"][0]["dq"], payload["units"][0]["violations"]), ("", 100))

    def test_차원이_다르거나_망가진_번들은_시작할_때_실격(self):
        units = [unit("ok", tb.good_bundle()), unit("dims", tb.wrong_dims_bundle()), unit("junk", b"not a zip")]
        payload, _ = jobs.run_match(SPEC, units)
        u = payload["units"]
        self.assertEqual(u[0]["dq"], "")
        self.assertEqual((u[1]["dq"], u[1]["dq_time"]), ("dim_mismatch", 0.0))
        self.assertEqual((u[2]["dq"], u[2]["dq_time"]), ("bad_bundle", 0.0))

    def test_모두_실격이어도_결과를_낸다(self):
        payload, blobs = jobs.run_match(SPEC, [unit("a", tb.spin_bundle()), unit("b", tb.trap_bundle())])
        self.assertTrue(payload["ok"])
        self.assertTrue(all(u["dq"] for u in payload["units"]))
        self.assertTrue(blobs[0])

    def test_연산량_한도를_낮추면_큰_모델이_실격(self):
        small = runner.Limits(step_fuel=2_000)
        payload, _ = jobs.run_match(SPEC, [unit("big", tb.burn_bundle(5000)), unit("tiny", tb.good_bundle())], limits=small)
        self.assertIn("fuel", payload["units"][0]["dq"])
        self.assertEqual(payload["units"][1]["dq"], "")

    def test_설정이_경기에_반영된다(self):
        spec = {"seed": 1, "replay_hz": 10, "config": {"duration": 1.0, "weather": "rain", "track_length": 50, "obstacle_gap": [5, 9]}}
        payload, blobs = jobs.run_match(spec, [unit("a", tb.good_bundle())])
        cfg = payload["config"]
        self.assertEqual((cfg["duration"], cfg["weather"], cfg["track_length"], tuple(cfg["obstacle_gap"])), (1.0, "rain", 50, (5.0, 9.0)))
        self.assertEqual(Replay.from_bytes(blobs[0]).n_frames, 1 + 10)  # 1초, 10Hz

    def test_사설방은_같은_모델도_여러_번_낼_수_있다(self):
        """사용자 결정(C-32): 서버의 방은 사설방이라 내용이 같은 모델을 여러 번 낼 수 있다(이름이 달라도, 칸만 달라도, 다른 사람이 내도)."""
        a1 = {"user": "a", "slot": 1, "bundle": tb.good_bundle(0.3)}
        same = {"user": "b", "slot": 1, "bundle": tb.good_bundle(0.3, name="이름만 다름")}
        for units in ([a1, same], [a1, {**a1, "slot": 3}]):
            payload, blobs = jobs.run_match({**SPEC, "options": {"models_per_player": 3}}, units)
            self.assertEqual(len(payload["units"]), 2)
            self.assertEqual(len(blobs), 1)
        with self.assertRaises(jobs.JobError) as cm:  # 같은 칸을 두 번 내는 것은 여전히 안 된다
            jobs.run_match({**SPEC, "options": {"models_per_player": 3}}, [a1, a1])
        self.assertEqual(cm.exception.code, "duplicate_entry")

    def test_최대_유닛_수는_허용(self):
        spec = {"seed": 1, "config": {"duration": 1.0}, "options": {"lanes": jobs.MAX_UNITS}}  # 기본 라인 수는 8 이라 올려야 한다
        payload, _ = jobs.run_match(spec, [unit(f"u{i}", tb.good_bundle(0.001 * (i + 1))) for i in range(jobs.MAX_UNITS)])
        self.assertEqual(len(payload["units"]), jobs.MAX_UNITS)


@needs_deps
class WallDeadlineTests(unittest.TestCase):
    """경기 전체의 벽시계 한도는 run_race 의 should_stop 으로 건다 (SIGALRM 을 쓰지 않는다)."""
    long_spec = {"seed": 1, "config": {"duration": 120.0}}  # 정상이면 수 초 이상 걸리는 경기

    def many(self, n=6):
        return [unit(f"u{i}", tb.mlp_bundle((64, 64), seed=i)) for i in range(n)]

    def test_벽시계_한도를_넘으면_결과를_내지_않는다(self):
        with self.assertRaises(jobs.JobError) as cm:
            jobs.run_match(self.long_spec, self.many(), wall_seconds=0.3)
        self.assertEqual(cm.exception.code, "match_timeout")

    def test_마감이_모델_실격으로_둔갑하지_않는다(self):
        # sdk.runner 는 모델 실행 중의 Exception 을 트랩으로 보고 그 유닛을 실격시킨다. 마감이 그렇게 잡히면 경기가 '성공'으로 끝난다.
        # should_stop 은 run_race 가 자기 반복문에서 판단하므로 모델 실행 안을 지나지 않는다.
        for wall in (0.2, 0.35, 0.5, 0.8):
            with self.subTest(wall=wall):
                with self.assertRaises(jobs.JobError) as cm:
                    jobs.run_match(self.long_spec, self.many(), wall_seconds=wall)
                self.assertEqual(cm.exception.code, "match_timeout")

    def test_연산량을_끝까지_쓰는_모델이_있어도_제때_끊는다(self):
        units = [unit("burner", tb.burn_bundle(1_000_000)), *self.many(3)]
        t0 = time.monotonic()
        with self.assertRaises(jobs.JobError) as cm:
            jobs.run_match(self.long_spec, units, wall_seconds=0.5)
        self.assertEqual(cm.exception.code, "match_timeout")
        self.assertLess(time.monotonic() - t0, 10.0)

    def test_신호나_타이머를_건드리지_않는다(self):
        before = signal.getsignal(signal.SIGALRM)
        jobs.run_match(SPEC, [unit("a", tb.good_bundle())], wall_seconds=60)
        with self.assertRaises(jobs.JobError):
            jobs.run_match(self.long_spec, self.many(4), wall_seconds=0.2)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))
        self.assertEqual(signal.getsignal(signal.SIGALRM), before)

    def test_마감이_매번_같은_코드의_오류로_나온다(self):
        # 호출한 쪽이 시각을 직접 정하게 한다: 이미 지난 마감은 첫 확인에서 바로 끊긴다
        with self.assertRaises(jobs.JobError) as cm:
            jobs.run_match(SPEC, [unit("a", tb.good_bundle())], wall_seconds=-1.0)
        self.assertEqual(cm.exception.code, "match_timeout")

    def test_한도_안이면_통과(self):
        payload, _ = jobs.run_match(SPEC, [unit("a", tb.good_bundle())], wall_seconds=60)
        self.assertTrue(payload["ok"])
        self.assertLess(payload["wall_seconds"], 60)

    def test_주_스레드가_아니어도_한도가_걸린다(self):
        # SIGALRM 방식은 주 스레드에서만 됐다. should_stop 은 어느 스레드에서든 같다.
        out = {}

        def work():
            try:
                jobs.run_match(self.long_spec, self.many(), wall_seconds=0.3)
            except jobs.JobError as e:
                out["code"] = e.code

        t = threading.Thread(target=work)
        t.start()
        t.join(60)
        self.assertEqual(out, {"code": "match_timeout"})


@needs_deps
class RoomRulesTests(unittest.TestCase):
    """방 규칙(sim.rules)이 요청의 spec["options"] 와 유닛의 slot 으로 전달된다."""

    def test_봇이_뒤에_붙고_이름과_주인과_칸이_결과에_실린다(self):
        spec = {**SPEC, "options": {"models_per_player": 2, "bots": ["lurcher", "stander"]}}
        units = [{"user": "alice", "slot": 1, "bundle": tb.good_bundle()}, {"user": "alice", "slot": 3, "bundle": tb.good_bundle(0.1)},
                 {"user": "bob", "slot": 2, "bundle": tb.mlp_bundle((16,), seed=1)}]
        payload, blobs = jobs.run_match(spec, units)
        u = payload["units"]
        self.assertEqual([x["lane"] for x in u], [0, 1, 2, 3, 4])
        self.assertEqual([x["user"] for x in u], ["alice", "alice", "bob", "", ""])
        self.assertEqual([x["slot"] for x in u], [1, 3, 2, 0, 0])
        self.assertEqual([x["bot_id"] for x in u], ["", "", "", "lurcher", "stander"])
        self.assertEqual([x["name"] for x in u], ["alice#1", "alice#3", "bob", "쏠림이", "꼿꼿이"])  # 둘 이상 낸 사람은 아이디#칸
        self.assertEqual(payload["options"], {"kind": "private", "models_per_player": 2, "lanes": 8, "bots": ["lurcher", "stander"], "open": False})
        self.assertEqual(sorted(payload["ranking"]), [0, 1, 2, 3, 4])
        self.assertEqual(Replay.from_bytes(blobs[0]).pos_cm.shape[1], 5)  # 리플레이에도 봇이 들어 있다

    def test_봇만_있는_방도_경기가_된다(self):
        payload, blobs = jobs.run_match({**SPEC, "options": {"bots": ["stander", "limp"]}}, [])
        self.assertEqual([x["name"] for x in payload["units"]], ["꼿꼿이", "흐물이"])
        self.assertEqual([x["user"] for x in payload["units"]], ["", ""])

    def test_칸을_안_주면_1번_칸이고_options_를_안_주면_기본_옵션(self):
        payload, _ = jobs.run_match(SPEC, [unit("a", tb.good_bundle())])
        self.assertEqual((payload["units"][0]["slot"], payload["options"]),
                         (1, {"kind": "private", "models_per_player": 1, "lanes": 8, "bots": [], "open": False}))

    def test_같은_입력은_봇이_있어도_바이트까지_같다(self):
        spec = {**SPEC, "options": {"bots": ["lurcher"]}}
        a = jobs.run_match(spec, [unit("a", tb.good_bundle())])
        b = jobs.run_match(spec, [unit("a", tb.good_bundle())])
        self.assertEqual(a[1], b[1])
        self.assertEqual(a[0]["units"], b[0]["units"])

    def check(self, code, options=None, units=None):
        spec = SPEC if options is None else {**SPEC, "options": options}
        with self.assertRaises(jobs.JobError) as cm:
            jobs.run_match(spec, [unit("a", tb.good_bundle())] if units is None else units)
        self.assertEqual(cm.exception.code, code)

    def test_규칙을_어기면_규칙의_코드로_거절한다(self):
        two = [{"user": "a", "slot": 1, "bundle": tb.good_bundle(0.3)}, {"user": "a", "slot": 2, "bundle": tb.good_bundle(0.2)}]
        self.check("too_many_models", units=two)                                        # 기본은 개인당 1개
        self.check("too_many_models", {"models_per_player": 1}, two)
        self.check("duplicate_entry", {"models_per_player": 3}, [two[0], two[0]])
        self.check("bad_slot", units=[{"user": "a", "slot": 4, "bundle": tb.good_bundle()}])
        self.check("bad_slot", units=[{"user": "a", "slot": 0, "bundle": tb.good_bundle()}])
        self.check("unknown_bot", {"bots": ["nobody"]})
        self.check("bad_models_per_player", {"models_per_player": 4})
        self.check("bad_models_per_player", {"models_per_player": True})
        self.check("bad_room_kind", {"kind": "arena"})
        self.check("bad_bots", {"bots": "lurcher"})
        self.check("bad_room_options", "x")
        self.check("empty_lineup", {}, [])
        self.check("too_many_units", {"bots": ["limp"] * 9}, [])                         # 기본 라인 수 8
        self.check("too_many_units", {"lanes": 2, "bots": ["limp"] * 3}, [])
        self.check("too_many_units", {"lanes": 1, "bots": ["limp"]}, [unit("a", tb.good_bundle())])  # 모델 1 + 봇 1 > 라인 1
        self.check("bad_lanes", {"lanes": 0})
        self.check("bad_lanes", {"lanes": 33})
        self.check("bad_open", {"open": 1})
        self.check("training_room_is_personal", {"kind": "training", "open": True})

    def test_라인_수와_열린_방_옵션이_결과에_실린다(self):
        spec = {**SPEC, "options": {"lanes": 3, "open": True, "bots": ["limp"]}}
        payload, _ = jobs.run_match(spec, [unit("a", tb.good_bundle())])
        self.assertEqual(payload["options"], {"kind": "private", "models_per_player": 1, "lanes": 3, "bots": ["limp"], "open": True})

    def test_칸은_정수여야_한다(self):
        for bad in ("1", 1.0, True, None):
            with self.subTest(slot=bad):
                if bad is None:  # None 은 '칸을 안 줌' 과 달라서(키는 있다) 정수가 아니라고 거절한다
                    self.check("bad_request", units=[{"user": "a", "slot": None, "bundle": tb.good_bundle()}])
                else:
                    self.check("bad_request", units=[{"user": "a", "slot": bad, "bundle": tb.good_bundle()}])


@needs_deps
class RequestValidationTests(unittest.TestCase):
    def check(self, code, spec=None, units=None):
        units = [unit("a", tb.good_bundle())] if units is None else units
        with self.assertRaises(jobs.JobError) as cm:
            jobs.run_match(SPEC if spec is None else spec, units)
        self.assertEqual(cm.exception.code, code)

    def test_spec(self):
        self.check("bad_request", spec="x")
        self.check("unknown_sim", spec={**SPEC, "sim": "nope"})
        for seed in (-1, 2 ** 31, 1.5, True, "1", None):
            with self.subTest(seed=seed):
                self.check("bad_request", spec={**SPEC, "seed": seed})
        for hz in (7, 0, "25", True, 25.0, None):
            with self.subTest(replay_hz=hz):
                self.check("bad_request", spec={**SPEC, "replay_hz": hz})

    def test_config(self):
        self.check("bad_request", spec={**SPEC, "config": "x"})
        self.check("bad_request", spec={**SPEC, "config": {"nope": 1}})
        for key, bad in (("duration", float("nan")), ("duration", float("inf")), ("duration", "5"), ("duration", True), ("duration", None),
                         ("track_length", float("-inf")), ("weather", 5), ("obstacle_gap", [1]), ("obstacle_gap", "ab"),
                         ("obstacle_gap", [1, float("nan")]), ("obstacle_height", [1, "2"])):
            with self.subTest(key=key, value=bad):
                self.check("bad_request", spec={**SPEC, "config": {key: bad}})

    def test_sim_이_정한_상한(self):
        self.check("bad_request", spec={**SPEC, "config": {"duration": jobs.MAX_DURATION + 1}})
        self.check("bad_request", spec={**SPEC, "config": {"duration": 0}})
        self.check("bad_request", spec={**SPEC, "config": {"track_length": 1001}})

    def test_units(self):
        self.check("empty_lineup", units=[])  # 사람도 봇도 없는 경기는 방 규칙이 거절한다
        self.check("bad_request", units="x")
        self.check("bad_request", units=[unit("u", tb.good_bundle())] * (jobs.MAX_UNITS + 1))
        for bad in ({"user": "a"}, {"bundle": b"x"}, {"user": 5, "bundle": b"x"}, {"user": "a", "bundle": "text"},
                    {"user": "", "bundle": b"x"}, {"user": "x" * 65, "bundle": b"x"}, {"user": "a\nb", "bundle": b"x"}, "x"):
            with self.subTest(bad=str(bad)[:30]):
                self.check("bad_request", units=[bad])


if __name__ == "__main__":
    unittest.main()
