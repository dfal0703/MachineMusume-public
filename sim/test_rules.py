"""sim/rules.py 단위 테스트: 대표 모델 3개, 훈련장(개인방)과 사설방, 라인 수, 개인당 출전 모델 수(1~3), 봇, 중복 금지, 세대.
실행: python3 -m unittest discover -s sim"""
import json
import os
import sys
import unittest
from functools import lru_cache

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sdk import bundle  # noqa: E402
from sim import ACT_DIM, OBS_DIM, bots, race, rules  # noqa: E402
from sim.arena import ArenaConfig  # noqa: E402
from sim.rules import Entry, RoomOptions, RulesError  # noqa: E402


def nn(seed, generation=None, name=None):
    rng = np.random.default_rng(seed)
    layers = [(rng.standard_normal((16, OBS_DIM)) / np.sqrt(OBS_DIM), np.zeros(16), "tanh"),
              (rng.standard_normal((ACT_DIM, 16)) / np.sqrt(16) * 0.3, np.zeros(ACT_DIM), "tanh")]
    return bundle.pack_mlp(layers, name=name or f"m{seed}", generation=generation)


@lru_cache(maxsize=None)
def model(owner, slot):
    """(주인, 칸)마다 서로 다른 모델 번들 (같은 모델이 필요한 시험은 번들을 직접 넘긴다)."""
    return nn(hash((owner, slot)) % 100000)


def e(owner, slot, blob=None):
    return Entry(owner, slot, model(owner, slot) if blob is None else blob)


class ConstantsTests(unittest.TestCase):
    def test_사용자_결정(self):
        self.assertEqual(rules.MAX_REPRESENTATIVE_MODELS, 3)                # 대표 모델은 3개까지
        self.assertEqual((rules.MODELS_PER_PLAYER_MIN, rules.MODELS_PER_PLAYER_MAX), (1, 3))
        self.assertEqual(rules.ROOM_KINDS, {"private": "사설방", "training": "훈련장"})
        self.assertEqual((rules.LANES_MIN, rules.LANES_MAX), (1, 32))

    def test_유닛_수_한도가_경기_함수의_한도와_같다(self):
        self.assertEqual(rules.MAX_UNITS, rules.LANES_MAX)
        with self.assertRaises(ValueError):
            race.run_race([model("a", 1)] * (rules.MAX_UNITS + 1), seed=1, config=ArenaConfig(duration=0.1))

    def test_칸_번호(self):
        for ok in (1, 2, 3):
            self.assertEqual(rules.check_slot(ok), ok)
        for bad in (0, 4, -1, True, "1", None, 1.0, 2.5):
            with self.subTest(bad=bad), self.assertRaises(RulesError) as cm:
                rules.check_slot(bad)
            self.assertEqual(cm.exception.code, "bad_slot")


