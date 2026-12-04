"""로비 + **진짜 경기 워커** 종단 시험: 실제 모델 번들을 올리고, 방에서 경기를 하고, 리플레이를 받아 읽는다.
워커 의존성(numpy, mujoco, wasmtime)이 있는 환경에서만 돈다. 없으면 건너뛴다:

    /opt/machinemusume/worker-venv/bin/python -I -m unittest discover -s tests -p "test_lobby_e2e.py"

워커는 worker_main.py 를 프로세스로 띄운다(시스템 서비스의 격리는 걸리지 않는다. 그건 배포 뒤에 서버 PC에서 따로 확인한다).
"""
import base64
import hashlib
import os
import subprocess
import sys
import tempfile
import time
import unittest

import support
from support import RunningServer
from hub import Config

_WORKER_DIR = os.path.join(support.SERVER_DIR, "worker")
if _WORKER_DIR not in sys.path:
    sys.path.insert(0, _WORKER_DIR)

try:
    import testbundles as tb
    from sim.replay import Replay
    HAVE_DEPS, WHY = True, ""
except ImportError as e:
    HAVE_DEPS, WHY = False, f"워커 의존성이 없다: {e}"

needs_deps = unittest.skipUnless(HAVE_DEPS and sys.platform.startswith("linux"), WHY or "워커는 리눅스 전용이다")
_counter = iter(range(1, 10 ** 6))


def uid():
    return f"e2e_{next(_counter)}"


