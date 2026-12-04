"""클라이언트의 로비 계층(client/net/lobby.py + session.py)을 서버의 **진짜 로비 코드**와 **진짜 `sim` 경기**로 시험한다.

서버 쪽은 lobby_harness.LobbyServer (진짜 로비, 메모리 안의 진짜 워커 로직). 두 사용자가 대표 모델을 올리고, 방을 만들고 들어오고, 출전을 고르고,
경기를 하고, 리플레이를 받아 sim.replay 로 읽는 흐름을 그대로 돌린다. numpy, mujoco, wasmtime 이 없으면 건너뛴다.

실행: python3 -m unittest discover -s tests -p "test_client_lobby.py"
"""
import hashlib
import json
import os
import tempfile
import time
import unittest

import support  # noqa: F401  (경로 설정)
from hub import Config

import lobby_harness
from lobby_harness import HAVE_SIM

if HAVE_SIM:
    import numpy as np
    from lobby_harness import LobbyServer
    from sdk import bundle
    from sim import replay as replay_mod
    from sim import rules
    from client.net.connection import Connection
    from client.net.session import ONLINE, Session
    from client.net.settings import ClientConfig, ServerSettings
    from client.training import records as train_records

PASSWORD = "correct horse battery"
_counter = iter(range(1, 10 ** 6))


def user():
    return f"lb_{next(_counter)}"


def mlp(seed, hidden=8, name=None):
    rng = np.random.default_rng(seed)
    layers = [(rng.standard_normal((hidden, 38)) * 0.1, np.zeros(hidden), "tanh"), (rng.standard_normal((10, hidden)) * 0.1, np.zeros(10), "tanh")]
    return bundle.pack_mlp(layers, name=name or f"mlp{seed}")


def heavy(seed):
    """스텝당 연산량이 등록 기준(1,000,000)을 넘는 모델 (300×300)."""
    rng = np.random.default_rng(seed)
    layers = [(rng.standard_normal((300, 38)) * 0.1, np.zeros(300), "tanh"), (rng.standard_normal((300, 300)) * 0.1, np.zeros(300), "tanh"),
              (rng.standard_normal((10, 300)) * 0.1, np.zeros(10), "tanh")]
    return bundle.pack_mlp(layers, name="heavy")


@unittest.skipUnless(HAVE_SIM, "numpy, mujoco, wasmtime 이 필요하다")
class LobbyTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = LobbyServer(Config(max_conns_per_addr=64, max_conns=128, create_limit=1000, fail_limit=1000)).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def client(self, name=None):
        name = name or user()
        c = Client(self, name)
        self.addCleanup(c.close)
        return c


class Client:
    """로그인한 사용자 하나: Session(진짜 Connection) 과 기다리는 도구."""

    def __init__(self, test, name):
        self.test, self.name = test, name
        srv = test.srv
        cfg = ClientConfig(server=ServerSettings(host="127.0.0.1", port=srv.port, tls=False))
        factory = lambda st: Connection(st, poll_interval=0.02, min_ping_interval=0.1, backoff_first=0.1)
        self.session = Session(config=cfg, path=os.path.join(test.tmp.name, name, "client.json"), connection_factory=factory)
        assert self.session.login(f"127.0.0.1:{srv.port}", name, PASSWORD), self.session.message
        self.wait(lambda: self.session.state == ONLINE and self.lobby.models_loaded, what="로그인과 대표 모델 정보")

    @property
    def lobby(self):
        return self.session.lobby

    def wait(self, pred, timeout=20.0, what=""):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.session.poll()
            if pred():
                return
            time.sleep(0.02)
        snap = self.lobby.snapshot()
        raise AssertionError(f"{what or '조건'} 을 기다리다 시간이 지났다. 상태 {self.session.state}, 알림 {snap['notice']}, 방 {snap['room']}, 업로드 {snap['upload']}, "
                             f"일괄 {snap['batch']}")

    def pump(self, seconds=0.3):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.session.poll()
            time.sleep(0.02)

    def upload(self, items, timeout=40.0):
        """items: [(칸, 번들)]. 일괄 업로드가 끝날 때까지 기다리고 칸별 결과를 돌려준다."""
        assert self.lobby.upload_many(items)
        self.wait(lambda: self.lobby.batch["state"] != "running", timeout=timeout, what="업로드")
        return {r["slot"]: r for r in self.lobby.batch["results"]}

    def close(self):
        self.session.logout()