class RoomOptionsTests(unittest.TestCase):
    def bad(self, code, **kw):
        with self.assertRaises(RulesError) as cm:
            RoomOptions(**kw)
        self.assertEqual(cm.exception.code, code, cm.exception.message)

    def test_기본값(self):
        o = RoomOptions()
        self.assertEqual((o.kind, o.models_per_player, o.lanes, o.bots, o.open), ("private", 1, rules.DEFAULT_LANES, (), False))
        self.assertEqual(o.kind_label, "사설방")
        self.assertEqual(RoomOptions(kind="training").kind_label, "훈련장")

    def test_방_종류별_성질(self):
        t, p = RoomOptions(kind="training"), RoomOptions(kind="private")
        self.assertEqual((t.is_personal, t.counts_for_training, t.joinable), (True, True, False))     # 개인방, 학습에 반영
        self.assertEqual((p.is_personal, p.counts_for_training, p.joinable), (False, False, False))   # 닫힌 사설방
        self.assertTrue(RoomOptions(kind="private", open=True).joinable)                              # 열린 사설방만 입장 가능

    def test_훈련장은_열_수_없다(self):
        self.bad("training_room_is_personal", kind="training", open=True)
        RoomOptions(kind="training", open=False)
        RoomOptions(kind="private", open=True)

    def test_open은_참거짓만(self):
        for v in (1, 0, "yes", None, []):
            with self.subTest(open=v):
                self.bad("bad_open", open=v)

    def test_라인_수는_1에서_32(self):
        for n in (1, 8, 32):
            self.assertEqual(RoomOptions(lanes=n).lanes, n)
        for n in (0, 33, -1, True, "8", None, 2.5):
            with self.subTest(lanes=n):
                self.bad("bad_lanes", lanes=n)

    def test_개인당_출전_모델_수는_1에서_3(self):
        for n in (1, 2, 3):
            self.assertEqual(RoomOptions(models_per_player=n).models_per_player, n)
        for n in (0, 4, -1, 100, True, "2", None, 2.5):
            with self.subTest(n=n):
                self.bad("bad_models_per_player", models_per_player=n)

    def test_방_종류(self):
        for k in ("private", "training"):
            RoomOptions(kind=k)
        for k in ("public", "", None, 1):
            with self.subTest(kind=k):
                self.bad("bad_room_kind", kind=k)

    def test_봇(self):
        o = RoomOptions(bots=["lurcher", "stander", "lurcher"])            # 리스트도 받고, 같은 봇을 여러 번 넣을 수 있다
        self.assertEqual(o.bots, ("lurcher", "stander", "lurcher"))
        self.bad("unknown_bot", bots=("nope",))
        self.bad("unknown_bot", bots=(3,))
        self.bad("bad_bots", bots="lurcher")                                # 문자열 하나는 목록이 아니다
        self.bad("bad_bots", bots=None)

    def test_봇은_라인_수를_넘을_수_없다(self):
        self.bad("too_many_units", lanes=3, bots=("limp",) * 4)
        self.assertEqual(len(RoomOptions(lanes=3, bots=("limp",) * 3).bots), 3)
        self.assertEqual(len(RoomOptions(lanes=32, bots=("limp",) * 32).bots), 32)

    def test_방_옵션은_만든_뒤_바꿀_수_없다(self):
        """사용자 결정: 방 옵션은 바꿀 수 없다. 다르게 하려면 새 방을 만든다."""
        import dataclasses
        o = RoomOptions(kind="private", models_per_player=2, lanes=4, bots=("limp",), open=True)
        new_values = {"kind": "training", "models_per_player": 3, "lanes": 8, "bots": ("stander",), "open": False}
        self.assertEqual({f.name for f in dataclasses.fields(o)}, set(new_values))        # 옵션이 늘면 이 시험도 늘려야 한다
        for name, value in new_values.items():
            with self.subTest(field=name), self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(o, name, value)
        self.assertEqual(o, RoomOptions(kind="private", models_per_player=2, lanes=4, bots=("limp",), open=True))
        self.assertIsInstance(o.bots, tuple)                                               # 봇 목록도 제자리에서 바뀌지 않는다
        # 다른 옵션의 방은 새로 만든다
        again = dataclasses.replace(o, models_per_player=3)
        self.assertEqual((o.models_per_player, again.models_per_player), (2, 3))

    def test_dict_왕복(self):
        o = RoomOptions(kind="private", models_per_player=3, lanes=12, bots=("folder", "limp"), open=True)
        d = json.loads(json.dumps(o.to_dict()))
        self.assertEqual(d, {"kind": "private", "models_per_player": 3, "lanes": 12, "bots": ["folder", "limp"], "open": True})
        self.assertEqual(RoomOptions.from_dict(d), o)

    def test_from_dict는_모르는_키를_무시하고_없는_키는_기본값(self):
        o = RoomOptions.from_dict({"models_per_player": 2, "future_option": True})
        self.assertEqual((o.kind, o.models_per_player, o.lanes, o.open), ("private", 2, rules.DEFAULT_LANES, False))
        self.assertEqual(RoomOptions.from_dict({}), RoomOptions())

    def test_from_dict의_이상한_값은_거부(self):
        for bad in ([], None, "x", 3):
            with self.subTest(bad=bad), self.assertRaises(RulesError):
                RoomOptions.from_dict(bad)
        for d in ({"models_per_player": "3"}, {"lanes": "8"}, {"open": "true"}, {"kind": "training", "open": True}):
            with self.subTest(d=d), self.assertRaises(RulesError):
                RoomOptions.from_dict(d)


