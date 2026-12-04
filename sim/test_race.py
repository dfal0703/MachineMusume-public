"""sim/race.py 단위 테스트. 실행: python3 -m unittest discover -s sim"""
import json
import os
import sys
import unittest

import numpy as np
from wasmtime import wat2wasm

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sdk import bundle, runner  # noqa: E402
from sim import ACT_DIM, CONTROL_HZ, OBS_DIM, race, replay, rules  # noqa: E402
from sim.rules import RoomOptions  # noqa: E402
from sim.arena import ArenaConfig, arena_bounds  # noqa: E402


def nn_bundle(seed, name=None, hidden=32, obs_dim=OBS_DIM, act_dim=ACT_DIM):
    rng = np.random.default_rng(seed)
    layers = [(rng.standard_normal((hidden, obs_dim)) / np.sqrt(obs_dim), np.zeros(hidden), "tanh"),
              (rng.standard_normal((act_dim, hidden)) / np.sqrt(hidden) * 0.5, np.zeros(act_dim), "tanh")]
    return bundle.pack_mlp(layers, name=name or f"nn{seed}")


def wat_bundle(step_body, name="wat"):
    wat = f'''(module (memory (export "memory") 2)
      (func (export "abi_version") (result i32) (i32.const 1))
      (func (export "obs_dim") (result i32) (i32.const {OBS_DIM}))
      (func (export "act_dim") (result i32) (i32.const {ACT_DIM}))
      (func (export "obs_ptr") (result i32) (i32.const 1024))
      (func (export "act_ptr") (result i32) (i32.const 2048))
      (func (export "init") (param i32) (result i32) (i32.const 0))
      (func (export "step") {step_body}))'''
    manifest = {"kind": "wasm", "abi": 1, "interface": 1, "name": name, "obs_dim": OBS_DIM, "act_dim": ACT_DIM}
    return bundle.write_bundle(manifest, wat2wasm(wat))


ZERO = wat_bundle("", "zero")                                  # 항상 토크 0
SPIN = wat_bundle("(loop $l (br $l))", "spin")                 # 무한 루프
NAN = wat_bundle("(f32.store (i32.const 2048) (f32.div (f32.const 0) (f32.const 0)))", "nan")
SHORT = ArenaConfig(duration=2.0)


class RaceShapeTests(unittest.TestCase):
    def test_경기가_끝까지_돌고_결과가_맞는_모양이다(self):
        res = race.run_race([nn_bundle(1), nn_bundle(2), nn_bundle(3)], seed=5, config=SHORT)
        self.assertEqual(len(res.units), 3)
        self.assertEqual(sorted(res.ranking), [0, 1, 2])
        self.assertEqual([u.lane for u in res.units], [0, 1, 2])
        self.assertEqual([u.name for u in res.units], ["nn1", "nn2", "nn3"])
        self.assertAlmostEqual(res.time_used, 2.0)
        for u in res.units:
            self.assertEqual((u.dq, u.dq_time, u.finished, u.finish_time), ("", -1.0, False, -1.0))
            self.assertGreater(u.max_fuel, 0)
            self.assertTrue(np.isfinite(u.distance))

    def test_리플레이를_읽을_수_있다(self):
        res = race.run_race([nn_bundle(1), nn_bundle(2)], seed=5, config=SHORT, replay_hz=25)
        r = replay.Replay.from_bytes(res.replay)
        self.assertEqual((r.hz, r.n_frames), (25, 1 + 2 * 25))      # 처음 장면 + 2초 x 25Hz
        self.assertEqual(r.positions.shape[1:3], (2, 9))
        np.testing.assert_allclose(r.positions[0, :, 0, 2], 0.845, atol=0.01)   # 처음에는 서 있다(몸통 높이)

    def test_replay_hz에_따라_프레임_수가_달라진다(self):
        for hz in (50, 25, 10, 5):
            res = race.run_race([ZERO], seed=1, config=ArenaConfig(duration=1.0), replay_hz=hz)
            self.assertEqual(replay.Replay.from_bytes(res.replay).n_frames, 1 + hz, hz)
        with self.assertRaises(ValueError):
            race.run_race([ZERO], seed=1, config=SHORT, replay_hz=30)

    def test_인자_검사(self):
        with self.assertRaises(ValueError):
            race.run_race([], seed=1, config=SHORT)
        with self.assertRaises(ValueError):
            race.run_race([ZERO] * 33, seed=1, config=SHORT)
        with self.assertRaises(ValueError):
            race.run_race([ZERO], seed=1, config=ArenaConfig(duration=0.0))

    def test_경기_설정의_상한(self):
        """서버가 사용자 요청으로 설정을 만들어도 서버를 오래 묶지 못해야 한다. (모델을 읽기 전에 거부한다)"""
        for bad in (ArenaConfig(duration=race.MAX_DURATION + 1), ArenaConfig(duration=float("inf")), ArenaConfig(duration=float("nan")),
                    ArenaConfig(track_length=race.MAX_TRACK_LENGTH + 1), ArenaConfig(track_length=float("inf"))):
            with self.subTest(config=bad), self.assertRaises(ValueError):
                race.run_race([ZERO], seed=1, config=bad)
        # 상한 자체는 허용된다 (실제로 돌리지는 않고, 검사만 통과하는지 본다)
        race.run_race([ZERO], seed=1, config=ArenaConfig(duration=0.02, track_length=race.MAX_TRACK_LENGTH))

    def test_요약은_JSON으로_보낼_수_있다(self):
        res = race.run_race([nn_bundle(1), ZERO], seed=5, config=ArenaConfig(duration=1.0))
        d = res.to_dict()
        self.assertNotIn("replay", d)
        back = json.loads(json.dumps(d))
        self.assertEqual(back["ranking"], res.ranking)
        self.assertEqual(back["units"][1]["name"], "zero")

    def test_토크_0인_모델은_쓰러진다(self):
        res = race.run_race([ZERO], seed=1, config=ArenaConfig(duration=3.0))
        self.assertLess(abs(res.units[0].distance), 1.0)
        self.assertEqual(res.units[0].dq, "")      # 아무것도 안 하는 것은 실격이 아니다


