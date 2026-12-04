"""client/training/ground.py 단위 테스트 (훈련장 방). 실행: python -m unittest discover -s client/training -t .
numpy, wasmtime, mujoco 가 없으면 건너뛴다."""
import importlib.util
import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = all(importlib.util.find_spec(m) is not None for m in ("numpy", "wasmtime", "mujoco"))

if HAVE:
    import numpy as np
    from wasmtime import wat2wasm
    from sdk import bundle
    from sim import ACT_DIM, OBS_DIM, CONTROL_HZ
    from sim.rules import RoomOptions, RulesError
    from client.training import ModelStore, StoreError, TrainingGround
    from client.training.test_store import mlp


def loop_bundle():
    """step 에서 무한 루프를 도는 모델 (연산량 한도를 넘어 트랩이 난다)."""
    wat = ('(module (memory (export "memory") 2) (func (export "abi_version") (result i32) (i32.const 1)) '
           f'(func (export "obs_dim") (result i32) (i32.const {OBS_DIM})) (func (export "act_dim") (result i32) (i32.const {ACT_DIM})) '
           '(func (export "obs_ptr") (result i32) (i32.const 1024)) (func (export "act_ptr") (result i32) (i32.const 2048)) '
           '(func (export "step") (loop $l (br $l))))')
    manifest = {"kind": "wasm", "abi": 1, "interface": 1, "name": "loop", "obs_dim": OBS_DIM, "act_dim": ACT_DIM}
    return bundle.write_bundle(manifest, wat2wasm(wat))


SHORT = 2.0                                   # 초. 짧은 판 (100 스텝)
STEPS = int(SHORT * CONTROL_HZ) if HAVE else 100


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class GroundTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ModelStore(os.path.join(self.tmp.name, "models"))

    def model(self, name="모델", seed=None, **kw):
        return self.store.create(name, bundle=mlp(seed, **kw) if seed is not None else None)

    def ground(self, ids, **kw):
        kw.setdefault("duration", SHORT)
        return TrainingGround(self.store, ids, **kw)

    def run_episode(self, g, action=None, seed=1):
        obs = g.reset(seed)
        shape = (ACT_DIM,) if g.units == 1 else (g.units, ACT_DIM)
        info = {}
        done = False
        steps = 0
        while not done:
            obs, done, info = g.step(np.zeros(shape) if action is None else action)
            steps += 1
        return info, steps


class ConstructionTests(GroundTestCase):
    def test_기본_방은_훈련장_옵션이다(self):
        m = self.model()
        g = self.ground([m.id], bots=("stander",))
        self.assertEqual((g.options.kind, g.options.models_per_player, g.options.lanes, g.options.bots, g.options.open),
                         ("training", 1, 8, ("stander",), False))
        self.assertEqual((g.units, g.model_ids, g.obs_dim, g.act_dim), (1, (m.id,), OBS_DIM, ACT_DIM))
        self.assertFalse(g.running)

    def test_모델_수만큼_개인당_출전_수가_정해진다(self):
        ids = [self.model(f"m{i}").id for i in range(3)]
        self.assertEqual(self.ground(ids).options.models_per_player, 3)
        self.assertEqual(self.ground(ids[:2]).options.models_per_player, 2)

    def test_라인이_모자라면_늘린다(self):
        m = self.model()
        g = self.ground([m.id], bots=("limp",) * 12)
        self.assertEqual(g.options.lanes, 13)
        self.assertEqual(self.ground([m.id], bots=("limp",) * 31).options.lanes, 32)

    def test_옵션을_직접_줄_수_있다(self):
        a, b = self.model("a").id, self.model("b").id
        g = self.ground([a, b], options=RoomOptions(kind="training", models_per_player=2, lanes=3, bots=("limp",)))
        self.assertEqual((g.units, g.options.lanes), (2, 3))

    def test_규칙을_어기면_거부한다(self):
        a, b, c, d = (self.model(n).id for n in "abcd")

        def code(*args, **kw):
            with self.assertRaises(RulesError) as cm:
                self.ground(*args, **kw)
            return cm.exception.code

        self.assertEqual(code([]), "empty_lineup")
        self.assertEqual(code([a, a]), "duplicate_entry")
        self.assertEqual(code([a, b, c, d]), "too_many_models")                               # 개인당 3개까지
        self.assertEqual(code([a, b], options=RoomOptions(kind="training", models_per_player=1)), "too_many_models")
        self.assertEqual(code([a, b], options=RoomOptions(kind="training", models_per_player=2, lanes=2, bots=("limp",))), "too_many_units")
        self.assertEqual(code([a], options=RoomOptions(kind="private")), "bad_room_kind")        # 훈련장만
        with self.assertRaises(RulesError):
            self.ground([a], bots=("nope",))                                                     # 없는 봇

    def test_옵션과_봇을_같이_주면_거부(self):
        m = self.model()
        with self.assertRaises(TypeError):
            self.ground([m.id], options=RoomOptions(kind="training"), bots=("limp",))
        with self.assertRaises(TypeError):
            self.ground([m.id], options="training")

    def test_없는_모델은_거부(self):
        with self.assertRaises(StoreError) as cm:
            self.ground(["m9"])
        self.assertEqual(cm.exception.code, "no_such_model")

    def test_내용이_같은_모델은_둘_낼_수_없다(self):
        a, b = self.model("a", seed=4), self.model("b", seed=4)             # 같은 가중치
        with self.assertRaises(RulesError) as cm:
            self.ground([a.id, b.id])
        self.assertEqual(cm.exception.code, "duplicate_model")
        self.ground([a.id, self.model("c", seed=5).id])                     # 다르면 괜찮다

    def test_번들이_없는_모델끼리는_내용을_비교하지_않는다(self):
        self.ground([self.model("a").id, self.model("b").id])

    def test_잘못된_keep_episodes(self):
        m = self.model()
        for bad in (-1, 1.5, True, None):
            with self.subTest(keep=bad), self.assertRaises(ValueError):
                self.ground([m.id], keep_episodes=bad)