class LineupTests(unittest.TestCase):
    def lineup(self, per, entries, bots_=(), kind="private", lanes=32, open_=False):
        return rules.build_lineup(RoomOptions(kind=kind, models_per_player=per, lanes=lanes, bots=bots_, open=open_), entries)

    def code(self, per, entries, bots_=(), kind="private", lanes=32):
        with self.assertRaises(RulesError) as cm:
            self.lineup(per, entries, bots_, kind, lanes)
        return cm.exception.code

    # ----- 개인당 출전 모델 수 -----

    def test_한_명_한_모델(self):
        lane = self.lineup(1, [e("alice", 2)]).lanes[0]
        self.assertEqual((lane.lane, lane.label, lane.owner, lane.slot, lane.bot_id, lane.is_bot), (0, "alice", "alice", 2, "", False))

    def test_개인당_1개_제한이면_두_번째는_거부(self):
        self.assertEqual(self.code(1, [e("alice", 1), e("alice", 2)]), "too_many_models")

    def test_개인당_2개_제한(self):
        ln = self.lineup(2, [e("alice", 1), e("alice", 3)])
        self.assertEqual([x.label for x in ln.lanes], ["alice#1", "alice#3"])       # 둘 이상 내면 칸 번호를 붙인다
        self.assertEqual(self.code(2, [e("alice", 1), e("alice", 2), e("alice", 3)]), "too_many_models")

    def test_개인당_3개_제한은_세_칸_모두_낼_수_있다(self):
        self.assertEqual(len(self.lineup(3, [e("alice", 1), e("alice", 2), e("alice", 3)]).lanes), 3)

    def test_제한은_사람마다_따로_센다(self):
        ln = self.lineup(2, [e("alice", 1), e("bob", 1), e("alice", 2), e("bob", 3)])
        self.assertEqual([x.owner for x in ln.lanes], ["alice", "bob", "alice", "bob"])
        self.assertEqual([x.lane for x in ln.lanes], [0, 1, 2, 3])
        self.assertEqual(self.code(2, [e("alice", 1), e("bob", 1), e("alice", 2), e("alice", 3)]), "too_many_models")

    def test_오류_메시지에_제한과_방_종류가_있다(self):
        with self.assertRaises(RulesError) as cm:
            self.lineup(2, [e("alice", 1), e("alice", 2), e("alice", 3)], kind="training")
        self.assertIn("2개까지", cm.exception.message)
        self.assertIn("훈련장", cm.exception.message)
        self.assertIn("alice", cm.exception.message)

    def test_훈련장과_사설방에_같은_개인당_제한이_적용된다(self):
        for kind in ("private", "training"):
            with self.subTest(kind=kind):
                self.lineup(2, [e("alice", 1), e("alice", 2)], kind=kind)
                self.assertEqual(self.code(1, [e("alice", 1), e("alice", 2)], kind=kind), "too_many_models")

    # ----- 훈련장은 개인방, 사설방은 여럿 -----

    def test_훈련장은_한_사람의_모델만_낼_수_있다(self):
        self.lineup(3, [e("alice", 1), e("alice", 2)], kind="training")             # 한 사람이 여러 모델: 가능
        self.assertEqual(self.code(2, [e("alice", 1), e("bob", 1)], kind="training"), "training_room_is_personal")

    def test_사설방은_여러_사람이_낼_수_있다(self):
        ln = self.lineup(1, [e("alice", 1), e("bob", 1), e("carol", 2)], kind="private", open_=True)
        self.assertEqual([x.owner for x in ln.lanes], ["alice", "bob", "carol"])

    def test_훈련장_오류_메시지는_개인방이라고_알려_준다(self):
        with self.assertRaises(RulesError) as cm:
            self.lineup(1, [e("alice", 1), e("bob", 1)], kind="training")
        self.assertIn("개인방", cm.exception.message)

    # ----- 같은 모델 중복 출전: 사설방은 허용, 훈련장은 한 번만 -----

    def test_같은_칸을_두_번_낼_수_없다(self):
        self.assertEqual(self.code(3, [e("alice", 1), e("alice", 1)]), "duplicate_entry")
        self.assertEqual(self.code(3, [e("alice", 1), e("alice", 1)], kind="training"), "duplicate_entry")

    def test_다른_사람의_같은_칸_번호는_괜찮다(self):
        self.lineup(1, [e("alice", 1), e("bob", 1)])

    def test_사설방은_내용이_같은_모델을_칸만_바꿔_낼_수_있다(self):
        same = nn(5)
        ln = self.lineup(3, [Entry("alice", 1, same), Entry("alice", 2, same)])
        self.assertEqual([x.label for x in ln.lanes], ["alice#1", "alice#2"])
        self.assertEqual(ln.lanes[0].bundle, ln.lanes[1].bundle)

    def test_사설방은_다른_사람이_낸_같은_모델과_같이_나갈_수_있다(self):
        same = nn(5)
        ln = self.lineup(1, [Entry("alice", 1, same), Entry("bob", 1, same)])
        self.assertEqual([x.owner for x in ln.lanes], ["alice", "bob"])

    def test_사설방은_같은_모델을_개인당_한도까지_낼_수_있고_한도는_그대로다(self):
        same = nn(5)
        self.lineup(3, [Entry("alice", 1, same), Entry("alice", 2, same), Entry("alice", 3, same)])
        self.assertEqual(self.code(2, [Entry("alice", 1, same), Entry("alice", 2, same), Entry("alice", 3, same)]), "too_many_models")

    def test_사설방은_세대나_이름만_다른_같은_모델도_낼_수_있다(self):
        a, b = nn(5, generation=2, name="내모델"), nn(5, generation=9, name="복사본")
        self.assertNotEqual(a, b)
        self.assertEqual(rules.model_fingerprint(a), rules.model_fingerprint(b))   # 모델은 같다 (지문은 여전히 같은 모델을 가른다)
        self.lineup(3, [Entry("alice", 1, a), Entry("alice", 2, b)])

    def test_사설방은_번들로_읽을_수_없는_같은_바이트도_규칙으로는_막지_않는다(self):
        """읽을 수 없는 번들은 경기에서 그 유닛만 실격이 된다(규칙이 막을 일이 아니다)."""
        self.lineup(3, [Entry("alice", 1, b"garbage"), Entry("alice", 2, b"garbage")])

    def test_훈련장은_내용이_같은_모델을_한_번만_낼_수_있다(self):
        same = nn(5)
        self.assertEqual(self.code(3, [Entry("alice", 1, same), Entry("alice", 2, same)], kind="training"), "duplicate_model")

    def test_훈련장은_세대나_이름만_다른_같은_모델도_중복이다(self):
        a, b = nn(5, generation=2, name="내모델"), nn(5, generation=9, name="복사본")
        self.assertEqual(self.code(3, [Entry("alice", 1, a), Entry("alice", 2, b)], kind="training"), "duplicate_model")

    def test_훈련장은_번들로_읽을_수_없는_같은_바이트도_중복이다(self):
        self.assertEqual(self.code(3, [Entry("alice", 1, b"garbage"), Entry("alice", 2, b"garbage")], kind="training"), "duplicate_model")

    def test_훈련장_오류_메시지에_누구의_어느_칸과_같은지_있다(self):
        same = nn(5)
        with self.assertRaises(RulesError) as cm:
            self.lineup(3, [Entry("alice", 1, same), Entry("alice", 3, same)], kind="training")
        self.assertIn("훈련장", cm.exception.message)
        self.assertIn("1번 칸", cm.exception.message)
        self.assertIn("3번 칸", cm.exception.message)

    def test_모델이_다르면_지문도_다르다(self):
        self.assertNotEqual(rules.model_fingerprint(nn(1)), rules.model_fingerprint(nn(2)))
        self.lineup(3, [Entry("alice", 1, nn(1)), Entry("alice", 2, nn(2)), Entry("alice", 3, nn(3))])

    def test_옵션이_같은_모델을_허용하는지_알려_준다(self):
        self.assertTrue(RoomOptions(kind="private").allows_same_model)
        self.assertFalse(RoomOptions(kind="training").allows_same_model)

    # ----- 라인 수 -----

    def test_출전_유닛은_라인_수를_넘을_수_없다(self):
        self.assertEqual(self.code(1, [e("alice", 1), e("bob", 1)], ("limp", "limp"), lanes=3), "too_many_units")
        self.assertEqual(len(self.lineup(1, [e("alice", 1), e("bob", 1)], ("limp", "limp"), lanes=4).lanes), 4)   # 정확히 가득

    def test_라인이_남아도_된다(self):
        self.assertEqual(len(self.lineup(1, [e("alice", 1)], lanes=8).lanes), 1)        # 라인 8개 중 1개만 쓴다

    def test_라인_수는_개인당_제한과_별개다(self):
        self.assertEqual(self.code(3, [e("alice", 1), e("alice", 2)], lanes=1), "too_many_units")

    def test_전체_유닛_수_한도(self):
        entries = [e(f"user{i}", 1) for i in range(30)]
        self.lineup(1, entries, ("limp", "limp"), lanes=32)                              # 정확히 32
        self.assertEqual(self.code(1, entries, ("limp", "limp", "limp"), lanes=32), "too_many_units")

    # ----- 봇 -----

    def test_봇은_사람_모델_뒤에_온다(self):
        ln = self.lineup(1, [e("alice", 1), e("bob", 2)], ("lurcher", "stander"))
        self.assertEqual([(x.lane, x.label, x.is_bot) for x in ln.lanes],
                         [(0, "alice", False), (1, "bob", False), (2, "쏠림이", True), (3, "꼿꼿이", True)])
        self.assertEqual([x.bot_id for x in ln.lanes[2:]], ["lurcher", "stander"])
        self.assertEqual(ln.lanes[2].bundle, bots.bundle("lurcher"))                  # 봇의 번들 그대로

    def test_같은_봇을_여럿_넣으면_번호가_붙는다(self):
        ln = self.lineup(1, [], ("limp", "stander", "limp", "limp"))
        self.assertEqual([x.label for x in ln.lanes], ["흐물이 1", "꼿꼿이", "흐물이 2", "흐물이 3"])

    def test_같은_봇은_중복_금지의_대상이_아니다(self):
        self.assertEqual(len(self.lineup(1, [], ("limp",) * 5).lanes), 5)

    def test_봇만_있는_방도_된다(self):
        self.assertEqual(len(self.lineup(1, [], ("limp",)).lanes), 1)

    def test_개인당_제한은_봇에는_적용되지_않는다(self):
        self.lineup(1, [e("alice", 1)], ("limp",) * 5)

    def test_훈련장에도_봇을_넣을_수_있다(self):
        ln = self.lineup(1, [e("alice", 1)], ("lurcher", "folder"), kind="training")
        self.assertEqual([x.is_bot for x in ln.lanes], [False, True, True])

    # ----- 입력 검사 -----

    def test_비어_있으면_거부(self):
        self.assertEqual(self.code(1, []), "empty_lineup")

    def test_칸_번호_주인_번들_검사(self):
        self.assertEqual(self.code(1, [Entry("alice", 4, model("alice", 1))]), "bad_slot")
        self.assertEqual(self.code(1, [Entry("alice", 0, model("alice", 1))]), "bad_slot")
        for owner in ("", "x" * 33, None, 3, "줄\n바꿈"):
            with self.subTest(owner=owner):
                self.assertEqual(self.code(1, [Entry(owner, 1, model("alice", 1))]), "bad_owner")
        for blob in (b"", None, "text", 3):
            with self.subTest(blob=blob):
                self.assertEqual(self.code(1, [Entry("alice", 1, blob)]), "bad_bundle")

    def test_요약은_JSON으로_보낼_수_있다(self):
        ln = self.lineup(2, [e("alice", 1), e("alice", 2)], ("lurcher",))
        d = json.loads(json.dumps(ln.to_dict()))
        self.assertEqual([x["label"] for x in d], ["alice#1", "alice#2", "쏠림이"])
        self.assertEqual(d[2]["bot_id"], "lurcher")
        self.assertNotIn("bundle", d[0])                                               # 번들 바이트는 보내지 않는다

    def test_인자_형식(self):
        with self.assertRaises(TypeError):
            rules.build_lineup({"kind": "private"}, [])
        with self.assertRaises(TypeError):
            rules.build_lineup(RoomOptions(), [("alice", 1, model("alice", 1))])