class CancelTests(unittest.TestCase):
    """서버 워커의 벽시계 마감을 위한 취소 수단 (should_stop)."""

    def test_거짓이면_평소와_같은_결과다(self):
        bundles = [nn_bundle(1), nn_bundle(2)]
        plain = race.run_race(bundles, seed=4, config=SHORT)
        calls = []
        with_hook = race.run_race(bundles, seed=4, config=SHORT, should_stop=lambda: calls.append(1) or False)
        self.assertEqual(plain.replay, with_hook.replay)
        self.assertEqual(plain.to_dict(), with_hook.to_dict())
        self.assertEqual(len(calls), int(SHORT.duration * CONTROL_HZ))         # 제어 스텝마다 한 번

    def test_처음부터_참이면_바로_중단된다(self):
        with self.assertRaises(race.RaceCancelled) as cm:
            race.run_race([ZERO], seed=1, config=SHORT, should_stop=lambda: True)
        self.assertEqual(cm.exception.time, 0.0)

    def test_n번째_호출에서_참이면_그_시점의_경기_시간에서_중단된다(self):
        n = {"calls": 0}

        def stop():
            n["calls"] += 1
            return n["calls"] >= 26

        with self.assertRaises(race.RaceCancelled) as cm:
            race.run_race([ZERO], seed=1, config=ArenaConfig(duration=10.0), should_stop=stop)
        self.assertEqual(n["calls"], 26)
        self.assertAlmostEqual(cm.exception.time, 25 / CONTROL_HZ)            # 25스텝을 돌린 뒤(0.5초)

    def test_취소는_모델의_실격으로_둔갑하지_않는다(self):
        """연산량을 다 쓰는 모델이 있어도, 취소는 RaceCancelled 로 나오고 결과(실격 포함)는 만들어지지 않는다."""
        with self.assertRaises(race.RaceCancelled):
            race.run_race([SPIN, nn_bundle(1)], seed=1, config=SHORT, should_stop=lambda: True)

    def test_should_stop이_올린_예외는_그대로_나간다(self):
        class Boom(Exception):
            pass

        def stop():
            raise Boom("마감")

        with self.assertRaises(Boom):
            race.run_race([ZERO], seed=1, config=SHORT, should_stop=stop)

    def test_함수가_아니면_거부(self):
        with self.assertRaises(TypeError):
            race.run_race([ZERO], seed=1, config=SHORT, should_stop=True)

    def test_벽시계_마감으로_쓰면_제때_중단된다(self):
        import time
        bundles = [nn_bundle(s, hidden=64) for s in range(10)]
        t0 = time.monotonic()
        deadline = t0 + 0.3
        with self.assertRaises(race.RaceCancelled) as cm:
            race.run_race(bundles, seed=1, config=ArenaConfig(duration=30.0), should_stop=lambda: time.monotonic() > deadline)
        elapsed = time.monotonic() - t0
        # 마감(0.3초) 뒤 한 제어 스텝 안에 멈춘다. 전체 경기는 이 PC 에서 약 4.5초 걸린다. 한도는 부하가 걸린 환경에서 흔들리지 않게 넉넉히 둔다
        # (모델 준비 시간과 느린 PC 를 감안해도, 끝까지 계산하는 것과는 구별된다: 아래의 경기 시간이 30초에 한참 못 미친다)
        self.assertLess(elapsed, 5.0)
        self.assertLess(cm.exception.time, 20.0)          # 30초짜리 경기가 20초에도 못 간 시점에 멈췄다

    def test_방_경기에서도_쓸_수_있다(self):
        with self.assertRaises(race.RaceCancelled):
            rules.run_room_race(RoomOptions(bots=("limp",)), [], seed=1, config=SHORT, should_stop=lambda: True)
        res = rules.run_room_race(RoomOptions(bots=("limp",)), [], seed=1, config=ArenaConfig(duration=0.5), should_stop=lambda: False)
        self.assertEqual(len(res.race.units), 1)


