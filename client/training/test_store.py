"""client/training/store.py 단위 테스트. 실행: python -m unittest discover -s client/training -t .
numpy, wasmtime, mujoco 가 없으면 건너뛴다."""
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
    from sdk import bundle, runner
    from sim import ACT_DIM, OBS_DIM
    from client.training import store as store_mod
    from client.training.store import ModelStore, StoreError


def mlp(seed, obs=OBS_DIM if HAVE else 38, act=ACT_DIM if HAVE else 10, hidden=8, generation=None, name=None):
    """작은 MLP 번들. seed 가 다르면 다른 모델이다."""
    rng = np.random.default_rng(seed)
    layers = [(rng.standard_normal((hidden, obs)) * 0.1, np.zeros(hidden), "tanh"), (rng.standard_normal((act, hidden)) * 0.1, np.zeros(act), "tanh")]
    return bundle.pack_mlp(layers, name=name or f"mlp{seed}", generation=generation)


def mlp2(seed, h):
    """은닉층 두 개짜리(연산량을 키우려고)."""
    rng = np.random.default_rng(seed)
    layers = [(rng.standard_normal((h, OBS_DIM)) * 0.1, np.zeros(h), "tanh"), (rng.standard_normal((h, h)) * 0.1, np.zeros(h), "tanh"),
              (rng.standard_normal((ACT_DIM, h)) * 0.1, np.zeros(ACT_DIM), "tanh")]
    return bundle.pack_mlp(layers, name=f"big{h}")


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "models")
        self.store = ModelStore(self.root)

    def code(self, fn, *a, **kw):
        with self.assertRaises(StoreError) as cm:
            fn(*a, **kw)
        return cm.exception.code

    def manifest_generation(self, model_id):
        return bundle.generation_of(bundle.read_bundle(self.store.bundle(model_id)).manifest)