class ModelFetchTests(LobbyTestCase):
    """클라이언트의 모델 불러오기(`fetch_models`: model_get 을 구간마다 보내 이어 붙이고 첫 응답의 SHA-256 을 확인)를 진짜 서버와 맞춘다.
    클라이언트 쪽 시험(client/net)은 가짜 서버로만 했다(C-32)."""

    def test_서버에_올린_내_모델을_이_PC로_불러온다(self):
        alice = self.client()
        bundles = {1: mlp(5, name="첫째"), 3: mlp(7, hidden=64, name="셋째")}
        self.assertTrue(all(len(b) > 1000 for b in bundles.values()))
        got = {}

        def sink(slot, data, info):
            got[slot] = (data, info)
            return {"ok": True, "message": f"{slot}번 칸을 저장했습니다"}
        alice.lobby.fetch_sink = sink
        alice.upload(list(bundles.items()))
        self.assertTrue(alice.lobby.fetch_models([1, 2, 3]))              # 2번 칸은 서버에도 없다
        alice.wait(lambda: alice.lobby.snapshot()["fetch"]["state"] == "done", timeout=40, what="불러오기")
        results = {r["slot"]: r for r in alice.lobby.snapshot()["fetch"]["results"]}
        self.assertEqual({s: (r["ok"], r["code"]) for s, r in results.items()}, {1: (True, ""), 2: (False, "no_model_in_slot"), 3: (True, "")})
        for slot, blob in bundles.items():
            self.assertEqual(got[slot][0], blob, "올린 바이트가 그대로 돌아온다")
            self.assertEqual(got[slot][1]["sha256"], hashlib.sha256(blob).hexdigest())

    def test_다른_사람의_칸은_받아지지_않는다(self):
        alice, bob = self.client(), self.client()
        alice.upload([(1, mlp(5))])
        got = []
        bob.lobby.fetch_sink = lambda slot, data, info: got.append(slot) or {"ok": True}
        self.assertTrue(bob.lobby.fetch_models([1]))                      # 밥은 자기 칸 1 에 모델이 없다
        bob.wait(lambda: bob.lobby.snapshot()["fetch"]["state"] == "done", what="불러오기")
        self.assertEqual((got, bob.lobby.snapshot()["fetch"]["results"][0]["code"]), ([], "no_model_in_slot"))