class GenerationCreditsTests(unittest.TestCase):
    """훈련장에서 한 판을 거칠 때마다 모델의 세대가 오른다. 사설방은 학습과 관계없다."""

    def lineup(self, kind, entries, bots_=()):
        return rules.build_lineup(RoomOptions(kind=kind, models_per_player=3, bots=bots_), entries)

    def test_훈련장은_출전한_사람_모델마다_1씩(self):
        ln = self.lineup("training", [e("alice", 1), e("alice", 3)], ("lurcher",))
        self.assertEqual(rules.generation_credits(ln), [{"owner": "alice", "slot": 1, "delta": 1}, {"owner": "alice", "slot": 3, "delta": 1}])

    def test_봇은_세대가_오르지_않는다(self):
        self.assertEqual(rules.generation_credits(self.lineup("training", [], ("lurcher", "stander"))), [])

    def test_사설방은_세대에_반영되지_않는다(self):
        ln = self.lineup("private", [e("alice", 1), e("bob", 2)], ("lurcher",))
        self.assertEqual(rules.generation_credits(ln), [])

    def test_출전하지_않은_칸은_오르지_않는다(self):
        ln = self.lineup("training", [e("alice", 2)])                        # alice 가 3칸을 갖고 있어도 2번 칸만 냈다
        self.assertEqual([c["slot"] for c in rules.generation_credits(ln)], [2])

    def test_번들의_세대를_실제로_올린다(self):
        """규칙이 알려 준 모델에 sdk.bundle.bump_generation 을 적용하면 세대만 오르고 모델은 그대로다."""
        blob = nn(7, generation=4)
        ln = self.lineup("training", [Entry("alice", 1, blob)])
        for c in rules.generation_credits(ln):
            blob = bundle.bump_generation(blob, by=c["delta"])
        self.assertEqual(bundle.read_bundle(blob).manifest["generation"], 5)
        self.assertEqual(rules.model_fingerprint(blob), rules.model_fingerprint(nn(7)))      # 같은 모델이다