class ModelTests(StoreTestCase):
    def test_처음에는_비어_있다(self):
        self.assertEqual(self.store.models(), [])
        self.assertFalse(os.path.exists(self.root), "읽기만 해서는 폴더를 만들지 않는다")

    def test_번들_없는_모델을_만든다(self):
        m = self.store.create("  내 모델  ")
        self.assertEqual((m.id, m.name, m.generation, m.has_bundle), ("m1", "내 모델", 0, False))
        self.assertTrue(m.created <= m.updated)
        self.assertEqual(self.store.get("m1"), m)
        self.assertEqual(self.code(self.store.bundle, "m1"), "no_bundle")

    def test_번호는_차례로_붙고_목록은_번호순이다(self):
        ids = [self.store.create(f"모델{i}").id for i in range(1, 12)]
        self.assertEqual(ids, [f"m{i}" for i in range(1, 12)])
        self.assertEqual([m.id for m in self.store.models()], ids)          # m10, m11 이 m2 앞에 오지 않는다

    def test_지워도_번호를_다시_쓰지_않는다는_보장은_없지만_겹치지는_않는다(self):
        a, b = self.store.create("a"), self.store.create("b")
        self.store.delete(a.id)
        c = self.store.create("c")
        self.assertNotIn(c.id, (b.id,))
        self.assertEqual(sorted(m.id for m in self.store.models()), sorted([b.id, c.id]))

    def test_다른_저장소_객체가_같은_폴더를_봐도_번호가_겹치지_않는다(self):
        a, b = ModelStore(self.root), ModelStore(self.root)
        ids = [a.create("x").id, b.create("y").id, a.create("z").id]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(len(ModelStore(self.root).models()), 3)

    def test_번들과_함께_만들면_세대는_번들의_값이다(self):
        m = self.store.create("모델", bundle=mlp(1, generation=7))
        self.assertEqual((m.generation, m.has_bundle), (7, True))
        self.assertEqual(bundle.generation_of(bundle.read_bundle(self.store.bundle(m.id)).manifest), 7)

    def test_이상한_번들은_거부(self):
        self.assertEqual(self.code(self.store.create, "x", bundle=b"not a bundle"), "bad_bundle")
        self.assertEqual(self.code(self.store.create, "x", bundle="text"), "bad_bundle")
        self.assertEqual(self.store.models(), [], "실패하면 흔적이 남지 않는다")
        self.assertEqual(os.listdir(self.root) if os.path.exists(self.root) else [], [])

    def test_이름_규칙(self):
        for bad in ("", "   ", "x" * 65, "줄\n바꿈", "탭\t이름", "\x00", None, 5):
            with self.subTest(name=bad):
                self.assertEqual(self.code(self.store.create, bad), "bad_name")
        self.store.create("x" * 64)
        self.assertEqual(self.store.create("앞뒤 공백\t\n").name, "앞뒤 공백")        # 앞뒤의 공백 문자는 지워 준다

    def test_번들을_가져오면_번들_안의_이름을_쓴다(self):
        m = self.store.import_bundle(mlp(2, name="번들이름"))
        self.assertEqual(m.name, "번들이름")
        self.assertEqual(self.store.import_bundle(mlp(3), name="내가 정한 이름").name, "내가 정한 이름")

    def test_이름_바꾸기(self):
        m = self.store.create("a")
        r = self.store.rename(m.id, " 새 이름 ")
        self.assertEqual((r.name, r.generation), ("새 이름", 0))
        self.assertEqual(self.code(self.store.rename, m.id, ""), "bad_name")
        self.assertEqual(self.code(self.store.rename, "m99", "x"), "no_such_model")

    def test_모델_번호가_이상하면_경로를_벗어나지_못한다(self):
        self.store.create("a")
        for bad in ("../a", "m0", "x1", "m", "M1", "m1/../m1", "m01", None, 1, "", "m1\n", "..\\..", "m9999999"):
            with self.subTest(id=bad):
                self.assertEqual(self.code(self.store.get, bad), "no_such_model")
                self.assertEqual(self.code(self.store.delete, bad), "no_such_model")
                self.assertEqual(self.code(self.store.bundle, bad), "no_such_model")

    def test_다시_열어도_그대로다(self):
        m = self.store.create("a", bundle=mlp(1))
        self.store.bump_generation(m.id, by=3)
        again = ModelStore(self.root).get(m.id)
        self.assertEqual((again.name, again.generation, again.has_bundle), ("a", 3, True))

    def test_읽을_수_없는_모델은_목록에서_건너뛴다(self):
        self.store.create("a")
        self.store.create("b")
        with open(os.path.join(self.root, "m1", "meta.json"), "w") as f:
            f.write("{ broken")
        self.assertEqual([m.id for m in self.store.models()], ["m2"])
        self.assertEqual(self.code(self.store.get, "m1"), "corrupt_model")
        self.assertEqual(self.store.create("c").id, "m3", "깨진 모델의 번호도 다시 쓰지 않는다")

    def test_meta_의_값이_이상하면_깨진_것으로_본다(self):
        self.store.create("a")
        path = os.path.join(self.root, "m1", "meta.json")
        for bad in ({"id": "m2", "name": "a", "generation": 0, "created": 1, "updated": 1},
                    {"id": "m1", "name": "a", "generation": -1, "created": 1, "updated": 1},
                    {"id": "m1", "name": "a", "generation": True, "created": 1, "updated": 1},
                    {"id": "m1", "name": "a", "generation": 0},
                    []):
            with self.subTest(meta=bad):
                with open(path, "w") as f:
                    json.dump(bad, f)
                self.assertEqual(self.code(self.store.get, "m1"), "corrupt_model")

    def test_모델_수_상한(self):
        with mock.patch.object(store_mod, "MAX_MODELS", 3):
            for i in range(3):
                self.store.create(f"m{i}")
            self.assertEqual(self.code(self.store.create, "넘침"), "too_many_models")

    def test_저장하고_나면_임시_파일이_남지_않는다(self):
        m = self.store.create("a", bundle=mlp(1))
        self.store.bump_generation(m.id)
        self.store.rename(m.id, "b")
        self.store.assign_slot(1, m.id)
        leftovers = [n for _, _, files in os.walk(self.root) for n in files if n.startswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_삭제하면_폴더와_칸이_정리된다(self):
        m = self.store.create("a", bundle=mlp(1))
        self.store.assign_slot(2, m.id)
        self.store.record_episode(m.id, 1, np.zeros((2, OBS_DIM)), np.zeros((2, ACT_DIM)), np.zeros(2))
        self.store.delete(m.id)
        self.assertFalse(os.path.exists(os.path.join(self.root, m.id)))
        self.assertIsNone(self.store.slots()[2])
        self.assertEqual(self.code(self.store.get, m.id), "no_such_model")
        self.assertEqual(self.code(self.store.delete, m.id), "no_such_model")


class GenerationTests(StoreTestCase):
    def test_번들_없는_모델도_세대가_오른다(self):
        m = self.store.create("a")
        self.assertEqual(self.store.bump_generation(m.id).generation, 1)
        self.assertEqual(self.store.bump_generation(m.id, by=4).generation, 5)
        self.assertEqual(self.store.bump_generation(m.id, by=0).generation, 5)

    def test_번들이_있으면_번들의_세대도_같이_오르고_모델_본체는_그대로다(self):
        blob = mlp(1)
        m = self.store.create("a", bundle=blob)
        self.store.bump_generation(m.id, by=3)
        self.assertEqual(self.manifest_generation(m.id), 3)
        old, new = bundle.read_bundle(blob), bundle.read_bundle(self.store.bundle(m.id))
        self.assertEqual((old.wasm, old.data), (new.wasm, new.data))

    def test_올리는_수가_이상하면_거부(self):
        m = self.store.create("a")
        for bad in (-1, 1.5, "1", None, True):
            with self.subTest(by=bad):
                self.assertEqual(self.code(self.store.bump_generation, m.id, bad), "bad_generation")
        self.assertEqual(self.store.get(m.id).generation, 0)

    def test_상한을_넘으면_거부(self):
        m = self.store.create("a", bundle=mlp(1, generation=bundle.MAX_GENERATION))
        self.assertEqual(self.code(self.store.bump_generation, m.id), "bad_generation")
        self.assertEqual(self.store.get(m.id).generation, bundle.MAX_GENERATION)

    def test_저장_도중에_꺼져서_번들과_meta_가_어긋나도_큰_쪽을_따른다(self):
        """번들을 먼저 쓰고 meta 를 나중에 쓴다. 그 사이에 꺼지면 번들의 세대가 더 크다. 다음에 올릴 때 큰 쪽에서 이어진다."""
        m = self.store.create("a", bundle=mlp(1))
        with open(os.path.join(self.root, m.id, "bundle.mmb"), "wb") as f:
            f.write(bundle.bump_generation(mlp(1), by=9))       # 번들은 9, meta 는 0
        self.assertEqual(self.store.get(m.id).generation, 0)
        self.assertEqual(self.store.bump_generation(m.id).generation, 10)
        self.assertEqual(self.manifest_generation(m.id), 10)

    def test_저장하는_번들의_세대가_더_작으면_저장소의_세대로_올린다(self):
        m = self.store.create("a")
        self.store.bump_generation(m.id, by=5)
        saved = self.store.save_bundle(m.id, mlp(1))                       # 학습 프로그램이 세대를 모르고 포장했다
        self.assertEqual(saved.generation, 5)
        self.assertEqual(self.manifest_generation(m.id), 5)

    def test_저장하는_번들의_세대가_더_크면_그_값을_따른다(self):
        m = self.store.create("a")
        self.store.bump_generation(m.id, by=2)
        self.assertEqual(self.store.save_bundle(m.id, mlp(1, generation=9)).generation, 9)
        self.assertEqual(self.store.get(m.id).generation, 9)

    def test_번들을_저장해도_세대는_줄지_않는다(self):
        m = self.store.create("a", bundle=mlp(1, generation=8))
        self.store.save_bundle(m.id, mlp(2, generation=0))
        self.assertEqual((self.store.get(m.id).generation, self.manifest_generation(m.id)), (8, 8))

    def test_번들을_저장하면_이전_번들을_덮어쓴다(self):
        m = self.store.create("a", bundle=mlp(1))
        new = mlp(2)
        self.store.save_bundle(m.id, new)
        self.assertEqual(bundle.read_bundle(self.store.bundle(m.id)).wasm, bundle.read_bundle(new).wasm)
        self.assertEqual(rules_fp(self.store.bundle(m.id)), rules_fp(new))

    def test_이상한_번들은_저장하지_않고_이전_번들을_지키며_세대도_그대로다(self):
        m = self.store.create("a", bundle=mlp(1))
        before = self.store.bundle(m.id)
        self.assertEqual(self.code(self.store.save_bundle, m.id, b"garbage"), "bad_bundle")
        self.assertEqual(self.store.bundle(m.id), before)
        self.assertEqual(self.code(self.store.save_bundle, "m9", mlp(2)), "no_such_model")


def rules_fp(blob):
    from sim import rules
    return rules.model_fingerprint(blob)


class SlotTests(StoreTestCase):
    def test_처음에는_세_칸이_모두_비어_있다(self):
        self.assertEqual(self.store.slots(), {1: None, 2: None, 3: None})
        self.assertIsNone(self.store.slot_of("m1"))

    def test_칸에_둔다(self):
        a, b = self.store.create("a"), self.store.create("b")
        self.store.assign_slot(1, a.id)
        self.store.assign_slot(3, b.id)
        s = self.store.slots()
        self.assertEqual((s[1].id, s[2], s[3].id), ("m1", None, "m2"))
        self.assertEqual((self.store.slot_of(a.id), self.store.slot_of(b.id)), (1, 3))

    def test_같은_칸에_다시_두면_덮어쓴다(self):
        a, b = self.store.create("a"), self.store.create("b")
        self.store.assign_slot(1, a.id)
        self.store.assign_slot(1, b.id)
        self.assertEqual(self.store.slots()[1].id, b.id)
        self.assertIsNone(self.store.slot_of(a.id))

    def test_같은_모델을_여러_칸에_둘_수_있다(self):
        a = self.store.create("a")
        self.store.assign_slot(1, a.id)
        self.store.assign_slot(2, a.id)
        self.assertEqual(self.store.slots(), {1: self.store.get(a.id), 2: self.store.get(a.id), 3: None})
        self.assertEqual(self.store.slots_of(a.id), [1, 2])
        self.assertEqual(self.store.slot_of(a.id), 1, "여러 칸이면 가장 작은 칸")

    def test_여러_칸에_둔_모델을_지우면_모든_칸이_빈다(self):
        a = self.store.create("a")
        for s in (1, 3):
            self.store.assign_slot(s, a.id)
        self.store.delete(a.id)
        self.assertEqual(self.store.slots(), {1: None, 2: None, 3: None})

    def test_한_칸을_비워도_다른_칸의_같은_모델은_남는다(self):
        a = self.store.create("a")
        self.store.assign_slot(1, a.id)
        self.store.assign_slot(2, a.id)
        self.store.clear_slot(1)
        self.assertEqual(self.store.slots_of(a.id), [2])
        self.assertEqual(self.store.slots_of("m99"), [])

    def test_칸_비우기(self):
        a = self.store.create("a")
        self.store.assign_slot(1, a.id)
        self.store.clear_slot(1)
        self.assertIsNone(self.store.slots()[1])
        self.store.clear_slot(1)                                                # 이미 비어 있어도 된다
        self.assertEqual(self.store.get(a.id).name, "a", "모델은 지워지지 않는다")

    def test_잘못된_칸과_모델(self):
        a = self.store.create("a")
        for bad in (0, 4, -1, True, "1", None, 2.0):
            with self.subTest(slot=bad):
                self.assertEqual(self.code(self.store.assign_slot, bad, a.id), "bad_slot")
                self.assertEqual(self.code(self.store.clear_slot, bad), "bad_slot")
        self.assertEqual(self.code(self.store.assign_slot, 1, "m9"), "no_such_model")
        self.assertEqual(self.store.slots(), {1: None, 2: None, 3: None})

    def test_지워진_모델이_적힌_칸은_빈_칸으로_본다(self):
        a = self.store.create("a")
        self.store.assign_slot(1, a.id)
        import shutil
        shutil.rmtree(os.path.join(self.root, a.id))                            # 사용자가 폴더를 직접 지웠다
        self.assertIsNone(self.store.slots()[1])

    def test_칸_파일이_깨져도_빈_칸이다(self):
        self.store.create("a")
        with open(os.path.join(self.root, "slots.json"), "w") as f:
            f.write("not json")
        self.assertEqual(self.store.slots(), {1: None, 2: None, 3: None})
        self.store.assign_slot(1, "m1")
        self.assertEqual(self.store.slots()[1].id, "m1")

    def test_칸_파일에_이상한_값이_있어도_무시한다(self):
        self.store.create("a")
        with open(os.path.join(self.root, "slots.json"), "w") as f:
            json.dump({"1": "../../etc", "2": 5, "3": "m1", "9": "m1"}, f)
        self.assertEqual({s: (m.id if m else None) for s, m in self.store.slots().items()}, {1: None, 2: None, 3: "m1"})


class UploadPlanTests(StoreTestCase):
    def put(self, slot, blob, name=None):
        m = self.store.create(name or f"모델{slot}", bundle=blob)
        self.store.assign_slot(slot, m.id)
        return m

    def test_칸이_모두_비어_있으면_올릴_것이_없고_문제도_없다(self):
        plan = self.store.prepare_uploads()
        self.assertTrue(plan.ok)
        self.assertEqual((plan.uploads, plan.problems, plan.empty_slots), ((), (), (1, 2, 3)))

    def test_올릴_수_있는_모델을_칸_순서로_묶는다(self):
        a, c = self.put(3, mlp(3), "셋째"), self.put(1, mlp(1), "첫째")
        self.store.bump_generation(a.id, by=4)
        plan = self.store.prepare_uploads()
        self.assertTrue(plan.ok)
        self.assertEqual([(u.slot, u.name, u.generation) for u in plan.uploads], [(1, "첫째", 0), (3, "셋째", 4)])
        self.assertEqual(plan.empty_slots, (2,))
        up = plan.uploads[1]
        self.assertEqual(up.model_id, a.id)
        self.assertEqual(up.bundle, self.store.bundle(a.id))
        self.assertEqual(bundle.generation_of(bundle.read_bundle(up.bundle).manifest), 4, "올라가는 번들에 세대가 적혀 있다")
        self.assertTrue(0 < up.fuel_per_step <= runner.UPLOAD_MAX_FUEL_PER_STEP)
        self.assertEqual(up.warnings, ())

    def test_번들이_없는_모델은_문제다(self):
        m = self.store.create("학습 중")
        self.store.assign_slot(2, m.id)
        plan = self.store.prepare_uploads()
        self.assertFalse(plan.ok)
        self.assertEqual([(p.slot, p.code) for p in plan.problems], [(2, "no_bundle")])
        self.assertIn("2번 칸", plan.problems[0].message)
        self.assertIn("학습 중", plan.problems[0].message)

    def test_등록_기준을_넘는_모델은_문제다(self):
        self.put(1, mlp2(1, 256), "통과")
        self.put(2, mlp2(2, 300), "너무 큼")
        plan = self.store.prepare_uploads()
        self.assertEqual([u.slot for u in plan.uploads], [1], "256×256 은 통과한다")
        self.assertEqual([(p.slot, p.code) for p in plan.problems], [(2, "too_heavy")])
        self.assertIn("1,000,000", plan.problems[0].message)

    def test_이_게임의_모델이_아니면_문제다(self):
        self.put(1, mlp(1, obs=29, act=8), "옛 규격")
        plan = self.store.prepare_uploads()
        self.assertEqual([(p.slot, p.code) for p in plan.problems], [(1, "bad_interface")])
        self.assertIn("29", plan.problems[0].message)
        self.assertIn(str(OBS_DIM), plan.problems[0].message)

    def test_깨진_번들은_문제다(self):
        m = self.store.create("a", bundle=mlp(1))
        self.store.assign_slot(1, m.id)
        with open(os.path.join(self.root, m.id, "bundle.mmb"), "wb") as f:
            f.write(b"corrupted")
        plan = self.store.prepare_uploads()
        self.assertEqual([p.slot for p in plan.problems], [1])
        self.assertFalse(plan.ok)

    def test_내용이_같은_모델이_여러_칸에_있어도_모두_올릴_수_있다(self):
        self.put(1, mlp(5, generation=2), "원본")
        self.put(3, mlp(5, generation=9, name="복사본"), "복사본")        # 세대와 이름이 달라도 같은 모델이다 (사설방은 같은 모델을 여러 번 낼 수 있다)
        plan = self.store.prepare_uploads()
        self.assertTrue(plan.ok)
        self.assertEqual([u.slot for u in plan.uploads], [1, 3])

    def test_같은_모델_하나를_세_칸에_두고_올릴_수_있다(self):
        m = self.store.create("원본", bundle=mlp(5))
        for s in (1, 2, 3):
            self.store.assign_slot(s, m.id)
        plan = self.store.prepare_uploads()
        self.assertTrue(plan.ok)
        self.assertEqual([(u.slot, u.model_id) for u in plan.uploads], [(1, m.id), (2, m.id), (3, m.id)])

    def test_하나가_문제여도_나머지는_올릴_목록에_남는다(self):
        self.put(1, mlp(1))
        self.store.assign_slot(2, self.store.create("빈 모델").id)
        self.put(3, mlp(3))
        plan = self.store.prepare_uploads()
        self.assertFalse(plan.ok)
        self.assertEqual([u.slot for u in plan.uploads], [1, 3])
        self.assertEqual([p.slot for p in plan.problems], [2])

    def test_NaN_행동은_경고이고_막지_않는다(self):
        self.put(1, mlp(1))
        bad = runner.TrialReport(steps=200, max_fuel_per_step=1000, violations=7)
        with mock.patch.object(store_mod._runner, "trial_run", return_value=bad):
            plan = self.store.prepare_uploads()
        self.assertTrue(plan.ok)
        self.assertEqual(len(plan.uploads[0].warnings), 1)
        self.assertIn("7", plan.uploads[0].warnings[0])

    def test_검사해도_저장소는_바뀌지_않는다(self):
        m = self.put(1, mlp(1))
        before = (self.store.get(m.id), self.store.bundle(m.id))
        self.store.prepare_uploads()
        self.assertEqual((self.store.get(m.id), self.store.bundle(m.id)), before)


class EpisodeTests(StoreTestCase):
    def data(self, t=5, seed=0):
        rng = np.random.default_rng(seed)
        return rng.standard_normal((t, OBS_DIM)), rng.uniform(-1, 1, (t, ACT_DIM)), np.cumsum(np.abs(rng.standard_normal(t)))

    def test_저장하고_읽는다(self):
        m = self.store.create("a")
        obs, act, dist = self.data()
        path = self.store.record_episode(m.id, 12, obs, act, dist, {"seed": 7, "weather": "rain"})
        self.assertTrue(path.endswith("g000012.npz"))
        ep = self.store.load_episode(m.id, 12)
        self.assertEqual((ep.generation, ep.obs.shape, ep.act.shape, ep.distance.shape), (12, (5, OBS_DIM), (5, ACT_DIM), (5,)))
        self.assertEqual((ep.obs.dtype, ep.act.dtype, ep.distance.dtype), (np.float32, np.float32, np.float32))
        np.testing.assert_allclose(ep.obs, obs, atol=1e-6)
        np.testing.assert_allclose(ep.act, act, atol=1e-6)
        self.assertEqual((ep.meta["seed"], ep.meta["weather"], ep.meta["generation"], ep.meta["steps"]), (7, "rain", 12, 5))

    def test_목록은_세대순이고_메타를_담는다(self):
        m = self.store.create("a")
        for g in (3, 11, 2):
            self.store.record_episode(m.id, g, *self.data(seed=g), {"n": g})
        infos = self.store.episodes(m.id)
        self.assertEqual([i.generation for i in infos], [2, 3, 11])
        self.assertEqual([i.meta["n"] for i in infos], [2, 3, 11])
        self.assertTrue(all(i.size > 0 and os.path.isfile(i.path) for i in infos))
        self.assertEqual(self.store.episodes_size(m.id), sum(i.size for i in infos))

    def test_같은_세대는_덮어쓴다(self):
        m = self.store.create("a")
        self.store.record_episode(m.id, 1, *self.data(3), {"v": 1})
        self.store.record_episode(m.id, 1, *self.data(4), {"v": 2})
        self.assertEqual([i.meta["v"] for i in self.store.episodes(m.id)], [2])

    def test_없는_데이터(self):
        m = self.store.create("a")
        self.assertEqual(self.store.episodes(m.id), [])
        self.assertEqual(self.store.episodes_size(m.id), 0)
        self.assertEqual(self.code(self.store.load_episode, m.id, 5), "no_such_episode")
        self.assertEqual(self.code(self.store.episodes, "m9"), "no_such_model")

    def test_모양이_틀리면_거부(self):
        m = self.store.create("a")
        obs, act, dist = self.data()
        for args in ((obs[:, :-1], act, dist), (obs, act[:, :-1], dist), (obs, act, dist[:-1]), (obs[:3], act, dist), (obs.ravel(), act, dist)):
            with self.subTest(shape=[a.shape for a in args]):
                self.assertEqual(self.code(self.store.record_episode, m.id, 1, *args), "bad_episode")
        self.assertEqual(self.store.episodes(m.id), [])

    def test_오래된_것부터_지운다(self):
        m = self.store.create("a")
        for g in range(1, 8):
            self.store.record_episode(m.id, g, *self.data(seed=g))
        self.assertEqual(self.store.prune_episodes(m.id, 3), 4)
        self.assertEqual([i.generation for i in self.store.episodes(m.id)], [5, 6, 7])
        self.assertEqual(self.store.prune_episodes(m.id, 3), 0)
        self.assertEqual(self.store.prune_episodes(m.id, 0), 3)
        self.assertEqual(self.store.episodes(m.id), [])
        for bad in (-1, 1.5, True, None, "2"):
            self.assertEqual(self.code(self.store.prune_episodes, m.id, bad), "bad_keep")

    def test_깨진_파일은_목록에서_빠지고_읽으면_오류다(self):
        m = self.store.create("a")
        self.store.record_episode(m.id, 1, *self.data())
        self.store.record_episode(m.id, 2, *self.data())
        with open(os.path.join(self.root, m.id, "episodes", "g000002.npz"), "wb") as f:
            f.write(b"junk")
        self.assertEqual([i.generation for i in self.store.episodes(m.id)], [1])
        self.assertEqual(self.code(self.store.load_episode, m.id, 2), "corrupt_episode")

    def test_pickle_이_든_파일은_읽지_않는다(self):
        """남이 준 훈련 데이터 파일을 열다가 코드가 실행되면 안 된다."""
        m = self.store.create("a")
        folder = os.path.join(self.root, m.id, "episodes")
        os.makedirs(folder)

        class Boom:
            def __reduce__(self):
                return (os.system, ("exit 1",))                 # 읽히면 실행될 것

        np.savez(os.path.join(folder, "g000001.npz"), obs=np.zeros((1, OBS_DIM)), act=np.zeros((1, ACT_DIM)),
                 distance=np.zeros(1), meta=np.array([Boom()], dtype=object))
        self.assertEqual(self.code(self.store.load_episode, m.id, 1), "corrupt_episode")
        self.assertEqual(self.store.episodes(m.id), [])


if __name__ == "__main__":
    unittest.main()
