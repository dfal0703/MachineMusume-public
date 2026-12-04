"""로비 통합 테스트: 실제 TCP 로 서버를 띄우고, 경기 워커는 가짜(support.FakeRaceWorker)로 둔다.
대표 모델 업로드 -> 방 -> 경기 -> 리플레이 받기까지의 전체 흐름과, 워커가 느리거나 죽었을 때, 연결이 끊겼을 때를 본다.
진짜 워커와의 시험은 test_lobby_e2e.py (워커 의존성이 있는 환경에서만 돈다). 실행: python3 -m unittest discover -s tests
"""
import hashlib
import os
import sys
import tempfile
import time
import unittest

import support
from support import FakeRaceWorker, RunningServer
from hub import Config

needs_unix = unittest.skipIf(sys.platform == "win32", "워커와는 Unix 소켓으로 통신한다 (리눅스 전용)")
_counter = iter(range(1, 10 ** 6))


def uid():
    return f"lobby_{next(_counter)}"


def roomy_config(**kw):
    base = dict(max_conns_per_addr=64, max_conns=128, create_limit=1000, fail_limit=1000, max_errors=1000)
    base.update(kw)
    return Config(**base)


def good(name="모델", pad=0, body=None):
    """가짜 워커가 받아들이는 번들 (첫 4바이트 GOOD, 이름, 널, 본문). 본문이 같으면 같은 모델이다(이름이 달라도). 본문은 기본으로 이름이라
    이름이 다르면 다른 모델이다."""
    return b"GOOD" + name.encode("utf-8") + b"\0" + (name.encode("utf-8") if body is None else body) + b"x" * pad


def store_slow_model(srv, user, tail):
    """가짜 워커가 경기를 느리게 하는(SLOW) 모델을 서버 저장소에 바로 넣는다."""
    srv.models.put(user, 1, b"SLOW" + tail, {"name": "m", "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 1,
                                            "fingerprint": hashlib.sha256(user.encode()).hexdigest()}, 0.0)


class LobbyCase(unittest.TestCase):
    """서버(+가짜 워커)를 한 번 띄우고 시험마다 새 사용자로 접속한다."""

    server_kw = {}

    @classmethod
    def setUpClass(cls):
        cls.worker = FakeRaceWorker().start()
        cls.srv = RunningServer(roomy_config(**cls.server_kw), tls=False, worker_socket=cls.worker.path).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()
        cls.worker.stop()

    def login(self, name=None):
        name = name or uid()
        c = self.srv.client()
        self.addCleanup(c.close)
        c.recv()  # hello
        self.assertEqual(c.login(name, "Password-1")["type"], "login_ok")
        c.name = name
        return c

    def player(self, bundle=None):
        """로그인하고 대표 모델까지 올린 사용자."""
        c = self.login()
        reply = c.upload_model(bundle or good(c.name))
        self.assertEqual(reply["type"], "model_stored", reply)
        return c