class RoomRaceTests(unittest.TestCase):
    SHORT = ArenaConfig(duration=2.0)

    def test_사람_모델과_봇이_한_경기에서_달린다(self):
        options = RoomOptions(kind="private", models_per_player=2, bots=("lurcher", "stander"))
        entries = [Entry("alice", 1, nn(1)), Entry("alice", 3, nn(2)), Entry("bob", 2, nn(3))]
        res = rules.run_room_race(options, entries, seed=3, config=self.SHORT)
        self.assertEqual([u.name for u in res.race.units], ["alice#1", "alice#3", "bob", "쏠림이", "꼿꼿이"])   # 라인 이름으로 바뀐다
        self.assertEqual(sorted(res.race.ranking), [0, 1, 2, 3, 4])
        rows = res.rows()
        self.assertEqual([r["rank"] for r in rows], [1, 2, 3, 4, 5])
        self.assertEqual({(r["owner"], r["slot"]) for r in rows if not r["bot_id"]}, {("alice", 1), ("alice", 3), ("bob", 2)})
        self.assertEqual({r["bot_id"] for r in rows if r["bot_id"]}, {"lurcher", "stander"})
        self.assertTrue(all(r["dq"] == "" for r in rows))

    def test_훈련장_경기는_세대가_오르는_모델을_알려_준다(self):
        options = RoomOptions(kind="training", models_per_player=2, bots=("limp",))
        res = rules.run_room_race(options, [Entry("alice", 1, nn(1)), Entry("alice", 2, nn(2))], seed=3, config=ArenaConfig(duration=1.0))
        self.assertEqual(res.credits(), [{"owner": "alice", "slot": 1, "delta": 1}, {"owner": "alice", "slot": 2, "delta": 1}])
        self.assertEqual(res.to_dict()["generation_credits"], res.credits())

    def test_사설방_경기는_세대가_오르는_모델이_없다(self):
        res = rules.run_room_race(RoomOptions(kind="private", bots=("limp",)), [Entry("alice", 1, nn(1))], seed=3, config=ArenaConfig(duration=1.0))
        self.assertEqual(res.credits(), [])
        self.assertEqual(res.to_dict()["generation_credits"], [])

    def test_요약은_JSON으로_보낼_수_있다(self):
        res = rules.run_room_race(RoomOptions(bots=("limp",), open=True), [Entry("alice", 1, nn(1))], seed=3, config=ArenaConfig(duration=1.0))
        d = json.loads(json.dumps(res.to_dict()))
        self.assertEqual(set(d), {"options", "lanes", "race", "rows", "generation_credits"})
        self.assertEqual(d["options"]["bots"], ["limp"])
        self.assertTrue(d["options"]["open"])
        self.assertEqual(len(d["race"]["units"]), 2)
        self.assertEqual(d["race"]["units"][1]["name"], "흐물이")

    def test_같은_입력은_같은_결과다(self):
        options = RoomOptions(bots=("lurcher", "folder"))
        entries = [Entry("alice", 1, nn(1))]
        a = rules.run_room_race(options, entries, seed=5, config=self.SHORT)
        b = rules.run_room_race(options, entries, seed=5, config=self.SHORT)
        self.assertEqual(a.race.replay, b.race.replay)
        self.assertEqual(a.to_dict(), b.to_dict())

    def test_사설방은_같은_모델_둘이_끝까지_경기를_한다(self):
        same = nn(1)
        res = rules.run_room_race(RoomOptions(kind="private", models_per_player=2),
                                  [Entry("alice", 1, same), Entry("alice", 2, same), Entry("bob", 1, same)], seed=3, config=self.SHORT)
        self.assertEqual([u.name for u in res.race.units], ["alice#1", "alice#2", "bob"])
        self.assertEqual([u.dq for u in res.race.units], ["", "", ""])
        self.assertEqual(sorted(res.race.ranking), [0, 1, 2])

    def test_규칙_위반은_경기를_계산하기_전에_거부한다(self):
        with self.assertRaises(RulesError) as cm:
            rules.run_room_race(RoomOptions(models_per_player=1), [Entry("alice", 1, nn(1)), Entry("alice", 2, nn(2))], seed=1, config=self.SHORT)
        self.assertEqual(cm.exception.code, "too_many_models")
        with self.assertRaises(RulesError) as cm:       # 훈련장에 다른 사람의 모델
            rules.run_room_race(RoomOptions(kind="training"), [Entry("alice", 1, nn(1)), Entry("bob", 1, nn(2))], seed=1, config=self.SHORT)
        self.assertEqual(cm.exception.code, "training_room_is_personal")
        with self.assertRaises(RulesError) as cm:       # 훈련장에 같은 모델
            rules.run_room_race(RoomOptions(kind="training", models_per_player=2), [Entry("alice", 1, nn(1)), Entry("alice", 2, nn(1))], seed=1, config=self.SHORT)
        self.assertEqual(cm.exception.code, "duplicate_model")

    def test_깨진_사용자_번들은_그_유닛만_실격이고_봇은_영향받지_않는다(self):
        res = rules.run_room_race(RoomOptions(bots=("stander",)), [Entry("alice", 1, b"garbage")], seed=1, config=ArenaConfig(duration=2.0))
        self.assertEqual([u.dq for u in res.race.units], ["bad_bundle", ""])
        self.assertEqual(res.rows()[0]["bot_id"], "stander")                            # 봇이 1위, 실격은 맨 뒤
        self.assertEqual(res.rows()[1]["owner"], "alice")

    def test_봇은_사용자_모델과_같은_경로로_실행된다(self):
        """봇 번들을 사용자가 낸 모델로 넣은 경기와, 같은 봇을 봇으로 넣은 경기의 리플레이가 같다 (봇에 특별 취급이 없다)."""
        cfg = ArenaConfig(duration=3.0)
        as_bot = rules.run_room_race(RoomOptions(bots=("lurcher",)), [], seed=2, config=cfg)
        as_user = rules.run_room_race(RoomOptions(), [Entry("someone", 1, bots.bundle("lurcher"))], seed=2, config=cfg)
        self.assertEqual(as_bot.race.replay, as_user.race.replay)

    def test_세대가_달라도_경기_결과는_같다(self):
        """세대 표시는 경기에 영향이 없다: 같은 모델의 세대만 다른 두 경기의 리플레이가 같다."""
        cfg = ArenaConfig(duration=2.0)
        a = rules.run_room_race(RoomOptions(), [Entry("alice", 1, nn(9, generation=0))], seed=1, config=cfg)
        b = rules.run_room_race(RoomOptions(), [Entry("alice", 1, nn(9, generation=500))], seed=1, config=cfg)
        self.assertEqual(a.race.replay, b.race.replay)


if __name__ == "__main__":
    unittest.main()