@needs_deps
class RealWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="mme2e-")
        cls.sock = os.path.join(cls.tmp.name, "w.sock")
        cls.proc = subprocess.Popen([sys.executable, "-I", "-X", "utf8", "-u", os.path.join(_WORKER_DIR, "worker_main.py"), "--socket", cls.sock],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        deadline = time.time() + 20
        while time.time() < deadline and not os.path.exists(cls.sock) and cls.proc.poll() is None:
            time.sleep(0.05)
        if cls.proc.poll() is not None:
            out = cls.proc.stdout.read()
            cls.tmp.cleanup()
            raise RuntimeError(f"워커가 시작하지 못했다: {out}")
        cfg = Config(max_conns_per_addr=64, max_conns=128, create_limit=1000, fail_limit=1000, max_errors=1000)
        cls.srv = RunningServer(cfg, tls=False, worker_socket=cls.sock).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()
        cls.proc.terminate()
        try:
            cls.proc.wait(10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.proc.wait()
        cls.proc.stdout.close()
        cls.tmp.cleanup()

    def login(self):
        c = self.srv.client()
        self.addCleanup(c.close)
        c.recv()
        c.name = uid()
        self.assertEqual(c.login(c.name, "Password-1")["type"], "login_ok")
        return c

    def test_번들_검사_결과가_그대로_전달된다(self):
        c = self.login()
        r = c.upload_model(tb.mlp_bundle(name="진짜모델"))
        self.assertEqual((r["type"], r["name"], r["obs_dim"], r["act_dim"], r["replaced"]), ("model_stored", "진짜모델", tb.OBS_DIM, tb.ACT_DIM, False))
        self.assertGreater(r["max_fuel_per_step"], 0)
        wrong = c.upload_model(tb.wrong_dims_bundle())
        self.assertEqual((wrong["type"], wrong["source"], wrong["code"]), ("model_rejected", "runner", "dim_mismatch"))
        junk = c.upload_model("zip 이 아니다".encode("utf-8") * 100)
        self.assertEqual((junk["type"], junk["source"]), ("model_rejected", "bundle"))
        spin = c.upload_model(tb.spin_bundle())
        self.assertEqual(spin["type"], "model_rejected")  # 무한 루프는 연산량 한도에서 걸린다
        self.assertEqual([m["name"] for m in c.request({"type": "model_info"})["models"]], ["진짜모델"])  # 거절된 업로드는 저장된 모델을 건드리지 않는다

    def test_업로드부터_리플레이까지(self):
        alice, bob = self.login(), self.login()
        self.assertEqual(alice.upload_model(tb.good_bundle(0.3, "앨리스"))["type"], "model_stored")
        self.assertEqual(bob.upload_model(tb.mlp_bundle(name="밥"))["type"], "model_stored")
        code = alice.request({"type": "room_create", "config": {"duration": 5, "track_length": 40, "weather": "rain"}, "options": {"open": True}})["code"]
        bob.request({"type": "room_join", "code": code})
        alice.request({"type": "room_start"})
        started = alice.wait_for("match_started")
        results = [c.wait_for("match_result", timeout=90) for c in (alice, bob)]
        r = results[0]
        self.assertEqual((r["seed"], r["users"]), (started["seed"], started["users"]))
        self.assertEqual(r["match_id"], results[1]["match_id"])
        self.assertEqual(sorted(r["ranking"]), [0, 1])  # 라인 번호
        self.assertEqual([(u["lane"], u["user"], u["slot"], u["name"]) for u in r["units"]], [(0, alice.name, 1, alice.name), (1, bob.name, 1, bob.name)])  # 라인 이름은 아이디
        self.assertEqual((r["config"]["weather"], r["config"]["duration"], r["config"]["track_length"]), ("rain", 5.0, 40.0))
        self.assertGreater(r["replay_bytes"], 1000)
        for c in (alice, bob):
            data = c.download_replay(r["match_id"])  # SHA-256 은 download_replay 가 확인한다
            self.assertEqual(len(data), r["replay_bytes"])
            rep = Replay.from_bytes(data)  # 클라이언트가 그리는 것과 같은 형식으로 읽힌다
            self.assertEqual((rep.hz, rep.pos_cm.shape[1]), (25, 2))
            self.assertGreater(rep.n_frames, 50)

    def test_한_사람이_여러_모델을_내고_봇과_함께_뛴다(self):
        alice, bob = self.login(), self.login()
        self.assertEqual(alice.upload_model(tb.good_bundle(0.3, "앨리스1"), slot=1)["type"], "model_stored")
        self.assertEqual(alice.upload_model(tb.mlp_bundle(name="앨리스3", seed=3), slot=3)["type"], "model_stored")
        self.assertEqual(bob.upload_model(tb.good_bundle(0.1, "밥"))["type"], "model_stored")
        code = alice.request({"type": "room_create", "config": {"duration": 5, "track_length": 40},
                              "options": {"open": True, "models_per_player": 2, "bots": ["stander", "limp"]}})["code"]
        bob.request({"type": "room_join", "code": code})
        self.assertEqual(alice.request({"type": "room_entry", "slots": [3, 1]})["members"][0]["entries"], [1, 3])
        alice.request({"type": "room_start"})
        r = bob.wait_for("match_result", timeout=90)
        self.assertEqual([(u["lane"], u["name"], u["user"], u["slot"], u["bot_id"]) for u in r["units"]],
                         [(0, f"{alice.name}#1", alice.name, 1, ""), (1, f"{alice.name}#3", alice.name, 3, ""), (2, bob.name, bob.name, 1, ""),
                          (3, "꼿꼿이", "", 0, "stander"), (4, "흐물이", "", 0, "limp")])  # 이름은 진짜 sim.rules 의 라인 이름이다
        self.assertEqual((sorted(r["ranking"]), r["options"]["lanes"], r["options"]["bots"]), ([0, 1, 2, 3, 4], 8, ["stander", "limp"]))
        replay = Replay.from_bytes(bob.download_replay(r["match_id"]))
        self.assertEqual(replay.pos_cm.shape[1], 5)  # 리플레이에 봇까지 모두 들어 있다
        winner = r["units"][r["ranking"][0]]["name"]
        self.assertEqual(alice.request({"type": "match_list"})["matches"][0]["winner"], winner)

    def test_봇만_있어도_경기가_된다(self):
        alice = self.login()
        self.assertEqual(alice.request({"type": "room_create", "config": {"duration": 5, "track_length": 40}, "options": {"bots": ["lurcher", "folder"]}})["type"], "room_state")
        self.assertEqual(alice.request({"type": "room_start"})["type"], "room_start_ok")  # 모델이 없어도 봇만으로 시작된다
        r = alice.wait_for("match_result", timeout=90)
        self.assertEqual([u["bot_id"] for u in r["units"]], ["lurcher", "folder"])
        self.assertTrue(all(u["user"] == "" for u in r["units"]))

    def test_sim_이_아는_날씨와_봇이_로비의_목록과_같다(self):
        """로비는 sim 을 불러오지 못해서 같은 목록을 따로 갖는다. 실제 sim 을 불러올 수 있는 이 환경에서 직접 대조한다."""
        import lobby
        from sim import bots
        from sim.arena import WEATHERS
        from sim.rules import DEFAULT_LANES, MAX_REPRESENTATIVE_MODELS, MODELS_PER_PLAYER_MAX, MODELS_PER_PLAYER_MIN, ROOM_KINDS, RoomOptions
        import models
        self.assertEqual(sorted(lobby.KNOWN_WEATHERS), sorted(WEATHERS))
        self.assertEqual(list(lobby.KNOWN_BOTS), list(bots.ids()))
        self.assertTrue(set(lobby.ROOM_KINDS) <= set(ROOM_KINDS))  # 서버에는 사설방만 있다
        self.assertEqual(lobby.DEFAULT_LANES, DEFAULT_LANES)
        self.assertEqual(lobby.DEFAULT_OPTIONS, RoomOptions().to_dict())  # 기본 옵션이 같다
        self.assertEqual(lobby.MODELS_PER_PLAYER, (MODELS_PER_PLAYER_MIN, MODELS_PER_PLAYER_MAX))
        self.assertEqual(models.SLOTS, tuple(range(1, MAX_REPRESENTATIVE_MODELS + 1)))

    def test_등록_기준을_넘는_모델은_거절하고_세대와_지문이_전달된다(self):
        from sdk import bundle
        c = self.login()
        heavy = c.upload_model(tb.burn_bundle(400_000))  # 경기 중 한도(5,000,000) 안이지만 등록 기준(1,000,000)은 넘는다
        self.assertEqual((heavy["type"], heavy["source"], heavy["code"]), ("model_rejected", "runner", "too_heavy"))
        base = tb.good_bundle(0.3, "원본")
        r1 = c.upload_model(base, slot=1)
        r2 = c.upload_model(bundle.bump_generation(base, by=7), slot=2)  # 같은 모델의 세대만 올린 번들
        self.assertEqual((r1["generation"], r2["generation"]), (0, 7))
        self.assertEqual(r1["fingerprint"], r2["fingerprint"])  # 세대가 올라도 같은 모델이다
        self.assertNotEqual(r1["sha256"], r2["sha256"])
        self.assertEqual(c.upload_model(tb.good_bundle(0.31, "원본"), slot=3)["fingerprint"] != r1["fingerprint"], True)
        # 지문이 같은 두 칸(1, 2)도 방은 막지 않는다(사용자 결정, C-32: 같은 모델도 여러 번 낼 수 있다)
        self.assertEqual([m["slot"] for m in c.request({"type": "model_info"})["models"]], [1, 2, 3])
        c.request({"type": "room_create", "options": {"models_per_player": 3}})
        self.assertEqual(c.request({"type": "room_entry", "slots": [1, 2]})["type"], "room_state")
        self.assertEqual(c.request({"type": "room_entry", "slots": [1, 2, 3]})["type"], "room_state")
        self.assertEqual(c.request({"type": "room_entry", "slots": [2, 2]})["code"], "duplicate_entry")  # 같은 칸 두 번만 안 된다

    def test_같은_모델을_다른_사람이_내도_함께_경기한다(self):
        from sdk import bundle
        alice, bob = self.login(), self.login()
        shared = tb.good_bundle(0.25, "공유")
        self.assertEqual(alice.upload_model(shared)["type"], "model_stored")
        self.assertEqual(bob.upload_model(bundle.bump_generation(shared, by=3))["type"], "model_stored")  # 세대만 다른 같은 모델
        code = alice.request({"type": "room_create", "config": {"duration": 5, "track_length": 40}, "options": {"open": True}})["code"]
        self.assertEqual(bob.request({"type": "room_join", "code": code})["members"][1]["entries"], [1])  # 같은 모델이어도 기본 출전이 비지 않는다
        self.assertEqual(bob.request({"type": "room_entry", "slots": [1]})["type"], "room_state")
        alice.request({"type": "room_start"})
        r = bob.wait_for("match_result", timeout=30)  # 진짜 워커가 같은 모델 둘로 끝까지 달린다
        self.assertEqual([(u["user"], u["slot"]) for u in r["units"] if u["user"]], [(alice.name, 1), (bob.name, 1)])

    def test_내_대표_모델을_구간으로_되받는다(self):
        """model_get(C-32): 올린 바이트가 그대로 돌아오고, 남의 모델은 받을 수 없고, 범위와 칸 오류가 규칙대로 온다."""
        alice, bob = self.login(), self.login()
        blob = tb.good_bundle(0.3, "되받을 모델")
        stored = alice.upload_model(blob, slot=2)
        self.assertEqual(stored["type"], "model_stored")
        got, first, requests = b"", None, 0
        step = len(blob) // 4 + 1
        while True:  # 번들의 1/4 쯤 되는 작은 구간으로 여러 번 받는다
            m = alice.request({"type": "model_get", "slot": 2, "offset": len(got), "length": step})
            self.assertEqual((m["type"], m["slot"], m["offset"]), ("model_chunk", 2, len(got)), m)
            self.assertEqual("sha256" in m, len(got) == 0)  # 전체 해시는 첫 구간에만
            first, requests = first or m, requests + 1
            got += base64.b64decode(m["data"])
            if m["eof"]:
                break
        self.assertGreater(requests, 1)
        self.assertEqual((got, first["total"], first["sha256"]), (blob, len(blob), stored["sha256"]))
        self.assertEqual(first["sha256"], hashlib.sha256(blob).hexdigest())
        whole = alice.request({"type": "model_get", "slot": 2})  # offset 과 length 를 안 주면 처음부터 한 구간
        self.assertEqual(base64.b64decode(whole["data"]), blob[:32768])

        self.assertEqual(alice.request({"type": "model_get", "slot": 1})["code"], "no_model_in_slot")  # 빈 칸
        self.assertEqual(alice.request({"type": "model_get", "slot": 4})["code"], "bad_slot")
        bad = alice.request({"type": "model_get", "slot": 2, "offset": len(blob)})
        self.assertEqual((bad["code"], bad["total"]), ("bad_range", len(blob)))
        self.assertEqual(alice.request({"type": "model_get", "slot": 2, "length": 32769})["code"], "bad_range")
        self.assertEqual(bob.request({"type": "model_get", "slot": 2})["code"], "no_model_in_slot")  # 남의 칸은 보이지 않는다
        self.assertEqual(alice.request({"type": "model_delete", "slot": 2})["existed"], True)
        self.assertEqual(alice.request({"type": "model_get", "slot": 2})["code"], "no_model_in_slot")  # 지운 뒤에는 받을 수 없다

    def test_규칙을_어긴_모델은_그_유닛만_실격이고_경기는_계속된다(self):
        alice, bob = self.login(), self.login()
        # NaN 을 내는 모델은 업로드 검사를 통과하지만(위반으로 세고 0 으로 바꾼다), 연산량을 터뜨리는 모델은 검사에서 걸린다.
        self.assertEqual(alice.upload_model(tb.nan_bundle())["type"], "model_stored")
        self.assertEqual(bob.upload_model(tb.good_bundle(0.3, "정상"))["type"], "model_stored")
        code = alice.request({"type": "room_create", "config": {"duration": 5, "track_length": 40}, "options": {"open": True}})["code"]
        bob.request({"type": "room_join", "code": code})
        alice.request({"type": "room_start"})
        r = bob.wait_for("match_result", timeout=90)
        by_user = {u["user"]: u for u in r["units"]}
        self.assertGreater(by_user[alice.name]["violations"], 0)
        self.assertEqual(len(r["ranking"]), 2)


if __name__ == "__main__":
    unittest.main()