@needs_unix
class UploadTests(LobbyCase):
    def test_올리면_저장되고_정보를_볼_수_있다(self):
        c = self.login()
        self.assertEqual(c.request({"type": "model_info"}), {"type": "model_info", "slots": [1, 2, 3], "models": [], "rid": 1})
        blob = good("내모델", pad=100_000)  # 청크 4개
        r = c.upload_model(blob, slot=2)
        self.assertEqual((r["type"], r["slot"], r["replaced"], r["name"], r["size"], r["obs_dim"], r["act_dim"]), ("model_stored", 2, False, "내모델", len(blob), 38, 10))
        self.assertEqual(r["sha256"], hashlib.sha256(blob).hexdigest())
        info = c.request({"type": "model_info"})["models"]
        self.assertEqual([(m["slot"], m["name"], m["size"], m["sha256"]) for m in info], [(2, "내모델", len(blob), r["sha256"])])
        self.assertEqual(self.srv.models.get_blob(c.name, 2), blob)  # 서버가 올린 그대로 갖고 있다

    def test_세_칸에_따로_올리고_같은_칸만_덮어쓴다(self):
        c = self.login()
        for slot in (3, 1, 2):
            r = c.upload_model(good(f"칸{slot}", pad=slot), slot=slot)
            self.assertEqual((r["type"], r["slot"], r["replaced"]), ("model_stored", slot, False))
        self.assertEqual([(m["slot"], m["name"]) for m in c.request({"type": "model_info"})["models"]], [(1, "칸1"), (2, "칸2"), (3, "칸3")])
        r = c.upload_model(good("새칸2", pad=50), slot=2)
        self.assertEqual((r["replaced"], r["name"]), (True, "새칸2"))
        self.assertEqual([self.srv.models.get_blob(c.name, s) for s in (1, 2, 3)], [good("칸1", pad=1), good("새칸2", pad=50), good("칸3", pad=3)])
        self.assertEqual(c.upload_model(good(), slot=4)["code"], "bad_slot")  # 칸은 1~3
        self.assertEqual(c.upload_model(good(), slot=0)["code"], "bad_slot")
        self.assertEqual(self.srv.models.slots(c.name), [1, 2, 3])

    def test_워커로_검증한다(self):
        c = self.login()
        c.upload_model(good("확인용"))
        header, blobs = self.worker.requests[-1]
        self.assertEqual((header["type"], header["sim"], blobs), ("validate_bundle", "race", [good("확인용")]))

    def test_검사에서_거절되면_이유를_알려_주고_이전_모델은_그대로(self):
        c = self.player(good("원래것"))
        before = self.srv.models.get_blob(c.name, 1)
        for tag, source, code in ((b"BAD!", "bundle", "not_a_bundle"), (b"RUNR", "runner", "dim_mismatch")):
            r = c.upload_model(tag + b"zzz")
            self.assertEqual((r["type"], r["slot"], r["source"], r["code"]), ("model_rejected", 1, source, code))
        self.assertEqual(self.srv.models.get_blob(c.name, 1), before)

    def test_워커가_밀려_있거나_끊기면_일시적_오류로_알린다(self):
        c = self.login()
        r = c.upload_model(b"BUSY....")
        self.assertEqual((r["type"], r["code"], r["worker_code"]), ("error", "worker_failed", "queue_full"))
        r = c.upload_model(b"DROP....")
        self.assertEqual((r["type"], r["code"]), ("error", "worker_failed"))
        self.assertEqual(r["worker_code"], "closed")
        self.assertFalse(self.srv.models.has(c.name, 1))
        self.assertEqual(c.upload_model(good())["type"], "model_stored")  # 그 뒤에도 정상으로 쓸 수 있다

    def test_체크섬이_틀리면_취소된다(self):
        c = self.login()
        r = c.upload_model(good(pad=5000), corrupt_hash=True)
        self.assertEqual((r["type"], r["code"]), ("error", "checksum_mismatch"))
        self.assertEqual(c.request({"type": "model_upload_end"})["code"], "no_upload")
        self.assertFalse(self.srv.models.has(c.name, 1))
        self.assertEqual(c.upload_model(good())["type"], "model_stored")

    def test_잘못된_청크는_업로드를_취소한다(self):
        c = self.login()
        c.request({"type": "model_upload_begin", "slot": 1, "size": 100, "sha256": "a" * 64})
        c.send({"type": "model_upload_chunk", "seq": 5, "data": "AAAA"})
        e = c.recv()
        self.assertEqual((e["type"], e["code"]), ("error", "bad_chunk"))
        self.assertEqual(c.request({"type": "model_upload_cancel"})["code"], "no_upload")

    def test_크기_한도(self):
        c = self.login()
        for size in (0, 16 * 1024 * 1024 + 1):
            self.assertEqual(c.request({"type": "model_upload_begin", "slot": 1, "size": size, "sha256": "a" * 64})["code"], "invalid_size")

    def test_16MiB_번들도_올라간다(self):
        c = self.login()
        blob = good(pad=16 * 1024 * 1024 - len(good()))
        self.assertEqual(len(blob), 16 * 1024 * 1024)
        t0 = time.perf_counter()
        r = c.upload_model(blob)
        self.assertEqual((r["type"], r["size"]), ("model_stored", 16 * 1024 * 1024))
        self.assertLess(time.perf_counter() - t0, 30.0)
        self.assertEqual(hashlib.sha256(self.srv.models.get_blob(c.name, 1)).hexdigest(), hashlib.sha256(blob).hexdigest())

    def test_삭제는_그_칸만(self):
        c = self.player()
        c.upload_model(good("둘째"), slot=2)
        r = c.request({"type": "model_delete", "slot": 1})
        self.assertEqual((r["type"], r["slot"], r["existed"]), ("model_deleted", 1, True))
        self.assertEqual(c.request({"type": "model_delete", "slot": 1})["existed"], False)
        self.assertEqual([m["slot"] for m in c.request({"type": "model_info"})["models"]], [2])
        self.assertEqual(c.request({"type": "model_delete"})["code"], "bad_slot")

    def test_서버_전체_저장_용량이_차면_새_업로드를_거절한다(self):
        with RunningServer(roomy_config(max_total_model_bytes=300), tls=False, worker_socket=self.worker.path) as srv:
            c = srv.client()
            self.addCleanup(c.close)
            c.recv()
            c.login(uid(), "Password-1")
            self.assertEqual(c.upload_model(good(pad=100), slot=1)["type"], "model_stored")
            self.assertEqual(c.upload_model(good(pad=100), slot=2)["type"], "model_stored")
            r = c.upload_model(good(pad=100), slot=3)  # 세 번째는 300 을 넘는다
            self.assertEqual((r["type"], r["code"]), ("error", "storage_full"))
            self.assertEqual(c.upload_model(good(pad=50), slot=1)["type"], "model_stored")  # 덮어쓰면 옛 크기가 빠진다
            self.assertEqual(c.request({"type": "model_delete", "slot": 2})["existed"], True)  # 지우면 다시 공간이 난다
            self.assertEqual(c.upload_model(good(pad=100), slot=3)["type"], "model_stored")

    def test_취소(self):
        c = self.login()
        c.request({"type": "model_upload_begin", "slot": 1, "size": 10, "sha256": "a" * 64})
        self.assertEqual(c.request({"type": "model_upload_cancel"})["type"], "model_upload_cancelled")
        self.assertEqual(c.request({"type": "model_upload_begin", "slot": 1, "size": 10, "sha256": "a" * 64})["type"], "model_upload_ready")

    def test_연결이_끊기면_업로드_자리가_난다(self):
        users = [self.login() for _ in range(4)]  # 동시 업로드 한도 4
        for u in users:
            self.assertEqual(u.request({"type": "model_upload_begin", "slot": 1, "size": 10, "sha256": "a" * 64})["type"], "model_upload_ready")
        fifth = self.login()
        self.assertEqual(fifth.request({"type": "model_upload_begin", "slot": 1, "size": 10, "sha256": "a" * 64})["code"], "uploads_busy")
        users[0].close()
        deadline = time.time() + 5
        while time.time() < deadline:
            r = fifth.request({"type": "model_upload_begin", "slot": 1, "size": 10, "sha256": "a" * 64})
            if r["type"] == "model_upload_ready":
                break
            time.sleep(0.05)
        self.assertEqual(r["type"], "model_upload_ready")

    def test_검증하는_동안에도_ping에_답한다(self):
        slow = FakeRaceWorker(slow_seconds=1.0).start()
        self.addCleanup(slow.stop)
        with RunningServer(roomy_config(), tls=False, worker_socket=slow.path) as srv:
            c = srv.client()
            self.addCleanup(c.close)
            c.recv()
            c.login(uid(), "Password-1")
            blob = b"SLOW" + b"x" * 50
            c.send({"type": "model_upload_begin", "slot": 1, "size": len(blob), "sha256": hashlib.sha256(blob).hexdigest(), "rid": 1})
            c.recv()
            import base64
            c.send({"type": "model_upload_chunk", "seq": 0, "data": base64.b64encode(blob).decode()})
            c.send({"type": "model_upload_end", "rid": 2})
            self.assertEqual(c.request({"type": "ping"})["type"], "pong")  # 검증이 끝나기 전에 응답한다
            r = c.wait_for("model_stored", timeout=10)
            self.assertEqual(r["rid"], 2)