class RankingClientTests(LobbyTestCase):
    """클라이언트의 훈련 랭킹(`submit_records`: record_submit 을 날씨마다 보내고, `refresh_ranking`: ranking_get 으로 순위표를 받는다)을
    진짜 서버와 맞춘다(C-35). 클라이언트 쪽 시험(client/net)은 가짜 서버로만 했다.
    날씨가 셋뿐이라 시험끼리 기록이 섞이지 않게 **시험마다 새 서버**를 쓴다."""

    @classmethod
    def setUpClass(cls):
        pass

    @classmethod
    def tearDownClass(cls):
        pass

    def setUp(self):
        super().setUp()
        self.srv = LobbyServer(Config(max_conns_per_addr=64, max_conns=128, create_limit=1000, fail_limit=1000)).start()
        self.addCleanup(self.srv.stop)

    @staticmethod
    def item(weather="clear", finished=True, time_=21.2, distance=55.0, name="내 모델", generation=3, seed=77):
        rec = train_records.make(weather, seed, finished, time_, distance, generation, 1700000000.0)
        return {**rec, "model_name": name}

    @staticmethod
    def done(c):
        return c.lobby.snapshot()["submit"] and c.lobby.snapshot()["submit"]["state"] == "done"

    def submit(self, c, items):
        self.assertTrue(c.lobby.submit_records(items, names={"clear": "맑음", "rain": "비", "dust": "황사"}))
        c.wait(lambda: self.done(c), what="기록 올리기")
        results = {r["weather"]: r for r in c.lobby.snapshot()["submit"]["results"]}
        c.wait(lambda: all(c.lobby.snapshot()["ranking"][w]["state"] == "ready" for w, r in results.items() if r["ok"]), what="올린 뒤의 순위표")
        return results

    def test_내_최고_기록을_올리면_순위가_오고_순위표가_저절로_갱신된다(self):
        alice = self.client()
        results = self.submit(alice, [self.item("clear", time_=25.0, name="맑은 날 모델"), self.item("rain", finished=False, time_=-1.0, distance=33.3)])
        self.assertEqual({w: (r["ok"], r["improved"], r["rank"], r["total"]) for w, r in results.items()}, {"clear": (True, True, 1, 1), "rain": (True, True, 1, 1)})
        self.assertEqual(alice.lobby.snapshot()["notice"]["kind"], "info")
        clear = alice.lobby.snapshot()["ranking"]["clear"]
        self.assertEqual((clear["total"], [(e["rank"], e["user"], e["model_name"], e["finished"], e["time"]) for e in clear["entries"]]),
                         (1, [(1, alice.name, "맑은 날 모델", True, 25.0)]))
        self.assertEqual((clear["me"]["rank"], clear["me"]["generation"]), (1, 3))
        self.assertEqual((clear["entries"][0]["recorded_at"], clear["me"]["recorded_at"]), (1700000000.0, 1700000000.0),
                         "기록한 시각이 0.0 이 되면 안 된다(S-25 결함 보고: 수의 범위가 10만이라 유닉스 시각이 버려졌다)")
        rain = alice.lobby.snapshot()["ranking"]["rain"]
        self.assertEqual((rain["me"]["finished"], rain["me"]["time"], rain["me"]["distance"]), (False, -1.0, 33.3))

    def test_다른_사람의_기록과_순위가_갈리고_더_나쁜_기록은_바꾸지_않는다(self):
        alice, bob = self.client(), self.client()
        self.submit(alice, [self.item("dust", time_=25.0)])
        self.submit(bob, [self.item("dust", time_=20.0, name="빠른 모델")])
        self.assertTrue(alice.lobby.refresh_ranking("dust"))
        alice.wait(lambda: alice.lobby.snapshot()["ranking"]["dust"]["total"] == 2, what="순위표")
        board = alice.lobby.snapshot()["ranking"]["dust"]
        self.assertEqual([(e["rank"], e["user"], e["model_name"]) for e in board["entries"]], [(1, bob.name, "빠른 모델"), (2, alice.name, "내 모델")])
        self.assertEqual(board["me"]["rank"], 2)
        again = self.submit(alice, [self.item("dust", time_=26.0)])      # 더 나쁜 기록: 서버의 것을 그대로 둔다
        self.assertEqual((again["dust"]["ok"], again["dust"]["improved"], again["dust"]["rank"]), (True, False, 2))
        self.assertEqual(alice.lobby.snapshot()["ranking"]["dust"]["me"]["time"], 25.0)
        better = self.submit(alice, [self.item("dust", time_=19.0)])
        self.assertEqual((better["dust"]["improved"], better["dust"]["rank"]), (True, 1))

    def test_공식_조건이_아닌_기록은_그_날씨만_실패한다(self):
        alice = self.client()
        results = self.submit(alice, [{**self.item("clear"), "track_length": 100.0}, self.item("rain", time_=27.0)])
        self.assertEqual((results["clear"]["ok"], results["clear"]["code"]), (False, "record_conditions"))
        self.assertEqual((results["rain"]["ok"], results["rain"]["rank"]), (True, 1))
        self.assertEqual(alice.lobby.snapshot()["notice"]["kind"], "error")
        self.assertIsNone(alice.lobby.snapshot()["ranking"].get("clear", {}).get("me"))

    def test_랭킹을_아는_서버에서는_지원_안_함_표시가_켜지지_않는다(self):
        alice = self.client()
        self.assertTrue(alice.lobby.refresh_ranking("clear"))
        alice.wait(lambda: alice.lobby.snapshot()["ranking"]["clear"]["state"] == "ready", what="순위표")
        board = alice.lobby.snapshot()["ranking"]["clear"]
        self.assertEqual((alice.lobby.snapshot()["rankingSupported"], board["entries"], board["total"], board["me"]), (True, [], 0, None))