class ArenaBoundsTests(unittest.TestCase):
    def test_경기_내내_모든_몸체가_경기장_안에_있다(self):
        cfg = ArenaConfig(duration=8.0)
        res = race.run_race([nn_bundle(s) for s in range(4)], seed=2, config=cfg)
        x0, x1, y0, y1 = arena_bounds(4, cfg)
        p = replay.Replay.from_bytes(res.replay).positions           # 모든 프레임, 유닛, 몸체의 위치 (m)
        eps = 0.05                                                   # 리플레이 양자화(1cm)와 접촉 침투를 감안한 여유
        self.assertGreaterEqual(float(p[..., 0].min()), x0 - eps)
        self.assertLessEqual(float(p[..., 0].max()), x1 + eps)
        self.assertGreaterEqual(float(p[..., 1].min()), y0 - eps)
        self.assertLessEqual(float(p[..., 1].max()), y1 + eps)


class DeterminismTests(unittest.TestCase):
    def test_같은_입력은_리플레이_바이트까지_같다(self):
        bundles = [nn_bundle(1), nn_bundle(2), nn_bundle(3)]
        a = race.run_race(bundles, seed=7, config=SHORT)
        b = race.run_race(bundles, seed=7, config=SHORT)
        self.assertEqual(a.replay, b.replay)
        self.assertEqual(a.to_dict(), b.to_dict())

    def test_모델이_다르면_결과가_다르다(self):
        a = race.run_race([nn_bundle(1)], seed=7, config=SHORT)
        b = race.run_race([nn_bundle(2)], seed=7, config=SHORT)
        self.assertNotEqual(a.replay, b.replay)

    def test_날씨가_다르면_결과가_다르다(self):
        bundles = [nn_bundle(1)]
        a = race.run_race(bundles, seed=7, config=ArenaConfig(duration=3.0, weather="clear"))
        b = race.run_race(bundles, seed=7, config=ArenaConfig(duration=3.0, weather="dust"))
        self.assertNotEqual(a.replay, b.replay)