class EpisodeFlowTests(GroundTestCase):
    def test_한_판을_마치면_세대가_1_오른다(self):
        m = self.model(seed=1)
        g = self.ground([m.id])
        info, steps = self.run_episode(g)
        self.assertEqual(steps, STEPS)
        self.assertEqual(info["generations"], {m.id: 1})
        self.assertEqual((self.store.get(m.id).generation, g.completed, g.generations), (1, 1, {m.id: 1}))
        self.assertFalse(g.running)
        self.run_episode(g)
        self.run_episode(g)
        self.assertEqual((self.store.get(m.id).generation, g.completed), (3, 3))

    def test_번들의_세대도_같이_오른다(self):
        m = self.model(seed=1)
        g = self.ground([m.id])
        self.run_episode(g)
        self.run_episode(g)
        self.assertEqual(bundle.generation_of(bundle.read_bundle(self.store.bundle(m.id)).manifest), 2)

    def test_판이_끝나기_전에는_오르지_않는다(self):
        m = self.model()
        g = self.ground([m.id])
        g.reset(1)
        for _ in range(STEPS - 1):
            _, done, info = g.step(np.zeros(ACT_DIM))
            self.assertFalse(done)
            self.assertNotIn("generations", info)
        self.assertEqual(self.store.get(m.id).generation, 0)
        self.assertEqual(self.store.episodes(m.id), [])
        self.assertTrue(g.running)

    def test_중단한_판은_세지_않는다(self):
        m = self.model()
        g = self.ground([m.id])
        g.reset(1)
        for _ in range(30):
            g.step(np.zeros(ACT_DIM))
        g.reset(2)                                  # 진행 중이던 판을 버리고 새로 시작
        self.assertEqual((g.aborted, g.completed, self.store.get(m.id).generation), (1, 0, 0))
        g.abort()
        g.abort()                                   # 이미 중단했으면 아무 일도 없다
        self.assertEqual((g.aborted, g.running), (2, False))
        self.assertEqual(self.store.episodes(m.id), [])
        info, steps = self.run_episode(g)
        self.assertEqual(steps, STEPS, "중단한 판의 기록이 다음 판에 섞이지 않는다")
        ep = self.store.load_episode(m.id, 1)
        self.assertEqual(ep.obs.shape[0], STEPS)

    def test_끝난_뒤나_reset_전에는_step을_거부(self):
        g = self.ground([self.model().id])
        with self.assertRaises(RuntimeError):
            g.step(np.zeros(ACT_DIM))
        self.run_episode(g)
        with self.assertRaises(RuntimeError):
            g.step(np.zeros(ACT_DIM))

    def test_모양이_틀린_행동은_기록되지_않는다(self):
        m = self.model()
        g = self.ground([m.id])
        g.reset(1)
        for _ in range(10):
            g.step(np.zeros(ACT_DIM))
        with self.assertRaises(ValueError):
            g.step(np.zeros(ACT_DIM + 1))
        done = False
        steps = 10
        while not done:
            _, done, _ = g.step(np.zeros(ACT_DIM))
            steps += 1
        self.assertEqual(steps, STEPS)
        self.assertEqual(self.store.load_episode(m.id, 1).obs.shape[0], STEPS)

    def test_훈련_데이터가_저장된다(self):
        m = self.model(seed=1)
        g = self.ground([m.id], bots=("stander", "lurcher"), weather="rain")
        rng = np.random.default_rng(3)
        actions = rng.uniform(-1.5, 1.5, (STEPS, ACT_DIM))      # 일부러 범위 밖의 값
        actions[5, 2] = np.nan
        actions[6, 3] = np.inf
        first = g.reset(7)
        done, k, obs_seen = False, 0, [first]
        while not done:
            obs, done, info = g.step(actions[k])
            obs_seen.append(obs)
            k += 1
        ep = self.store.load_episode(m.id, 1)
        self.assertEqual((ep.obs.shape, ep.act.shape, ep.distance.shape), ((STEPS, OBS_DIM), (STEPS, ACT_DIM), (STEPS,)))
        np.testing.assert_array_equal(ep.obs, np.stack(obs_seen[:-1]).astype(np.float32))   # 행동을 고르기 전의 관측
        expected = np.clip(np.nan_to_num(actions, nan=0.0, posinf=0.0, neginf=0.0), -1, 1).astype(np.float32)
        np.testing.assert_array_equal(ep.act, expected)                                      # 환경이 실제로 쓴 행동
        self.assertEqual((ep.act[5, 2], ep.act[6, 3]), (0.0, 0.0))
        self.assertAlmostEqual(float(ep.distance[-1]), info["distance"], places=4)
        self.assertEqual((ep.meta["seed"], ep.meta["weather"], ep.meta["bots"], ep.meta["model"], ep.meta["unit"], ep.meta["generation"]),
                         (7, "rain", ["stander", "lurcher"], m.id, 0, 1))
        self.assertEqual((ep.meta["finished"], ep.meta["duration"]), (False, SHORT))
        self.assertIn(m.id, g.last_episode_paths)
        self.assertTrue(os.path.isfile(g.last_episode_paths[m.id]))

    def test_record_를_끄면_세대만_오른다(self):
        m = self.model()
        g = self.ground([m.id], record=False)
        self.run_episode(g)
        self.assertEqual(self.store.get(m.id).generation, 1)
        self.assertEqual(self.store.episodes(m.id), [])
        self.assertEqual(g.last_episode_paths, {})

    def test_오래된_훈련_데이터는_지운다(self):
        m = self.model()
        g = self.ground([m.id], keep_episodes=2)
        for _ in range(4):
            self.run_episode(g)
        self.assertEqual([e.generation for e in self.store.episodes(m.id)], [3, 4])

    def test_세대가_이어서_오른다(self):
        """번들을 가져온 모델처럼 세대가 이미 있으면 거기서 이어진다. 훈련 데이터 파일 이름도 새 세대다."""
        m = self.store.create("가져온 모델", bundle=mlp(1, generation=9))
        g = self.ground([m.id])
        info, _ = self.run_episode(g)
        self.assertEqual(info["generations"], {m.id: 10})
        self.assertEqual([e.generation for e in self.store.episodes(m.id)], [10])

    def test_시드가_같고_행동이_같으면_훈련_데이터도_같다(self):
        a, b = self.model("a"), self.model("b")
        rng = np.random.default_rng(2)
        actions = rng.uniform(-1, 1, (STEPS, ACT_DIM))
        for model in (a, b):
            g = self.ground([model.id])
            g.reset(5)
            for x in actions:
                g.step(x)
        ea, eb = self.store.load_episode(a.id, 1), self.store.load_episode(b.id, 1)
        np.testing.assert_array_equal(ea.obs, eb.obs)
        np.testing.assert_array_equal(ea.act, eb.act)

    def test_화면용_자세(self):
        g = self.ground([self.model().id], bots=("limp", "limp"))
        g.reset(1)
        self.assertEqual(g.poses().shape[0], 3)

    def test_보상은_없다(self):
        g = self.ground([self.model().id])
        g.reset(1)
        _, _, info = g.step(np.zeros(ACT_DIM))
        self.assertEqual(set(info), {"time", "distance", "finished", "fallen"})
        info, _ = self.run_episode(g)
        self.assertEqual(set(info), {"time", "distance", "finished", "fallen", "generations"})