class UploadTests(LobbyTestCase):
    def test_한_칸을_올리면_서버가_저장하고_정보를_돌려준다(self):
        c = self.client()
        blob = mlp(1, name="내 모델")
        res = c.upload([(1, blob)])
        self.assertTrue(res[1]["ok"], res[1])
        self.assertFalse(res[1]["replaced"])
        (m,) = c.lobby.snapshot()["models"]
        self.assertEqual((m["slot"], m["name"], m["size"], m["obs_dim"], m["act_dim"], m["generation"]), (1, "내 모델", len(blob), 38, 10, 0))
        self.assertEqual(m["sha256"], hashlib.sha256(blob).hexdigest())
        self.assertEqual(m["fingerprint"], rules.model_fingerprint(blob).hex())          # 클라이언트가 계산한 지문과 서버의 지문이 같다
        self.assertTrue(0 < m["max_fuel_per_step"] <= 1_000_000)
        self.assertEqual(c.lobby.snapshot()["notice"]["kind"], "info")

    def test_세대는_번들에_적힌_표시값이_그대로_온다(self):
        c = self.client()
        blob = bundle.bump_generation(mlp(2), by=7)
        c.upload([(2, blob)])
        self.assertEqual(c.lobby.snapshot()["models"][0]["generation"], 7)

    def test_여러_칸을_한_번에_올린다_칸마다_따로_성공하거나_실패한다(self):
        c = self.client()
        res = c.upload([(1, mlp(1)), (2, heavy(2)), (3, mlp(3))])
        self.assertEqual({s: r["ok"] for s, r in res.items()}, {1: True, 2: False, 3: True})
        self.assertEqual((res[2]["code"], res[2]["source"]), ("too_heavy", "runner"))
        self.assertIn("1,000,000", res[2]["message"])
        self.assertEqual([m["slot"] for m in c.lobby.snapshot()["models"]], [1, 3], "거절된 칸은 저장되지 않았다")
        batch = c.lobby.snapshot()["batch"]
        self.assertEqual((batch["state"], batch["done"], batch["total"]), ("done", 3, 3))

    def test_같은_칸에_다시_올리면_그_칸만_덮어쓴다(self):
        c = self.client()
        c.upload([(1, mlp(1, name="첫째")), (2, mlp(2, name="둘째"))])
        res = c.upload([(1, mlp(9, name="새 첫째"))])
        self.assertTrue(res[1]["ok"] and res[1]["replaced"])
        names = {m["slot"]: m["name"] for m in c.lobby.snapshot()["models"]}
        self.assertEqual(names, {1: "새 첫째", 2: "둘째"})

    def test_실패한_업로드는_이전_모델을_건드리지_않는다(self):
        c = self.client()
        c.upload([(1, mlp(1, name="좋은 모델"))])
        res = c.upload([(1, heavy(5))])
        self.assertFalse(res[1]["ok"])
        self.assertEqual(c.lobby.snapshot()["models"][0]["name"], "좋은 모델")
        # 서버에도 그대로 남아 있다: 새로 접속한 같은 사용자가 본다
        other = Client(self, c.name)
        self.addCleanup(other.close)
        self.assertEqual([m["name"] for m in other.lobby.snapshot()["models"]], ["좋은 모델"])

    def test_번들이_아닌_파일은_번들_오류로_거절된다(self):
        c = self.client()
        res = c.upload([(1, b"this is not a bundle")])
        self.assertFalse(res[1]["ok"])
        self.assertEqual(res[1]["source"], "bundle")
        self.assertTrue(res[1]["message"])

    def test_큰_번들은_청크로_나뉘어_올라간다(self):
        c = self.client()
        blob = mlp(1, hidden=1024)                                      # 약 190KB: 청크(32KiB) 여섯 개, 연산량은 등록 기준 안
        self.assertGreater(len(blob), 3 * 32768, "여러 청크가 되도록")
        seen = []
        assert c.lobby.upload_many([(1, blob)])
        end = time.monotonic() + 40
        while c.lobby.batch["state"] == "running" and time.monotonic() < end:
            c.session.poll()
            up = c.lobby.snapshot()["upload"]
            if up:
                seen.append((up["state"], up["sent"], up["chunks"]))
            time.sleep(0.005)
        self.assertEqual(c.lobby.batch["state"], "done")
        self.assertTrue(c.lobby.batch["results"][0]["ok"])
        self.assertGreater(c.lobby.snapshot()["upload"]["chunks"], 3)
        self.assertTrue(any(s == "sending" for s, _, _ in seen) or any(s == "checking" for s, _, _ in seen), "진행 상태가 보였다")
        self.assertEqual(c.lobby.snapshot()["models"][0]["size"], len(blob))

    def test_올리는_중에_다른_업로드를_시작할_수_없다(self):
        c = self.client()
        assert c.lobby.upload_many([(1, mlp(1))])
        self.assertFalse(c.lobby.upload_many([(2, mlp(2))]))
        self.assertIn("올리는 중", c.lobby.snapshot()["notice"]["text"])
        c.wait(lambda: c.lobby.batch["state"] != "running", what="첫 업로드")

    def test_잘못된_칸과_빈_입력은_보내지_않고_칸별_실패로_기록한다(self):
        c = self.client()
        res = c.upload([(0, mlp(1)), (4, mlp(1)), (1, b"")])
        self.assertEqual({s: r["code"] for s, r in res.items()}, {0: "bad_slot", 4: "bad_slot", 1: "invalid_size"})
        self.assertEqual(c.lobby.snapshot()["models"], [])

    def test_칸을_지운다(self):
        c = self.client()
        c.upload([(1, mlp(1)), (2, mlp(2))])
        self.assertTrue(c.lobby.delete_model(1))
        c.wait(lambda: [m["slot"] for m in c.lobby.snapshot()["models"]] == [2], what="칸 지우기")
        self.assertIn("1번 칸", c.lobby.snapshot()["notice"]["text"])
        self.assertFalse(c.lobby.delete_model(7))

    def test_다시_접속해도_대표_모델은_서버에_남아_있다(self):
        c = self.client()
        c.upload([(2, mlp(3, name="남는 모델"))])
        c.close()
        again = Client(self, c.name)
        self.addCleanup(again.close)
        self.assertEqual([(m["slot"], m["name"]) for m in again.lobby.snapshot()["models"]], [(2, "남는 모델")])

    def test_연결이_끊기면_진행_중인_업로드는_실패로_기록한다(self):
        blob = mlp(1, hidden=1024)
        d = self.client()
        assert d.lobby.upload_many([(1, blob), (2, blob)])
        d.lobby.disconnected("connection_closed")                    # 로비에 연결 끊김을 알린다 (로그아웃은 로비를 비우므로 따로 확인한다)
        snap = d.lobby.snapshot()
        self.assertEqual(snap["batch"]["state"], "aborted")
        self.assertEqual([r["slot"] for r in snap["batch"]["results"]], [1], "남은 칸이 연달아 실패로 기록되지 않는다")
        self.assertFalse(snap["batch"]["results"][0]["ok"])