class DisqualificationTests(unittest.TestCase):
    def test_무한_루프는_실격이고_다른_유닛은_전혀_영향받지_않는다(self):
        """실격된 유닛은 토크 0 으로 서 있게 되므로, 같은 자리에 '토크 0 모델'을 넣은 경기와 리플레이가 바이트까지 같아야 한다."""
        good = nn_bundle(1)
        with_spin = race.run_race([good, SPIN], seed=3, config=SHORT)
        with_zero = race.run_race([good, ZERO], seed=3, config=SHORT)
        self.assertEqual(with_spin.replay, with_zero.replay)
        u = with_spin.units[1]
        self.assertEqual(u.dq, "out_of_fuel")
        self.assertEqual(u.dq_time, 0.0)
        self.assertEqual(with_spin.units[0].dq, "")
        self.assertEqual(with_zero.units[1].dq, "")

    def test_경기_중에_오류가_나면_그_시점부터_실격(self):
        # 처음 10스텝은 정상이다가 연산량을 다 쓰는 모델은 만들기 어려우니, 연산량 한도를 낮춰서 같은 효과를 낸다.
        res = race.run_race([nn_bundle(1, hidden=64)], seed=3, config=SHORT, limits=runner.Limits(step_fuel=5000))
        u = res.units[0]
        self.assertEqual(u.dq, "out_of_fuel")
        self.assertEqual(u.dq_time, 0.0)   # 첫 스텝에서 바로 한도를 넘는다

    def test_차원이_다르면_실격(self):
        res = race.run_race([nn_bundle(1, obs_dim=29, act_dim=8), nn_bundle(2)], seed=3, config=SHORT)
        self.assertEqual(res.units[0].dq, "dim_mismatch")
        self.assertEqual(res.units[1].dq, "")
        self.assertEqual(res.ranking, [1, 0])           # 실격은 맨 뒤

    def test_깨진_번들은_실격(self):
        res = race.run_race([b"garbage", b"", nn_bundle(1)], seed=3, config=SHORT)
        self.assertEqual([u.dq for u in res.units], ["bad_bundle", "bad_bundle", ""])
        self.assertEqual(res.ranking[0], 2)

    def test_지원하지_않는_interface는_실격(self):
        manifest = {"kind": "wasm", "abi": 1, "interface": 1, "name": "old", "obs_dim": OBS_DIM, "act_dim": ACT_DIM}
        blob = bundle.write_bundle(manifest, wat2wasm('(module (memory (export "memory") 1))'))   # 내보내기가 없는 모듈
        res = race.run_race([blob], seed=3, config=SHORT)
        self.assertEqual(res.units[0].dq, "missing_export")

    def test_모두_실격이면_바로_끝난다(self):
        res = race.run_race([b"x", SPIN], seed=3, config=ArenaConfig(duration=30.0))
        self.assertLessEqual(res.time_used, 0.04)
        self.assertEqual(sorted(res.ranking), [0, 1])

    def test_NaN을_내도_실격은_아니고_위반으로_센다(self):
        res = race.run_race([NAN], seed=3, config=ArenaConfig(duration=1.0))
        u = res.units[0]
        self.assertEqual(u.dq, "")
        self.assertEqual(u.violations, CONTROL_HZ)      # 1초 = 50스텝 모두 NaN


class RankingTests(unittest.TestCase):
    def unit(self, lane, distance=0.0, finished=False, finish_time=-1.0, dq=""):
        return race.UnitResult(lane=lane, name="", distance=distance, finished=finished, finish_time=finish_time, dq=dq,
                               dq_message="", dq_time=0.0 if dq else -1.0, violations=0, max_fuel=0)

    def test_결승선을_넘은_유닛이_먼저이고_빠른_순(self):
        units = [self.unit(0, 50.0), self.unit(1, 100.0, True, 20.0), self.unit(2, 100.0, True, 15.0)]
        self.assertEqual(race.rank(units), [2, 1, 0])

    def test_못_넘었으면_멀리_간_순(self):
        units = [self.unit(0, 10.0), self.unit(1, 30.0), self.unit(2, 20.0)]
        self.assertEqual(race.rank(units), [1, 2, 0])

    def test_실격은_멀리_갔어도_맨_뒤(self):
        units = [self.unit(0, 5.0), self.unit(1, 99.0, True, 10.0, dq="out_of_fuel"), self.unit(2, 1.0)]
        self.assertEqual(race.rank(units), [0, 2, 1])

    def test_동점이면_라인_번호_순(self):
        units = [self.unit(2, 10.0), self.unit(0, 10.0), self.unit(1, 10.0)]
        self.assertEqual(race.rank(units), [0, 1, 2])


class FinishTests(unittest.TestCase):
    def test_결승선을_넘으면_기록하고_모두_넘으면_끝낸다(self):
        # 결승선을 출발선 뒤(-1m)에 두면 첫 제어 스텝에 모두 통과한다. (0m 로 두면 쓰러지며 살짝 뒤로 밀린 유닛은 0.38초에야 넘는다)
        res = race.run_race([nn_bundle(1), nn_bundle(2)], seed=3, config=ArenaConfig(track_length=-1.0, duration=10.0))
        for u in res.units:
            self.assertTrue(u.finished)
            self.assertAlmostEqual(u.finish_time, 1.0 / CONTROL_HZ)
        self.assertAlmostEqual(res.time_used, 1.0 / CONTROL_HZ)


if __name__ == "__main__":
    unittest.main()