@needs_unix
class WithoutWorkerTests(unittest.TestCase):
    def test_워커가_없으면_검증과_경기가_worker_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            with RunningServer(roomy_config(), tls=False, worker_socket=os.path.join(tmp, "none.sock")) as srv:
                c = srv.client()
                self.addCleanup(c.close)
                c.recv()
                c.login(uid(), "Password-1")
                self.assertEqual(c.upload_model(good())["code"], "worker_unavailable")
                self.assertEqual(c.request({"type": "room_create"})["type"], "room_state")
                self.assertEqual(c.request({"type": "room_start"})["code"], "empty_lineup")  # 낼 모델이 없으니 워커까지 가지 않는다
                self.assertEqual(srv.models.count(), 0)

    def test_로비를_켜지_않은_서버는_모르는_종류로_답한다(self):
        with RunningServer(roomy_config(), tls=False) as srv:
            c = srv.client()
            self.addCleanup(c.close)
            c.recv()
            c.login(uid(), "Password-1")
            self.assertEqual(c.request({"type": "room_create"})["code"], "unknown_type")


@needs_unix
class RoomAndMatchTests(LobbyCase):
    def two_in_room(self, config=None, options=None):
        alice, bob = self.player(), self.player()
        r = alice.request({"type": "room_create", **({"config": config} if config else {}), "options": {"open": True, **(options or {})}})
        self.assertEqual((r["type"], r["host"], r["state"]), ("room_state", alice.name, "open"))
        j = bob.request({"type": "room_join", "code": r["code"].lower()})
        self.assertEqual([m["id"] for m in j["members"]], [alice.name, bob.name])
        self.assertEqual([(m["models"], m["entries"]) for m in j["members"]], [([1], [1]), ([1], [1])])  # 기본 출전: 가장 낮은 칸
        self.assertEqual(alice.wait_for("room_state")["members"][1]["id"], bob.name)  # 방에 있던 사람에게 알린다
        return alice, bob, r["code"]

    def test_방에서_경기까지_전체_흐름(self):
        alice, bob, code = self.two_in_room({"weather": "rain", "duration": 20})
        self.worker.requests.clear()
        ok = alice.request({"type": "room_start"})
        self.assertEqual(ok["type"], "room_start_ok")
        match_id = ok["match_id"]
        for c in (alice, bob):
            started = c.wait_for("match_started")
            self.assertEqual((started["match_id"], started["room"], started["users"]), (match_id, code, [alice.name, bob.name]))
            self.assertEqual(started["config"], {"weather": "rain", "duration": 20})
            result = c.wait_for("match_result", timeout=15)
            self.assertEqual(result["match_id"], match_id)
            self.assertEqual(result["ranking"], [1, 0])  # 라인 번호. 가짜 워커는 마지막 라인이 1등
            self.assertEqual([(u["lane"], u["name"], u["user"], u["slot"], u["bot_id"]) for u in result["units"]],
                             [(0, alice.name, alice.name, 1, ""), (1, bob.name, bob.name, 1, "")])
            self.assertEqual(result["options"], {"kind": "private", "models_per_player": 1, "lanes": 8, "bots": [], "open": True})
            self.assertEqual(result["config"]["weather"], "rain")
            self.assertEqual(result["config"]["duration"], 20)
            self.assertEqual(result["replay_bytes"], 100_000)
        # 워커가 받은 요청: 출전 순서대로 번들과 칸, 서버가 정한 seed, 방 설정과 옵션
        header, blobs = [r for r in self.worker.requests if r[0]["type"] == "run_match"][0]
        self.assertEqual([(u["user"], u["slot"]) for u in header["units"]], [(alice.name, 1), (bob.name, 1)])
        self.assertEqual(blobs, [self.srv.models.get_blob(alice.name, 1), self.srv.models.get_blob(bob.name, 1)])
        self.assertEqual(header["spec"]["config"], {"weather": "rain", "duration": 20})
        self.assertEqual(header["spec"]["options"], {"kind": "private", "models_per_player": 1, "lanes": 8, "bots": [], "open": True})
        self.assertEqual(header["spec"]["replay_hz"], 25)
        self.assertEqual(started["seed"], header["spec"]["seed"])
        # 방은 다시 열린다
        state = alice.wait_for("room_state")
        while state["state"] != "open":
            state = alice.wait_for("room_state")
        self.assertIsNone(state["match_id"])

    def test_리플레이를_구간으로_받아_이어_붙인다(self):
        alice, bob, code = self.two_in_room()
        alice.request({"type": "room_start"})
        result = alice.wait_for("match_result", timeout=15)
        bob.wait_for("match_result", timeout=15)
        expected = self.worker.replay_for(result["seed"])
        for c in (alice, bob):  # 참가자 모두 받을 수 있다
            self.assertEqual(c.download_replay(result["match_id"]), expected)
        listing = alice.request({"type": "match_list"})["matches"]
        self.assertEqual((listing[0]["match_id"], listing[0]["users"], listing[0]["winner"], listing[0]["replay_bytes"]),
                         (result["match_id"], [alice.name, bob.name], bob.name, 100_000))

    def test_참가하지_않은_사람은_리플레이를_받을_수_없다(self):
        alice, bob, code = self.two_in_room()
        alice.request({"type": "room_start"})
        mid = alice.wait_for("match_result", timeout=15)["match_id"]
        outsider = self.player()
        r = outsider.request({"type": "replay_get", "match_id": mid})
        self.assertEqual((r["type"], r["code"]), ("error", "no_such_match"))
        self.assertEqual(outsider.request({"type": "match_list"})["matches"], [])
        self.assertEqual(outsider.request({"type": "replay_get", "match_id": "nope"})["code"], r["code"])  # 없는 경기와 구별되지 않는다

    def test_경기가_끝난_뒤에_접속한_사람도_match_info_로_결과_요약을_다시_받는다(self):
        alice, bob, code = self.two_in_room()
        alice.request({"type": "room_start"})
        result = alice.wait_for("match_result", timeout=15)
        bob.wait_for("match_result", timeout=15)
        listed = alice.request({"type": "match_list"})["matches"][0]
        for c in (alice, bob):
            info = c.request({"type": "match_info", "match_id": result["match_id"]})
            self.assertEqual(info.pop("type"), "match_info")
            self.assertEqual(info.pop("ended_at"), listed["ended_at"])  # 목록과 같은 시각
            info.pop("rid", None)
            self.assertEqual(info, {k: v for k, v in result.items() if k not in ("type", "rid")})  # 받았던 match_result 와 같은 내용
        again = self.login(alice.name)  # 같은 아이디로 다시 접속한 다른 연결(다른 PC. 먼저 있던 연결은 밀려난다)에서도 받는다
        self.assertEqual(again.request({"type": "match_info", "match_id": result["match_id"]})["units"], result["units"])

    def test_참가하지_않은_사람은_match_info_를_받을_수_없다(self):
        alice, bob, code = self.two_in_room()
        alice.request({"type": "room_start"})
        mid = alice.wait_for("match_result", timeout=15)["match_id"]
        outsider = self.player()
        r = outsider.request({"type": "match_info", "match_id": mid})
        self.assertEqual((r["type"], r["code"]), ("error", "no_such_match"))
        self.assertEqual(outsider.request({"type": "match_info", "match_id": "nope"})["message"], r["message"])  # 없는 경기와 구별되지 않는다

    def test_범위를_벗어난_요청(self):
        alice, bob, code = self.two_in_room()
        alice.request({"type": "room_start"})
        mid = alice.wait_for("match_result", timeout=15)["match_id"]
        r = alice.request({"type": "replay_get", "match_id": mid, "offset": 100_000})
        self.assertEqual((r["code"], r["total"]), ("bad_range", 100_000))
        self.assertEqual(alice.request({"type": "replay_get", "match_id": mid, "offset": 99_999, "length": 5000})["eof"], True)

    def test_방장만_시작하고_모델이_없는_사람은_구경꾼이다(self):
        alice, bob, code = self.two_in_room()
        self.assertEqual(bob.request({"type": "room_start"})["code"], "not_host")
        self.assertEqual(bob.request({"type": "room_set", "config": {}})["code"], "not_host")
        carol = self.login()  # 모델 없음: 출전도 없다
        j = carol.request({"type": "room_join", "code": code})
        self.assertEqual(j["members"][2], {"id": carol.name, "models": [], "entries": []})
        self.assertEqual(carol.request({"type": "room_entry", "slots": [1]})["code"], "no_model_in_slot")
        job_ok = alice.request({"type": "room_start"})
        self.assertEqual(job_ok["type"], "room_start_ok")
        result = carol.wait_for("match_result", timeout=15)  # 구경꾼도 결과를 받는다
        self.assertEqual([u["user"] for u in result["units"]], [alice.name, bob.name])
        self.assertEqual(len(carol.download_replay(result["match_id"])), 100_000)  # 리플레이도 받는다

    def test_낼_모델이_없으면_시작할_수_없다(self):
        alice, bob, code = self.two_in_room()
        for c in (alice, bob):
            self.assertEqual(c.request({"type": "room_entry", "slots": []})["type"], "room_state")
        self.assertEqual(alice.request({"type": "room_start"})["code"], "empty_lineup")
        for c in (alice, bob):
            c.request({"type": "room_leave"})
        alice.request({"type": "room_create", "options": {"bots": ["limp"]}})  # 열지 않은 방(혼자)도 봇과 겨룰 수 있다. 옵션은 만들 때만 정한다
        alice.request({"type": "room_entry", "slots": []})
        self.assertEqual(alice.request({"type": "room_start"})["type"], "room_start_ok")  # 봇만으로도 된다
        result = alice.wait_for("match_result", timeout=15)
        self.assertEqual([(u["name"], u["bot_id"]) for u in result["units"]], [("limp", "limp")])

    def test_한_사람이_여러_모델을_내고_봇이_함께_뛴다(self):
        alice, bob = self.player(good("a1")), self.player(good("b1"))
        for slot in (2, 3):
            self.assertEqual(alice.upload_model(good(f"a{slot}"), slot=slot)["type"], "model_stored")
        code = alice.request({"type": "room_create", "options": {"open": True, "models_per_player": 2, "bots": ["limp", "stander"]}})["code"]
        bob.request({"type": "room_join", "code": code})
        self.assertEqual(alice.request({"type": "room_entry", "slots": [1, 2, 3]})["code"], "too_many_models")
        r = alice.request({"type": "room_entry", "slots": [3, 1]})
        self.assertEqual(r["members"][0], {"id": alice.name, "models": [1, 2, 3], "entries": [1, 3]})
        self.worker.requests.clear()
        self.assertEqual(alice.request({"type": "room_start"})["type"], "room_start_ok")
        result = bob.wait_for("match_result", timeout=15)
        self.assertEqual([u["name"] for u in result["units"]], [f"{alice.name}#1", f"{alice.name}#3", bob.name, "limp", "stander"])  # 사람, 봇 순서
        self.assertEqual([(u["user"], u["slot"], u["bot_id"]) for u in result["units"]],
                         [(alice.name, 1, ""), (alice.name, 3, ""), (bob.name, 1, ""), ("", 0, "limp"), ("", 0, "stander")])
        self.assertEqual(result["ranking"], [4, 3, 2, 1, 0])
        header, blobs = [r for r in self.worker.requests if r[0]["type"] == "run_match"][0]
        self.assertEqual([(u["user"], u["slot"]) for u in header["units"]], [(alice.name, 1), (alice.name, 3), (bob.name, 1)])
        self.assertEqual(blobs, [good("a1"), good("a3"), good("b1")])  # 칸 2 는 출전하지 않았으니 안 간다
        self.assertEqual(header["spec"]["options"], {"kind": "private", "models_per_player": 2, "lanes": 8, "bots": ["limp", "stander"], "open": True})
        self.assertEqual(alice.request({"type": "match_list"})["matches"][0]["winner"], "stander")  # 마지막 라인(봇)이 1등

    def test_방_옵션은_미리_검사한다(self):
        c = self.login()
        for options, code in (({"bots": ["nobody"]}, "unknown_bot"), ({"models_per_player": 4}, "bad_models_per_player"),
                              ({"kind": "arena"}, "bad_room_kind"), ({"kind": "training"}, "bad_room_kind"), ({"lanes": 17}, "bad_lanes"),
                              ({"open": "yes"}, "bad_open"), ({"bots": ["limp"] * 9}, "too_many_units"), ({"x": 1}, "bad_room_options")):
            self.assertEqual(c.request({"type": "room_create", "options": options})["code"], code)
        self.assertEqual(c.request({"type": "room_create", "config": {"weather": "snow"}})["code"], "bad_message")  # 모르는 날씨도 시작 전에 걸린다
        self.assertEqual(c.request({"type": "room_create"})["type"], "room_state")  # 거절된 요청은 방을 만들지 않았다

    def test_열린_방만_들어올_수_있고_목록에_보인다(self):
        alice, bob, carol = self.player(), self.player(), self.player()
        closed = alice.request({"type": "room_create"})  # 기본은 열지 않는 방이다
        self.assertEqual((closed["type"], closed["options"]["open"]), ("room_state", False))
        self.assertEqual(bob.request({"type": "room_join", "code": closed["code"]})["code"], "room_not_open")
        self.assertEqual(carol.request({"type": "room_list"})["rooms"], [])
        opened = bob.request({"type": "room_create", "config": {"duration": 10}, "options": {"open": True, "lanes": 4}})
        listing = carol.request({"type": "room_list"})["rooms"]
        self.assertEqual([(r["code"], r["host"], r["members"], r["options"]["lanes"], r["config"]) for r in listing],
                         [(opened["code"], bob.name, 1, 4, {"duration": 10})])
        self.assertEqual(carol.request({"type": "room_join", "code": opened["code"]})["type"], "room_state")  # 목록에서 본 코드로 들어간다

    def test_같은_모델도_한_방에서_여러_번_낼_수_있다(self):
        shared = good("공유", body=b"same-model-body")
        alice, bob = self.player(shared), self.player(good("이름만_다름", body=b"same-model-body"))  # 이름은 달라도 같은 모델이다
        code = alice.request({"type": "room_create", "options": {"open": True}})["code"]
        j = bob.request({"type": "room_join", "code": code})
        self.assertEqual(j["members"][1]["entries"], [1])  # 같은 모델이어도 기본 출전은 그대로다(사용자 결정, C-32)
        self.assertEqual(bob.request({"type": "room_entry", "slots": [1]})["type"], "room_state")
        alice.request({"type": "room_start"})
        r = bob.wait_for("match_result", timeout=15)
        self.assertEqual([(u["user"], u["slot"]) for u in r["units"]], [(alice.name, 1), (bob.name, 1)])

    def test_세대와_지문이_그대로_전달된다(self):
        c = self.login()
        r = c.upload_model(b"GEN7" + b"gen\0" + b"body-1")
        self.assertEqual((r["type"], r["generation"], len(r["fingerprint"])), ("model_stored", 7, 64))  # 세대는 올린 사람이 적은 값을 그대로 보여 준다
        again = c.upload_model(b"GOOD" + b"gen0\0" + b"body-1", slot=2)  # 본문이 같고 세대와 이름만 다르다
        self.assertEqual((again["generation"], again["fingerprint"]), (0, r["fingerprint"]))
        self.assertNotEqual(again["sha256"], r["sha256"])
        info = {m["slot"]: m for m in c.request({"type": "model_info"})["models"]}
        self.assertEqual((info[1]["generation"], info[2]["generation"], info[1]["fingerprint"] == info[2]["fingerprint"]), (7, 0, True))
        self.assertEqual(self.srv.models.info(c.name, 1)["generation"], 7)  # 디스크에도 같다
        self.assertNotEqual(c.upload_model(b"GOOD" + b"o\0" + b"body-2", slot=3)["fingerprint"], r["fingerprint"])

    def test_등록_기준을_넘는_모델은_too_heavy_로_거절된다(self):
        c = self.login()
        r = c.upload_model(b"HEVY" + b"zzz")
        self.assertEqual((r["type"], r["slot"], r["source"], r["code"]), ("model_rejected", 1, "runner", "too_heavy"))
        self.assertIn("1,000,000", r["message"])
        self.assertFalse(self.srv.models.has(c.name, 1))

    def test_워커가_경기를_못_하면_실패를_알리고_방은_다시_열린다(self):
        alice, bob = self.player(b"BADR" + b"a"), self.player()  # 가짜 워커는 BADR 번들이 든 경기를 bad_request 로 거절한다
        code = alice.request({"type": "room_create", "options": {"open": True}})["code"]
        bob.request({"type": "room_join", "code": code})
        alice.request({"type": "room_start"})
        for c in (alice, bob):
            failed = c.wait_for("match_failed", timeout=15)
            self.assertEqual((failed["code"], failed["room"]), ("bad_request", code))
        r = alice.request({"type": "room_entry", "slots": []})  # 다시 열렸으니 출전을 바꿀 수 있다
        self.assertEqual((r["type"], r["state"]), ("room_state", "open"))
        self.assertEqual(alice.request({"type": "room_start"})["type"], "room_start_ok")
        self.assertEqual(bob.wait_for("match_result", timeout=15)["units"][0]["user"], bob.name)

    def test_워커가_시간_초과하거나_끊겨도_알린다(self):
        alice, bob = self.player(b"BOOM" + b"a"), self.player()
        code = alice.request({"type": "room_create", "options": {"open": True}})["code"]
        bob.request({"type": "room_join", "code": code})
        alice.request({"type": "room_start"})
        self.assertEqual(alice.wait_for("match_failed", timeout=15)["code"], "match_timeout")
        alice.upload_model(b"DROP" + b"b")
        # DROP 은 검증도 끊으므로 모델은 그대로 BOOM 이다. 경기용 DROP 번들은 서버 저장소에 직접 넣는다.
        self.srv.models.put(alice.name, 1, b"DROP" + b"b", {"name": "x", "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 1, "fingerprint": "f" * 64}, 0.0)
        alice.request({"type": "room_start"})
        failed = alice.wait_for("match_failed", timeout=15)
        self.assertEqual(failed["code"], "worker_failed")

    def test_경기_중에는_입장_설정_출전_시작이_안_된다(self):
        slow = FakeRaceWorker(slow_seconds=1.5).start()
        self.addCleanup(slow.stop)
        with RunningServer(roomy_config(), tls=False, worker_socket=slow.path) as srv:
            def make(name_pad):
                c = srv.client()
                self.addCleanup(c.close)
                c.recv()
                name = uid()
                c.login(name, "Password-1")
                c.name = name
                store_slow_model(srv, name, name_pad)  # 업로드로 올리면 느린 가짜 워커의 검증을 기다리게 된다. 경기만 느리게 하려고 저장소에 바로 넣는다
                return c
            alice, bob = make(b"a" * 10), make(b"b" * 10)
            late = srv.client()
            self.addCleanup(late.close)
            late.recv()
            late.login(uid(), "Password-1")
            code = alice.request({"type": "room_create", "options": {"open": True}})["code"]
            bob.request({"type": "room_join", "code": code})
            alice.request({"type": "room_start"})
            self.assertEqual(alice.request({"type": "room_start"})["code"], "room_running")
            self.assertEqual(alice.request({"type": "room_set", "config": {}})["code"], "room_running")
            self.assertEqual(alice.request({"type": "room_entry", "slots": []})["code"], "room_running")
            self.assertEqual(late.request({"type": "room_join", "code": code})["code"], "room_running")
            state = alice.request({"type": "ping"})  # 계산하는 동안에도 연결은 산다
            self.assertEqual(state["type"], "pong")
            self.assertEqual(alice.wait_for("match_result", timeout=15)["match_id"], bob.wait_for("match_result", timeout=15)["match_id"])

    def test_경기_중에_나가도_결과는_간다(self):
        slow = FakeRaceWorker(slow_seconds=1.0).start()
        self.addCleanup(slow.stop)
        with RunningServer(roomy_config(), tls=False, worker_socket=slow.path) as srv:
            def make():
                c = srv.client()
                self.addCleanup(c.close)
                c.recv()
                c.name = uid()
                c.login(c.name, "Password-1")
                store_slow_model(srv, c.name, c.name.encode())  # 사용자마다 다른 모델
                return c
            alice, bob = make(), make()
            code = alice.request({"type": "room_create", "options": {"open": True}})["code"]
            bob.request({"type": "room_join", "code": code})
            alice.request({"type": "room_start"})
            self.assertEqual(bob.request({"type": "room_leave"})["type"], "room_left")  # 경기 중에 나간다
            result = bob.wait_for("match_result", timeout=15)
            self.assertEqual(result["users"], [alice.name, bob.name])
            self.assertEqual(alice.wait_for("match_result", timeout=15)["match_id"], result["match_id"])
            self.assertEqual(len(bob.download_replay(result["match_id"])), 100_000)

    def test_연결이_끊기면_방에서_빠지고_방장이_바뀐다(self):
        alice, bob, code = self.two_in_room()
        alice.close()
        state = bob.wait_for("room_state")
        while len(state["members"]) != 1:
            state = bob.wait_for("room_state")
        self.assertEqual((state["host"], [m["id"] for m in state["members"]]), (bob.name, [bob.name]))
        bob.close()
        deadline = time.time() + 5
        while time.time() < deadline and self.srv.on_loop(lambda: self.srv.server.hub.lobby.rooms):
            time.sleep(0.05)
        self.assertNotIn(code, self.srv.on_loop(lambda: dict(self.srv.server.hub.lobby.rooms)))  # 빈 방은 사라진다

    def test_같은_아이디로_다시_로그인하면_방에서_빠진다(self):
        alice, bob, code = self.two_in_room()
        again = self.srv.client()
        self.addCleanup(again.close)
        again.recv()
        again.login(bob.name, "Password-1")
        self.assertEqual(bob.wait_for("kicked")["reason"], "login_elsewhere")
        state = alice.wait_for("room_state")
        while len(state["members"]) != 1:
            state = alice.wait_for("room_state")
        self.assertEqual(again.request({"type": "room_leave"})["code"], "not_in_room")

    def test_서버에_장부가_남지_않는다(self):
        alice, bob, code = self.two_in_room()
        alice.request({"type": "room_start"})
        alice.wait_for("match_result", timeout=15)
        alice.close()
        bob.close()
        deadline = time.time() + 5
        lobby = self.srv.server.hub.lobby
        while time.time() < deadline and self.srv.on_loop(lambda: (len(lobby.rooms), len(lobby.uploads), len(lobby.running))) != (0, 0, 0):
            time.sleep(0.05)
        self.assertEqual(self.srv.on_loop(lambda: (len(lobby.rooms), len(lobby.user_room), len(lobby.uploads), len(lobby.running))), (0, 0, 0, 0))
        self.srv.on_loop(self.srv.server.hub.check_invariants)


@needs_unix
class RestartTests(unittest.TestCase):
    def test_서버를_다시_켜도_대표_모델은_남는다(self):
        with tempfile.TemporaryDirectory() as data, FakeRaceWorker() as worker:
            name = uid()
            with RunningServer(roomy_config(), tls=False, data_dir=data, worker_socket=worker.path) as srv:
                c = srv.client()
                c.recv()
                c.login(name, "Password-1")
                self.assertEqual(c.upload_model(good("남는모델"))["type"], "model_stored")
                c.close()
            with RunningServer(roomy_config(), tls=False, data_dir=data, worker_socket=worker.path) as srv:
                c = srv.client()
                self.addCleanup(c.close)
                c.recv()
                c.login(name, "Password-1")
                info = c.request({"type": "model_info"})["models"]
                self.assertEqual([(m["slot"], m["name"]) for m in info], [(1, "남는모델")])
                self.assertEqual(srv.models.get_blob(name, 1), good("남는모델"))

    def test_모델_파일은_소유자만_읽는다(self):
        if os.name == "nt":
            self.skipTest("Windows 는 POSIX 권한 비트를 쓰지 않는다")
        with tempfile.TemporaryDirectory() as data, RunningServer(roomy_config(), tls=False, data_dir=data, lobby=True):
            self.assertEqual(os.stat(os.path.join(data, "models.sqlite3")).st_mode & 0o077, 0)


@needs_unix
class ShutdownTests(unittest.TestCase):
    def test_경기_계산_중에_서버를_멈춰도_깨끗이_끝난다(self):
        slow = FakeRaceWorker(slow_seconds=30.0).start()
        self.addCleanup(slow.stop)
        srv = RunningServer(roomy_config(), tls=False, worker_socket=slow.path).start()
        stopped = False
        try:
            def make():
                c = srv.client()
                c.recv()
                c.name = uid()
                c.login(c.name, "Password-1")
                srv.models.put(c.name, 1, b"SLOW" + b"m", {"name": "m", "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 1,
                                                          "fingerprint": hashlib.sha256(c.name.encode()).hexdigest()}, 0.0)
                return c
            alice, bob = make(), make()
            code = alice.request({"type": "room_create", "options": {"open": True}})["code"]
            bob.request({"type": "room_join", "code": code})
            alice.request({"type": "room_start"})  # 가짜 워커가 30초 동안 붙잡는다
            blob = b"SLOW" + b"u" * 100  # 검증도 붙잡힌다
            carol = srv.client()
            carol.recv()
            carol.login(uid(), "Password-1")
            import base64
            carol.send({"type": "model_upload_begin", "size": len(blob), "sha256": hashlib.sha256(blob).hexdigest()})
            carol.recv()
            carol.send({"type": "model_upload_chunk", "seq": 0, "data": base64.b64encode(blob).decode()})
            carol.send({"type": "model_upload_end"})
            time.sleep(0.3)
            t0 = time.perf_counter()
            srv.stop()
            stopped = True
            self.assertLess(time.perf_counter() - t0, 5.0, "경기와 검증이 진행 중일 때 정지가 오래 걸림")
            for c in (alice, bob, carol):
                c.close()
        finally:
            if not stopped:
                srv.stop()
        self.assertFalse([line for line in srv.logs if "INTERNAL ERROR" in line], "정지 중에 내부 오류가 기록됨")


if __name__ == "__main__":
    unittest.main()