class MultiModelTests(GroundTestCase):
    def test_모델이_둘이면_둘_다_세대가_오르고_각자의_데이터가_저장된다(self):
        a, b = self.model("a"), self.model("b")
        g = self.ground([a.id, b.id], bots=("stander",))
        obs = g.reset(3)
        self.assertEqual(obs.shape, (2, OBS_DIM))
        rng = np.random.default_rng(1)
        actions = rng.uniform(-1, 1, (STEPS, 2, ACT_DIM))
        done, k = False, 0
        while not done:
            obs, done, info = g.step(actions[k])
            k += 1
        self.assertEqual(info["generations"], {a.id: 1, b.id: 1})
        self.assertEqual(len(info["distance"]), 2)
        ea, eb = self.store.load_episode(a.id, 1), self.store.load_episode(b.id, 1)
        self.assertEqual((ea.meta["unit"], eb.meta["unit"]), (0, 1))
        self.assertEqual((ea.meta["room_models"], eb.meta["room_models"]), ([a.id, b.id], [a.id, b.id]))
        np.testing.assert_array_equal(ea.act, np.clip(actions[:, 0], -1, 1).astype(np.float32))
        np.testing.assert_array_equal(eb.act, np.clip(actions[:, 1], -1, 1).astype(np.float32))
        self.assertFalse(np.array_equal(ea.obs, eb.obs))
        self.assertAlmostEqual(float(ea.distance[-1]), info["distance"][0], places=4)
        self.assertAlmostEqual(float(eb.distance[-1]), info["distance"][1], places=4)

    def test_봇은_세대가_오르지_않는다(self):
        a = self.model("a")
        g = self.ground([a.id], bots=("stander", "lurcher", "limp"))
        info, _ = self.run_episode(g)
        self.assertEqual(list(info["generations"]), [a.id])
        self.assertEqual(len(info["rivals"]), 3)

    def test_행동_모양은_모델_수를_따른다(self):
        g = self.ground([self.model("a").id, self.model("b").id])
        g.reset(1)
        with self.assertRaises(ValueError):
            g.step(np.zeros(ACT_DIM))
        g.step(np.zeros((2, ACT_DIM)))

    def test_세_모델(self):
        ids = [self.model(n).id for n in "abc"]
        g = self.ground(ids)
        info, _ = self.run_episode(g)
        self.assertEqual(info["generations"], {i: 1 for i in ids})


