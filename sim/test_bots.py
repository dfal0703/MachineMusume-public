"""sim/bots 단위 테스트. 실행: python3 -m unittest discover -s sim"""
import json
import os
import sys
import unittest

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sdk import bundle, runner  # noqa: E402
from sim import ACT_DIM, CONTROL_HZ, INTERFACE_VERSION, OBS_DIM, arena, bots  # noqa: E402


def run_alone(bot_id, seconds=8.0, seed=1):
    """봇 하나를 혼자 달리게 한다: (최종 앞으로 간 거리, 엉덩이 높이 배열, 행동 배열, 쓰러졌는가, 위반 수)."""
    a = arena.Arena(1, arena.ArenaConfig(duration=seconds), seed)
    r = runner.load(bots.bundle(bot_id), seed=seed)
    hs, acts = [], []
    for _ in range(int(seconds * CONTROL_HZ)):
        act = r.step(a.observe()[0])
        acts.append(act)
        a.step(act[None, :])
        hs.append(float(a.data.xpos[a._torso[0], 2]))
    return float(a.progress()[0]), np.array(hs), np.array(acts), bool(a.fallen()[0]), r.violations


class RegistryTests(unittest.TestCase):
    def test_봇_목록(self):
        self.assertEqual(bots.ids(), ("lurcher", "stander", "folder", "flailer", "limp"))
        self.assertEqual(len(set(bots.ids())), len(bots.ids()))
        self.assertEqual(len({b.name for b in bots.BOTS}), len(bots.BOTS))          # 이름도 겹치지 않는다
        self.assertEqual([b.name for b in bots.BOTS], ["쏠림이", "꼿꼿이", "숙임이", "허둥이", "흐물이"])

    def test_JSON으로_보낼_수_있다(self):
        listing = bots.list_bots()
        self.assertEqual(json.loads(json.dumps(listing)), listing)
        for row in listing:
            self.assertEqual(set(row), {"id", "name", "description", "origin"})
            self.assertTrue(row["description"])

    def test_없는_봇은_거부(self):
        for bad in ("nope", "", None, 3):
            with self.subTest(bad=bad), self.assertRaises(bots.BotError):
                bots.get(bad)

    def test_번들은_항상_같은_바이트다(self):
        for b in bots.ids():
            self.assertEqual(bots.bundle(b), bots.bundle(b))

    def test_번들은_사용자_모델과_같은_규격이다(self):
        for b in bots.BOTS:
            parsed = bundle.read_bundle(bots.bundle(b.id))
            self.assertEqual(parsed.manifest["name"], b.name)
            self.assertEqual((parsed.manifest["interface"], parsed.manifest["obs_dim"], parsed.manifest["act_dim"]),
                             (INTERFACE_VERSION, OBS_DIM, ACT_DIM))

    def test_샌드박스에서_오류_없이_돈다(self):
        for b in bots.ids():
            with self.subTest(bot=b):
                rep = runner.trial_run(runner.load(bots.bundle(b)), steps=100)
                self.assertEqual(rep.violations, 0)
                self.assertLess(rep.max_fuel_per_step, 100_000)      # 연산량 한도(5,000,000)에 한참 못 미친다


class BehaviorTests(unittest.TestCase):
    """이름과 설명이 실제 행동과 맞는지 (측정한 값에 여유를 두고 정한 기준)."""

    def test_꼿꼿이는_제자리에_곧게_서_있다(self):
        x, h, act, fallen, viol = run_alone("stander")
        self.assertFalse(fallen)
        self.assertGreater(float(h.min()), 0.8)
        self.assertLess(abs(x), 0.1)
        self.assertEqual(viol, 0)

    def test_흐물이는_무너진다(self):
        x, h, act, fallen, _ = run_alone("limp")
        self.assertTrue(fallen)
        self.assertLess(float(h[-1]), 0.3)
        self.assertEqual(float(np.abs(act).max()), 0.0)                  # 토크 0

    def test_쏠림이는_앞으로_나아가며_쓰러진다(self):
        for seed in (1, 2):
            x, h, act, fallen, _ = run_alone("lurcher", seed=seed)
            self.assertGreater(x, 1.5, seed)                              # 측정 3.2~5.2m
            self.assertTrue(fallen)

    def test_숙임이는_엉덩이를_높이_유지한_채_숙인다(self):
        x, h, act, fallen, _ = run_alone("folder")
        self.assertGreater(float((h > 0.55).mean()), 0.9)                 # 측정: 거의 내내 0.6m 이상
        last = float(np.median(h[-CONTROL_HZ:]))                          # 마지막 1초: 곧게 선 높이(0.84)가 아니라 숙인 높이(약 0.6)
        self.assertGreater(last, 0.55)
        self.assertLess(last, 0.7)
        self.assertTrue(fallen)                                           # 몸통이 뒤집힌 자세라 쓰러짐으로 판정된다

    def test_허둥이는_관절을_움직이지만_걷지_못한다(self):
        x, h, act, fallen, _ = run_alone("flailer")
        self.assertGreater(float(np.abs(act).max()), 0.2)
        self.assertGreater(float(act.std()), 0.1)
        self.assertLess(abs(x), 2.0)
        self.assertTrue(fallen)

    def test_같은_입력은_같은_결과다(self):
        a = run_alone("lurcher", seconds=3.0)
        b = run_alone("lurcher", seconds=3.0)
        self.assertEqual((a[0], a[1].tobytes(), a[2].tobytes()), (b[0], b[1].tobytes(), b[2].tobytes()))


if __name__ == "__main__":
    unittest.main()