class RoomAndMatchTests(LobbyTestCase):
    def two_users_with_models(self):
        alice, bob = self.client(), self.client()
        self.assertTrue(alice.upload([(1, mlp(11, name="앨리스1")), (3, mlp(13, name="앨리스3"))])[1]["ok"])
        self.assertTrue(bob.upload([(2, mlp(22, name="밥2"))])[2]["ok"])
        return alice, bob

    def test_방을_만들고_목록에서_찾아_코드로_들어간다(self):
        alice, bob = self.two_users_with_models()
        options = {"models_per_player": 2, "lanes": 6, "bots": ["stander"], "open": True}
        self.assertTrue(alice.lobby.create_room(options, {"weather": "clear", "duration": 5, "track_length": 40}))
        alice.wait(lambda: alice.lobby.room is not None, what="방 만들기")
        room = alice.lobby.room
        self.assertEqual((room["host"], room["state"], room["options"]["lanes"], room["options"]["bots"]), (alice.name, "open", 6, ["stander"]))
        self.assertEqual(room["config"], {"weather": "clear", "duration": 5, "track_length": 40})
        self.assertEqual(len(room["code"]), 6)
        mine = next(m for m in room["members"] if m["id"] == alice.name)
        self.assertEqual((mine["models"], mine["entries"]), ([1, 3], [1]), "가장 낮은 칸의 모델 하나가 자동으로 출전한다")

        bob.lobby.list_rooms()
        bob.wait(lambda: bob.lobby.rooms is not None, what="방 목록")
        self.assertIn(room["code"], [r["code"] for r in bob.lobby.rooms])
        bob.lobby.join_room(room["code"].lower())                     # 대소문자를 구분하지 않는다
        bob.wait(lambda: bob.lobby.room is not None, what="입장")
        alice.wait(lambda: len(alice.lobby.room["members"]) == 2, what="방 사람 수")           # 서버가 알림으로 알려 준다

    def test_출전을_정하고_경기를_하고_리플레이를_받아서_읽는다(self):
        alice, bob = self.two_users_with_models()
        alice.lobby.create_room({"models_per_player": 2, "lanes": 6, "bots": ["stander", "lurcher"], "open": True},
                                {"weather": "clear", "duration": 5, "track_length": 40})
        alice.wait(lambda: alice.lobby.room is not None)
        code = alice.lobby.room["code"]
        bob.lobby.join_room(code)
        bob.wait(lambda: bob.lobby.room is not None)
        alice.lobby.set_entry([1, 3])                                  # 앨리스는 두 모델을 낸다
        alice.wait(lambda: next(m for m in alice.lobby.room["members"] if m["id"] == alice.name)["entries"] == [1, 3], what="출전 변경")
        bob.wait(lambda: len(bob.lobby.room["members"]) == 2 and any(m["entries"] for m in bob.lobby.room["members"] if m["id"] == bob.name),
                 what="밥의 자동 출전")

        self.assertTrue(alice.lobby.start_match())
        for c in (alice, bob):
            c.wait(lambda c=c: c.lobby.snapshot()["match"] and c.lobby.snapshot()["match"]["state"] == "done", timeout=60, what="경기 결과")
        res_a, res_b = alice.lobby.snapshot()["match"]["result"], bob.lobby.snapshot()["match"]["result"]
        self.assertEqual(res_a["match_id"], res_b["match_id"], "참가자 모두에게 같은 결과가 간다")
        names = [u["name"] for u in res_a["units"]]
        self.assertEqual(names, [f"{alice.name}#1", f"{alice.name}#3", bob.name, "꼿꼿이", "쏠림이"], "사람의 모델이 먼저, 봇이 뒤. 한 사람이 둘이면 아이디#칸")
        self.assertEqual(sorted(res_a["ranking"]), [0, 1, 2, 3, 4])
        self.assertEqual(res_a["config"]["duration"], 5.0)

        # 결과 정보는 도착하는 즉시 파일로 저장된다 (경기 기록 목록에는 이 정보가 없어서)
        match_id = res_a["match_id"]
        self.assertTrue(alice.lobby.has_result(match_id))
        self.assertFalse(alice.lobby.has_replay(match_id), "리플레이는 아직 받지 않았다")
        with open(alice.lobby.replay_paths(match_id)[1], encoding="utf-8") as f:
            self.assertEqual(json.load(f)["match_id"], match_id)

        # 리플레이를 받는다 (구간으로, SHA-256 확인, 파일 저장)
        self.assertTrue(bob.lobby.download_replay(match_id))
        bob.wait(lambda: bob.lobby.snapshot()["replay"]["state"] != "downloading", timeout=30, what="리플레이 받기")
        rep = bob.lobby.snapshot()["replay"]
        self.assertEqual(rep["state"], "done", rep)
        self.assertEqual(rep["received"], rep["total"])
        self.assertEqual(rep["total"], res_b["replay_bytes"])
        self.assertTrue(bob.lobby.has_replay(match_id))
        with open(rep["path"], "rb") as f:
            blob = f.read()
        self.assertEqual(len(blob), res_b["replay_bytes"])
        parsed = replay_mod.Replay.from_bytes(blob)                    # sim 이 읽을 수 있다
        self.assertEqual(parsed.pos_cm.shape[1], len(res_b["units"]), "리플레이의 유닛 수가 경기 결과와 같다 (사람 모델 3개 + 봇 2개)")
        self.assertEqual(parsed.pos_cm.shape[1], 5)
        self.assertGreater(parsed.n_frames, 100)                       # 5초, 25Hz

        # 뷰어가 읽는 결과 정보(config, seed, units)가 저장돼 있다
        with open(rep["meta_path"], encoding="utf-8") as f:
            meta = json.load(f)
        self.assertTrue({"config", "seed", "units", "ranking"} <= set(meta), sorted(meta))

        # 결과 정보를 저장해 둔 적이 없는 경기(다른 PC, 다시 접속한 뒤)는 match_info 로 먼저 받아서 저장하고, 이어서 리플레이를 받는다
        os.unlink(alice.lobby.replay_paths(match_id)[1])
        self.assertFalse(alice.lobby.has_result(match_id))
        self.assertTrue(alice.lobby.download_replay(match_id))
        alice.wait(lambda: alice.lobby.snapshot()["replay"]["state"] != "downloading", timeout=30, what="match_info 와 리플레이 받기")
        self.assertEqual(alice.lobby.snapshot()["replay"]["state"], "done", alice.lobby.snapshot()["replay"])
        self.assertTrue(alice.lobby.has_replay(match_id), "결과 정보와 리플레이가 모두 저장돼 화면으로 볼 수 있다")
        with open(alice.lobby.replay_paths(match_id)[1], encoding="utf-8") as f:
            info = json.load(f)
        self.assertEqual((info["match_id"], info["seed"], info["units"]), (match_id, res_a["seed"], res_a["units"]))
        self.assertIn("ended_at", info, "match_info 는 match_result 의 필드에 ended_at 을 더해 준다")

        # 경기 기록
        alice.lobby.list_matches()
        alice.wait(lambda: alice.lobby.matches is not None, what="경기 기록")
        (entry,) = [m for m in alice.lobby.matches if m["match_id"] == match_id]
        self.assertEqual(entry["replay_bytes"], res_a["replay_bytes"])
        self.assertEqual(entry["winner"], names[res_a["ranking"][0]])

    def test_방_규칙을_어기면_서버의_이유를_한국어로_알린다(self):
        alice, bob = self.two_users_with_models()
        alice.lobby.create_room({"lanes": 99})
        alice.wait(lambda: (alice.lobby.snapshot()["notice"] or {}).get("kind") == "error", what="lanes 오류")
        self.assertIn("라인 수", alice.lobby.snapshot()["notice"]["text"])
        self.assertIsNone(alice.lobby.room, "옵션이 틀리면 방이 만들어지지 않는다")

        alice.lobby.create_room({"open": False})                       # 닫힌 방
        alice.wait(lambda: alice.lobby.room is not None)
        bob.lobby.join_room(alice.lobby.room["code"])
        bob.wait(lambda: (bob.lobby.snapshot()["notice"] or {}).get("kind") == "error", what="닫힌 방")
        self.assertIn("열려 있지 않은 방", bob.lobby.snapshot()["notice"]["text"])

        alice.lobby.set_entry([2])                                     # 앨리스에게는 2번 칸에 모델이 없다
        alice.wait(lambda: "2번 칸" in (alice.lobby.snapshot()["notice"] or {}).get("text", ""), what="no_model_in_slot")

    def test_방_옵션은_바꿀_수_없고_경기_설정만_바꿀_수_있다(self):
        alice, _ = self.two_users_with_models()
        alice.lobby.create_room({"lanes": 4})
        alice.wait(lambda: alice.lobby.room is not None)
        alice.lobby._request({"type": "room_set", "options": {"lanes": 8}})          # UI 에는 없는 요청이지만 서버의 규칙을 확인한다
        alice.wait(lambda: "방 옵션은 방을 만든 뒤에 바꿀 수 없습니다" in (alice.lobby.snapshot()["notice"] or {}).get("text", ""), what="options_locked")
        alice.lobby.set_config({"weather": "rain", "duration": 10})
        alice.wait(lambda: alice.lobby.room["config"].get("weather") == "rain", what="설정 변경")
        self.assertEqual(alice.lobby.room["options"]["lanes"], 4)

    def test_같은_모델도_한_방에서_여러_번_낼_수_있다(self):
        """사용자 결정(C-32): 내용이 같은 모델을 다른 사람과 함께, 또 내 두 칸으로 내도 된다. 진짜 서버와 워커로 경기까지 한다."""
        alice, bob = self.client(), self.client()
        same = mlp(5, name="같은 모델")
        alice.upload([(1, same), (2, same)])                           # 이름과 세대가 같고 내용도 같다
        bob.upload([(1, same)])
        alice.lobby.create_room({"open": True, "models_per_player": 2, "lanes": 6}, {"weather": "clear", "duration": 5, "track_length": 40})
        alice.wait(lambda: alice.lobby.room is not None)
        bob.lobby.join_room(alice.lobby.room["code"])

        def entries(c):
            return {m["id"]: m["entries"] for m in c.lobby.room["members"]} if c.lobby.room else {}
        bob.wait(lambda: entries(bob).get(bob.name) == [1] and entries(bob).get(alice.name) == [1], what="같은 모델이어도 들어올 때의 기본 출전")  # 예전에는 비었다
        alice.lobby.set_entry([1, 2])                                  # 내 두 칸도 같은 모델이다
        alice.wait(lambda: entries(alice).get(alice.name) == [1, 2], what="같은 모델 두 칸 출전")
        self.assertTrue(alice.lobby.start_match())
        for c in (alice, bob):
            c.wait(lambda c=c: c.lobby.snapshot()["match"] and c.lobby.snapshot()["match"]["state"] == "done", timeout=60, what="경기 결과")
        names = [u["name"] for u in alice.lobby.snapshot()["match"]["result"]["units"]]
        self.assertEqual(names[:3], [f"{alice.name}#1", f"{alice.name}#2", bob.name])
        self.assertNotEqual((alice.lobby.snapshot()["notice"] or {}).get("kind"), "error", alice.lobby.snapshot()["notice"])

    def test_나가면_다른_사람에게_알려지고_방장이_넘어간다(self):
        alice, bob = self.two_users_with_models()
        alice.lobby.create_room({"open": True})
        alice.wait(lambda: alice.lobby.room is not None)
        bob.lobby.join_room(alice.lobby.room["code"])
        bob.wait(lambda: bob.lobby.room is not None)
        alice.wait(lambda: len(alice.lobby.room["members"]) == 2)
        alice.lobby.leave_room()
        alice.wait(lambda: alice.lobby.room is None, what="방 나가기")
        bob.wait(lambda: bob.lobby.room and bob.lobby.room["host"] == bob.name, what="방장 교체")

    def test_연결이_끊기면_다른_사람의_방에서_빠진다(self):
        alice, bob = self.two_users_with_models()
        alice.lobby.create_room({"open": True})
        alice.wait(lambda: alice.lobby.room is not None)
        bob.lobby.join_room(alice.lobby.room["code"])
        bob.wait(lambda: bob.lobby.room is not None)
        alice.wait(lambda: len(alice.lobby.room["members"]) == 2)
        bob.session.logout()
        alice.wait(lambda: [m["id"] for m in alice.lobby.room["members"]] == [alice.name], what="밥이 빠짐")

    def test_없는_경기의_리플레이는_실패로_알린다(self):
        alice = self.client()
        self.assertTrue(alice.lobby.download_replay("deadbeef"))
        alice.wait(lambda: alice.lobby.snapshot()["replay"]["state"] == "failed", what="리플레이 실패")
        rep = alice.lobby.snapshot()["replay"]
        self.assertEqual(rep["code"], "no_such_match")
        self.assertIn("그 경기 기록이 없습니다", rep["message"])
        self.assertFalse(os.path.exists(alice.lobby.replay_paths("deadbeef")[0]), "실패하면 파일을 남기지 않는다")

    def test_연결이_없으면_요청을_보내지_않고_알린다(self):
        alice = self.client()
        alice.session.logout()
        self.assertFalse(alice.lobby.create_room({"lanes": 4}))
        self.assertIn("연결되어 있지 않습니다", alice.lobby.snapshot()["notice"]["text"])


if __name__ == "__main__":
    unittest.main()