class ShowTests(GroundTestCase):
    """훈련 보기: 판이 끝날 때마다 리플레이를 폴더에 내놓는다 (창은 띄우지 않고 launch=False 로)."""

    def latest(self, folder, after=0):
        from client.viewer import livefeed
        return livefeed.latest(folder, after)

    def test_끝난_판을_내놓는다(self):
        from sim.replay import Replay
        m = self.model("내 모델", seed=1)
        g = self.ground([m.id], bots=("stander",))
        folder = g.show(launch=False)
        self.addCleanup(g.close)
        self.assertIsNone(self.latest(folder), "아직 끝난 판이 없다")
        self.run_episode(g, seed=7)
        n, blob, meta, label = self.latest(folder)
        self.assertEqual(n, 1)
        replay = Replay.from_bytes(blob)
        self.assertEqual((replay.hz, replay.pos_cm.shape[1]), (25, 2))                    # 25Hz, 내 모델 + 봇
        self.assertEqual(replay.n_frames, STEPS // 2 + 1)                                  # 처음 한 장 + 두 스텝에 한 장
        self.assertEqual((meta["seed"], meta["config"]["duration"], meta["config"]["weather"]), (7, SHORT, "clear"))
        self.assertEqual([u["name"] for u in meta["units"]], ["내 모델", "꼿꼿이"])
        self.assertEqual([u["bot_id"] for u in meta["units"]], ["", "stander"])
        self.assertEqual(sorted(meta["ranking"]), [0, 1])
        self.assertIn("내 모델", label)
        self.assertIn("세대 1", label)
        self.assertIn("1번째 판", label)

    def test_결과_정보가_경기와_같은_모양이라_뷰어의_순위판이_읽는다(self):
        from client.viewer import viewmath
        m = self.model("나", seed=1)
        g = self.ground([m.id], bots=("lurcher", "limp"))
        folder = g.show(launch=False)
        self.addCleanup(g.close)
        self.run_episode(g)
        _, _, meta, _ = self.latest(folder)
        required = {"lane", "name", "distance", "finished", "finish_time", "dq", "dq_message", "dq_time", "violations", "max_fuel", "bot_id"}
        for u in meta["units"]:
            self.assertTrue(required <= set(u), required - set(u))
        rows = viewmath.ranking([u["distance"] for u in meta["units"]], meta["units"], SHORT, meta["config"]["track_length"])
        self.assertEqual(len(rows), 3)

    def test_every_판마다_보여_준다(self):
        g = self.ground([self.model().id])
        folder = g.show(every=2, launch=False)
        self.addCleanup(g.close)
        for _ in range(5):
            self.run_episode(g)
        from client.viewer import livefeed
        self.assertEqual(livefeed.LiveFeed(folder).n, 3, "1, 3, 5번째 판")
        self.assertIn("5번째 판", self.latest(folder)[3])

    def test_보지_않는_판은_자세를_모으지_않는다(self):
        g = self.ground([self.model().id])
        g.reset(1)
        self.assertIsNone(g._frames)
        g.abort()
        g.show(every=2, launch=False)
        self.addCleanup(g.close)
        g.reset(1)
        self.assertIsNotNone(g._frames)
        g.abort()
        g.reset(2)
        self.assertIsNone(g._frames, "두 번째 판은 건너뛴다")

    def test_보기를_켜기_전의_훈련에는_영향이_없다(self):
        """보는 것과 안 보는 것의 훈련 결과(세대, 훈련 데이터)가 같다."""
        a, b = self.model("a"), self.model("b")
        rng = np.random.default_rng(2)
        actions = rng.uniform(-1, 1, (STEPS, ACT_DIM))
        for model, show in ((a, False), (b, True)):
            g = self.ground([model.id])
            if show:
                g.show(launch=False)
                self.addCleanup(g.close)
            g.reset(5)
            for x in actions:
                g.step(x)
        ea, eb = self.store.load_episode(a.id, 1), self.store.load_episode(b.id, 1)
        np.testing.assert_array_equal(ea.obs, eb.obs)
        np.testing.assert_array_equal(ea.act, eb.act)
        self.assertEqual((self.store.get(a.id).generation, self.store.get(b.id).generation), (1, 1))

    def test_중단한_판은_내놓지_않는다(self):
        g = self.ground([self.model().id])
        folder = g.show(launch=False)
        self.addCleanup(g.close)
        g.reset(1)
        for _ in range(20):
            g.step(np.zeros(ACT_DIM))
        g.reset(2)
        g.abort()
        self.assertIsNone(self.latest(folder))

    def test_모델이_둘이면_둘_다_보인다(self):
        a, b = self.model("a"), self.model("b")
        g = self.ground([a.id, b.id], bots=("limp",))
        folder = g.show(launch=False)
        self.addCleanup(g.close)
        self.run_episode(g)
        _, _, meta, label = self.latest(folder)
        self.assertEqual([u["name"] for u in meta["units"]], ["a", "b", "흐물이"])
        self.assertIn("a, b", label)

    def test_play_도_내놓는다(self):
        m = self.model(seed=1)
        g = self.ground([m.id])
        folder = g.show(launch=False)
        self.addCleanup(g.close)
        g.play(seed=3)
        self.assertEqual(self.latest(folder)[0], 1)

    def test_닫으면_폴더를_지우고_다시_켤_수_있다(self):
        g = self.ground([self.model().id])
        folder = g.show(launch=False)
        self.assertTrue(os.path.isdir(folder))
        with self.assertRaises(RuntimeError):
            g.show(launch=False)
        g.close()
        self.assertFalse(os.path.exists(folder))
        g.close()                                                      # 두 번 닫아도 된다
        self.assertFalse(g.viewer_running)
        self.addCleanup(g.close)
        self.assertTrue(os.path.isdir(g.show(launch=False)))

    def test_with_문(self):
        with self.ground([self.model().id]) as g:
            folder = g.show(launch=False)
        self.assertFalse(os.path.exists(folder))

    def test_잘못된_every(self):
        g = self.ground([self.model().id])
        for bad in (0, -1, 1.5, True, "2", None):
            with self.subTest(every=bad), self.assertRaises(ValueError):
                g.show(every=bad, launch=False)
        self.assertIsNone(g._feed, "실패하면 켜지지 않는다")


class PlayTests(GroundTestCase):
    def test_저장된_번들이_한_판을_달린다(self):
        m = self.model(seed=1)
        g = self.ground([m.id], bots=("stander",))
        info = g.play(seed=4)
        self.assertEqual(info["policy_errors"], {})
        self.assertEqual(info["generations"], {m.id: 1})
        self.assertEqual((self.store.get(m.id).generation, g.completed), (1, 1))
        ep = self.store.load_episode(m.id, 1)
        self.assertEqual(ep.obs.shape[0], STEPS)
        self.assertTrue(np.abs(ep.act).max() > 0, "정책이 실제로 행동을 냈다")

    def test_같은_시드는_같은_판이다(self):
        a, b = self.model("a", seed=1), self.store.create("b", bundle=mlp(1))      # 같은 가중치의 두 모델을 각자의 방에서
        self.ground([a.id]).play(seed=9)
        self.ground([b.id]).play(seed=9)
        ea, eb = self.store.load_episode(a.id, 1), self.store.load_episode(b.id, 1)
        np.testing.assert_array_equal(ea.obs, eb.obs)
        np.testing.assert_array_equal(ea.act, eb.act)

    def test_경기와_같은_결과다(self):
        """play() 로 달린 거리는 같은 모델을 sim.race 의 경기에 낸 결과와 같다 (같은 물리, 같은 샌드박스)."""
        from sim import race
        from sim.arena import ArenaConfig
        m = self.model(seed=2)
        g = self.ground([m.id])
        info = g.play(seed=3)
        result = race.run_race([self.store.bundle(m.id)], seed=3, config=ArenaConfig(duration=SHORT))
        self.assertAlmostEqual(info["distance"], result.units[0].distance, places=3)

    def test_모델이_둘이면_각자의_번들이_조종한다(self):
        a, b = self.model("a", seed=1), self.model("b", seed=2)
        g = self.ground([a.id, b.id])
        info = g.play(seed=1)
        self.assertEqual(info["generations"], {a.id: 1, b.id: 1})
        ea, eb = self.store.load_episode(a.id, 1), self.store.load_episode(b.id, 1)
        self.assertFalse(np.array_equal(ea.act, eb.act))

    def test_번들이_없으면_아무것도_바뀌지_않는다(self):
        m = self.model()                                            # 번들 없음
        g = self.ground([m.id])
        with self.assertRaises(StoreError) as cm:
            g.play(seed=1)
        self.assertEqual(cm.exception.code, "no_bundle")
        self.assertEqual((self.store.get(m.id).generation, g.completed, g.running), (0, 0, False))

    def test_이_게임의_모델이_아니면_거부(self):
        m = self.store.create("옛 규격", bundle=mlp(1, obs=29, act=8))
        with self.assertRaises(StoreError) as cm:
            self.ground([m.id]).play(seed=1)
        self.assertEqual(cm.exception.code, "bad_interface")
        self.assertEqual(self.store.get(m.id).generation, 0)

    def test_정책이_오류를_내도_판은_끝까지_가고_그_모델은_서_있는다(self):
        bad = self.store.create("무한 루프", bundle=loop_bundle())
        good = self.model("정상", seed=1)
        g = self.ground([bad.id, good.id])
        info = g.play(seed=1)
        self.assertEqual(info["policy_errors"], {bad.id: "out_of_fuel"})
        self.assertEqual(info["generations"], {bad.id: 1, good.id: 1})
        ep = self.store.load_episode(bad.id, 1)
        self.assertEqual(ep.obs.shape[0], STEPS)
        self.assertEqual(float(np.abs(ep.act).max()), 0.0, "오류가 난 뒤에는 토크 0 이다")
        self.assertGreater(float(np.abs(self.store.load_episode(good.id, 1).act).max()), 0.0)


if __name__ == "__main__":
    unittest.main()
