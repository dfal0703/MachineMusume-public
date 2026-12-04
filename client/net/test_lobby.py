"""client/net/lobby.py 단위 테스트 (가짜 송신 함수와 가짜 시계). 서버의 진짜 로비와 맞추는 시험은 tests/test_client_lobby.py.
실행: python3 -m unittest discover -s client/net -t ."""
import base64
import hashlib
import json
import os
import tempfile
import unittest

from client.net import lobby as lobby_mod
from client.net.lobby import Lobby


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class LobbyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "replays")
        self.clock = Clock()
        self.sent = []
        self.online = True
        self.pending = 0
        self.lobby = Lobby(send=self.send, pending=lambda: self.pending, replay_dir=self.dir, clock=self.clock)

    def send(self, msg):
        if not self.online:
            return False
        self.sent.append(msg)
        return True

    def last(self, mtype=None):
        for m in reversed(self.sent):
            if mtype is None or m["type"] == mtype:
                return m
        raise AssertionError(f"{mtype} 를 보낸 적이 없다: {[m['type'] for m in self.sent]}")

    def types(self):
        return [m["type"] for m in self.sent]

    def reply(self, mtype, to=None, **fields):
        """마지막으로 보낸 요청(또는 to)에 대한 서버의 응답을 넣는다."""
        req = to or next(m for m in reversed(self.sent) if "rid" in m)
        self.lobby.handle({"type": mtype, "rid": req["rid"], **fields})

    def snap(self):
        return self.lobby.snapshot()

    def notice(self):
        return (self.snap()["notice"] or {}).get("text", "")


class RequestTests(LobbyCase):
    def test_요청마다_고유한_문자열_rid_를_붙인다(self):
        self.lobby.list_rooms()
        self.lobby.leave_room()
        rids = [m["rid"] for m in self.sent]
        self.assertEqual(len(set(rids)), 2)
        self.assertTrue(all(isinstance(r, str) and r.startswith("L") for r in rids), "연결 계층의 정수 rid 와 겹치지 않는다")

    def test_연결이_없으면_보내지_않고_알린다(self):
        self.online = False
        self.assertFalse(self.lobby.create_room({"lanes": 4}))
        self.assertEqual(self.sent, [])
        self.assertIn("연결되어 있지 않습니다", self.notice())
        self.assertEqual(self.snap()["notice"]["kind"], "error")

    def test_응답이_안_오면_시간_초과로_알린다(self):
        self.lobby.list_rooms()
        self.clock.t += lobby_mod.REQUEST_TIMEOUT - 1
        self.lobby.poll()
        self.assertEqual(self.notice(), "")
        self.clock.t += 2
        self.assertTrue(self.lobby.poll())
        self.assertIn("응답하지 않습니다", self.notice() or "서버가 응답하지 않습니다")

    def test_늦게_온_응답이_이미_포기한_요청의_상태를_망치지_않는다(self):
        self.lobby.list_rooms()
        req = self.last()
        self.clock.t += lobby_mod.REQUEST_TIMEOUT + 1
        self.lobby.poll()
        self.lobby.handle({"type": "room_list", "rooms": [{"code": "ABC234"}], "rid": req["rid"]})
        self.assertEqual(self.snap()["rooms"], [{"code": "ABC234"}], "상태는 알림처럼 반영하되 오류로 취급하지 않는다")

    def test_모르는_rid_의_에러는_알림으로_보인다(self):
        self.lobby.handle({"type": "error", "code": "no_such_room", "message": "x", "rid": "L999"})
        self.assertIn("그 코드의 방이 없습니다", self.notice())

    def test_서버가_먼저_보낸_에러도_알린다(self):
        self.lobby.handle({"type": "error", "code": "worker_unavailable", "message": "x"})
        self.assertIn("작업 프로그램", self.notice())

    def test_모르는_메시지는_상태를_바꾸지_않는다(self):
        self.lobby.poll()
        self.lobby.handle({"type": "something_new", "rid": "L1"})
        self.lobby.handle({"type": "__class__"})
        self.lobby.handle({"type": 5})
        self.lobby.handle({})
        self.assertFalse(self.lobby.poll())

    def test_모르는_에러_코드는_서버의_문구를_그대로_보인다(self):
        self.lobby.handle({"type": "error", "code": "brand_new", "message": "새 서버 문구"})
        self.assertEqual(self.notice(), "새 서버 문구")


class ModelInfoTests(LobbyCase):
    def test_연결되면_대표_모델을_묻고_응답을_반영한다(self):
        self.lobby.connected()
        self.assertEqual(self.types(), ["model_info"])
        self.assertFalse(self.snap()["modelsLoaded"])
        self.reply("model_info", slots=[1, 2, 3], models=[{"slot": 2, "name": "b", "generation": 5}])
        self.assertEqual((self.snap()["modelsLoaded"], self.snap()["models"]), (True, [{"slot": 2, "name": "b", "generation": 5}]))

    def test_모델_정보에_이상한_항목이_섞여도_걸러낸다(self):
        self.lobby.connected()
        self.reply("model_info", models=[{"slot": 1}, "x", None, 5])
        self.assertEqual(self.snap()["models"], [{"slot": 1}])

    def test_다시_접속하면_방과_업로드를_비우고_다시_묻는다(self):
        self.lobby.handle({"type": "room_state", "code": "ABC234", "host": "a", "state": "open", "members": []})
        self.lobby.connected(reconnected=True)
        self.assertIsNone(self.lobby.room)
        self.assertEqual(self.types(), ["model_info"])

    def test_칸_지우기(self):
        self.lobby.models = [{"slot": 1}, {"slot": 2}]
        self.assertTrue(self.lobby.delete_model(2))
        self.assertEqual(self.last(), {"type": "model_delete", "slot": 2, "rid": self.last()["rid"]})
        self.reply("model_deleted", slot=2, existed=True)
        self.assertEqual(self.snap()["models"], [{"slot": 1}])
        self.assertIn("2번 칸", self.notice())
        for bad in (0, 4, "1", None, True):
            self.assertFalse(self.lobby.delete_model(bad))


class UploadFlowTests(LobbyCase):
    BLOB = bytes(range(256)) * 400          # 102,400 바이트

    def begin(self, blob=None, chunk=32768, slot=1):
        blob = self.BLOB if blob is None else blob
        self.assertTrue(self.lobby.upload_many([(slot, blob)]))
        req = self.last("model_upload_begin")
        self.reply("model_upload_ready", to=req, slot=slot, chunk_size=chunk)
        return blob

    def chunks(self):
        return [m for m in self.sent if m["type"] == "model_upload_chunk"]

    def test_begin_은_크기와_지문을_담는다(self):
        self.assertTrue(self.lobby.upload_many([(2, self.BLOB)]))
        m = self.last("model_upload_begin")
        self.assertEqual((m["slot"], m["size"], m["sha256"]), (2, len(self.BLOB), hashlib.sha256(self.BLOB).hexdigest()))

    def test_청크는_번호와_base64_로_나뉘어_가고_합치면_원본이다(self):
        blob = self.begin()
        self.lobby.poll()
        cs = self.chunks()
        self.assertEqual([c["seq"] for c in cs], [0, 1, 2, 3])                      # 102400 / 32768 = 3.125 -> 4
        data = b"".join(base64.b64decode(c["data"], validate=True) for c in cs)
        self.assertEqual(data, blob)
        self.assertTrue(all(len(base64.b64decode(c["data"])) <= 32768 for c in cs))
        self.assertEqual([len(base64.b64decode(c["data"])) for c in cs], [32768, 32768, 32768, 102400 - 3 * 32768])

    def test_chunk_size_는_ready_가_알려_준_값을_따른다(self):
        self.begin(chunk=10000)
        self.lobby.poll()
        self.assertEqual(len(self.chunks()), 11)                                   # 102400 / 10000 -> 11
        self.assertEqual(max(len(base64.b64decode(c["data"])) for c in self.chunks()), 10000)

    def test_송신_큐가_차_있으면_청크를_더_넣지_않는다(self):
        self.begin(blob=b"x" * (32768 * 20))
        self.pending = lobby_mod.MAX_PENDING_CHUNKS                    # 연결이 아직 못 내보낸 메시지가 가득
        self.lobby.poll()
        self.assertEqual(len(self.chunks()), 0)
        self.assertEqual(self.snap()["upload"]["state"], "sending", "기다리는 동안 상태는 그대로")
        self.pending = 0                                               # 큐가 비었다
        self.lobby.poll()
        self.assertEqual(len(self.chunks()), 20)
        self.assertEqual(self.snap()["upload"]["state"], "checking")

    def test_큐가_안_줄어드는_동안에도_한_번의_poll_에서_무한히_넣지_않는다(self):
        """pending 을 흉내만 내므로(보낸 만큼 늘지 않음) 이 시험은 전부 보내고 끝난다. 실제로는 pending 이 늘어서 멈춘다."""
        counter = {"n": 0}

        def pending():
            return counter["n"]

        def send(msg):
            self.sent.append(msg)
            if msg["type"] == "model_upload_chunk":
                counter["n"] += 1               # 연결이 아직 못 내보낸 메시지가 쌓인다
            return True
        lb = Lobby(send=send, pending=pending, replay_dir=self.dir, clock=self.clock)
        lb.upload_many([(1, b"x" * (32768 * 30))])
        lb.handle({"type": "model_upload_ready", "slot": 1, "chunk_size": 32768, "rid": self.last("model_upload_begin")["rid"]})
        lb.poll()
        self.assertEqual(len([m for m in self.sent if m["type"] == "model_upload_chunk"]), lobby_mod.MAX_PENDING_CHUNKS)

    def test_다_보내면_end_를_보내고_검사를_기다린다(self):
        self.begin()
        self.lobby.poll()
        self.assertEqual(self.last()["type"], "model_upload_end")
        self.assertEqual(self.snap()["upload"]["state"], "checking")

    def test_저장되면_모델_목록에_넣고_일괄_결과에_기록한다(self):
        self.begin()
        self.lobby.poll()
        self.reply("model_stored", slot=1, replaced=False, name="모델", sha256="aa", size=5, obs_dim=38, act_dim=10, max_fuel_per_step=100,
                   generation=3, fingerprint="ff", uploaded_at=1.0)
        snap = self.snap()
        self.assertEqual(snap["models"][0]["name"], "모델")
        self.assertNotIn("replaced", snap["models"][0])
        self.assertEqual(snap["batch"]["state"], "done")
        self.assertEqual(snap["batch"]["results"][0]["ok"], True)
        self.assertEqual(snap["upload"]["state"], "done")
        self.assertIn("1개를 서버에 올렸습니다", self.notice())

    def test_거절되면_이유가_남고_이전_모델은_그대로다(self):
        self.lobby.models = [{"slot": 1, "name": "옛 모델"}]
        self.begin()
        self.lobby.poll()
        self.reply("model_rejected", slot=1, source="runner", code="too_heavy", message="너무 무겁다")
        r = self.snap()["batch"]["results"][0]
        self.assertEqual((r["ok"], r["code"], r["source"], r["message"]), (False, "too_heavy", "runner", "너무 무겁다"))
        self.assertEqual(self.snap()["models"], [{"slot": 1, "name": "옛 모델"}])

    def test_begin_이_에러로_거절되면_그_칸이_실패다(self):
        self.lobby.upload_many([(1, self.BLOB), (2, self.BLOB)])
        self.reply("error", code="uploads_busy", message="x")
        res = self.snap()["batch"]["results"]
        self.assertEqual((res[0]["slot"], res[0]["code"]), (1, "uploads_busy"))
        self.assertIn("업로드를 더 받을 수 없습니다", res[0]["message"])
        self.assertEqual(self.last("model_upload_begin")["slot"], 2, "다음 칸으로 넘어간다")

    def test_검사_중_에러는_그_칸의_실패다(self):
        self.begin()
        self.lobby.poll()
        self.reply("error", code="worker_unavailable", message="x")
        self.assertEqual(self.snap()["batch"]["results"][0]["code"], "worker_unavailable")

    def test_서버가_업로드를_취소하면_실패로_기록하고_다음_칸으로_간다(self):
        self.lobby.upload_many([(1, self.BLOB), (2, self.BLOB)])
        self.reply("model_upload_ready", slot=1, chunk_size=32768)
        self.lobby.handle({"type": "error", "code": "upload_timeout", "message": "x"})           # rid 없음
        self.assertEqual([(r["slot"], r["code"]) for r in self.snap()["batch"]["results"]], [(1, "upload_timeout")])
        self.assertEqual(self.last("model_upload_begin")["slot"], 2)

    def test_이상한_chunk_size_는_거부한다(self):
        for bad in (0, -1, None, "32768", True, 10 ** 9):
            with self.subTest(chunk_size=bad):
                self.setUp()
                self.lobby.upload_many([(1, self.BLOB)])
                self.reply("model_upload_ready", slot=1, chunk_size=bad)
                self.assertEqual(self.snap()["batch"]["results"][0]["code"], "protocol_error")
                self.assertEqual(self.chunks(), [])

    def test_검사_응답이_너무_늦으면_포기한다(self):
        self.begin()
        self.lobby.poll()
        self.clock.t += lobby_mod.UPLOAD_END_TIMEOUT + 1
        self.lobby.poll()
        self.assertEqual(self.snap()["batch"]["results"][0]["code"], "response_timeout")

    def test_ready_를_받기_전에는_청크를_보내지_않는다(self):
        self.lobby.upload_many([(1, self.BLOB)])
        self.lobby.poll()
        self.assertEqual(self.chunks(), [])
        self.assertEqual(self.snap()["upload"]["state"], "begin")

    def test_입력_검사(self):
        for items, code in (([(0, b"x")], "bad_slot"), ([(4, b"x")], "bad_slot"), ([("1", b"x")], "bad_slot"), ([(1, b"")], "invalid_size"),
                            ([(1, None)], "invalid_size"), ([(1, "text")], "invalid_size"),
                            ([(1, b"x" * (lobby_mod.MAX_BUNDLE_BYTES + 1))], "model_too_big")):
            with self.subTest(items=str(items)[:30]):
                self.setUp()
                self.assertTrue(self.lobby.upload_many(items))
                self.assertEqual(self.snap()["batch"]["results"][0]["code"], code)
                self.assertEqual(self.sent, [], "잘못된 입력은 서버로 보내지 않는다")
        self.assertFalse(Lobby(send=self.send).upload_many([]))

    def test_정확히_16MiB_는_보낸다(self):
        self.assertTrue(self.lobby.upload_many([(1, b"x" * lobby_mod.MAX_BUNDLE_BYTES)]))
        self.assertEqual(self.last("model_upload_begin")["size"], lobby_mod.MAX_BUNDLE_BYTES)

    def test_연결이_끊기면_진행_중인_칸만_실패로_기록하고_나머지는_멈춘다(self):
        self.lobby.upload_many([(1, self.BLOB), (2, self.BLOB), (3, self.BLOB)])
        self.reply("model_upload_ready", slot=1, chunk_size=32768)
        self.lobby.disconnected("connection_closed")
        snap = self.snap()
        self.assertEqual(snap["batch"]["state"], "aborted")
        self.assertEqual([(r["slot"], r["code"]) for r in snap["batch"]["results"]], [(1, "connection_closed")])
        self.assertEqual(len([m for m in self.sent if m["type"] == "model_upload_begin"]), 1, "끊긴 뒤에 다음 칸을 시작하지 않는다")

    def test_업로드_중에_다시_올릴_수_없다(self):
        self.lobby.upload_many([(1, self.BLOB)])
        self.assertFalse(self.lobby.upload_many([(2, self.BLOB)]))
        self.assertIn("올리는 중", self.notice())

    def test_끝난_뒤에는_다시_올릴_수_있다(self):
        self.begin()
        self.lobby.poll()
        self.reply("model_rejected", slot=1, source="bundle", code="x", message="y")
        self.assertTrue(self.lobby.upload_many([(2, self.BLOB)]))

    def test_취소하면_서버에_알리고_남은_칸을_올리지_않는다(self):
        self.lobby.upload_many([(1, self.BLOB), (2, self.BLOB)])
        self.reply("model_upload_ready", slot=1, chunk_size=32768)
        self.assertTrue(self.lobby.cancel_upload())
        self.assertEqual(self.last()["type"], "model_upload_cancel")
        snap = self.snap()
        self.assertEqual((snap["batch"]["state"], snap["batch"]["results"][0]["code"]), ("done", "cancelled"))
        self.assertEqual(len([m for m in self.sent if m["type"] == "model_upload_begin"]), 1)

    def test_검사가_시작된_뒤에는_취소할_수_없다(self):
        self.begin()
        self.lobby.poll()
        self.assertFalse(self.lobby.cancel_upload())


class RoomTests(LobbyCase):
    def test_요청의_모양(self):
        self.lobby.create_room({"lanes": 6, "bots": ["stander"], "open": True}, {"weather": "rain"})
        m = self.last()
        self.assertEqual((m["type"], m["options"], m["config"]), ("room_create", {"lanes": 6, "bots": ["stander"], "open": True}, {"weather": "rain"}))
        self.lobby.create_room()
        self.assertEqual(set(self.last()) - {"rid"}, {"type"}, "생략한 항목은 보내지 않는다")
        self.lobby.set_entry([3, 1])
        self.assertEqual((self.last()["type"], self.last()["slots"]), ("room_entry", [3, 1]))
        self.lobby.set_entry([])
        self.assertEqual(self.last()["slots"], [])
        self.lobby.set_config({"duration": 10})
        self.assertEqual((self.last()["type"], self.last()["config"]), ("room_set", {"duration": 10}))
        self.lobby.start_match()
        self.assertEqual(self.last()["type"], "room_start")
        self.lobby.leave_room()
        self.assertEqual(self.last()["type"], "room_leave")

    def test_코드는_대문자로_바꿔_보내고_모양이_틀리면_보내지_않는다(self):
        self.assertTrue(self.lobby.join_room(" k7qx2m "))
        self.assertEqual((self.last()["type"], self.last()["code"]), ("room_join", "K7QX2M"))
        n = len(self.sent)
        for bad in ("", "ABC", "K7QX2M1", "K7QX20", "K7QXIM", "k7qx 2", None, 123456):
            with self.subTest(code=bad):
                self.assertFalse(self.lobby.join_room(bad))
        self.assertEqual(len(self.sent), n, "틀린 코드는 서버로 보내지 않는다")
        self.assertIn("그 코드의 방이 없습니다", self.notice())

    def test_room_state_로_방을_통째로_바꾼다(self):
        state = {"type": "room_state", "code": "ABC234", "host": "alice", "state": "open", "match_id": None, "members": [{"id": "alice", "models": [1], "entries": [1]}],
                 "config": {}, "options": {"kind": "private", "lanes": 8}, "max_members": 16, "rid": "L1"}
        self.lobby.handle(state)
        self.assertEqual(self.lobby.room["code"], "ABC234")
        self.assertNotIn("rid", self.lobby.room)
        self.assertNotIn("type", self.lobby.room)
        self.lobby.handle({**state, "members": []})
        self.assertEqual(self.lobby.room["members"], [])
        self.assertTrue(self.lobby.in_room)

    def test_나가거나_닫히면_방이_없다(self):
        self.lobby.handle({"type": "room_state", "code": "ABC234", "state": "open", "members": []})
        self.lobby.handle({"type": "room_left"})
        self.assertIsNone(self.lobby.room)
        self.lobby.handle({"type": "room_state", "code": "ABC234", "state": "open", "members": []})
        self.lobby.handle({"type": "room_closed", "code": "ABC234", "reason": "idle"})
        self.assertIsNone(self.lobby.room)
        self.assertIn("방이 닫혔습니다", self.notice())

    def test_방에_있다가_끊기면_알리고_방을_비운다(self):
        self.lobby.handle({"type": "room_state", "code": "ABC234", "state": "open", "members": []})
        self.lobby.disconnected("ping_timeout")
        self.assertIsNone(self.lobby.room)
        self.assertIn("방에서 나왔습니다", self.notice())

    def test_방_목록(self):
        self.lobby.handle({"type": "room_list", "rooms": [{"code": "A"}, "x", 3]})
        self.assertEqual(self.snap()["rooms"], [{"code": "A"}])


class MatchTests(LobbyCase):
    RESULT = {"type": "match_result", "match_id": "1f3a9c2e", "room": "ABC234", "users": ["a"], "seed": 5,
              "config": {"track_length": 40.0, "duration": 5.0, "weather": "clear"}, "ranking": [0], "replay_bytes": 10,
              "units": [{"lane": 0, "name": "a", "distance": 1.0}]}

    def test_시작하고_끝나는_상태(self):
        self.lobby.handle({"type": "match_started", "match_id": "1f3a9c2e", "room": "ABC234", "users": ["a"], "entries": [], "seed": 5, "config": {}, "options": {}})
        self.assertEqual(self.snap()["match"]["state"], "running")
        self.assertEqual(self.snap()["match"]["match_id"], "1f3a9c2e")
        self.lobby.handle(self.RESULT)
        m = self.snap()["match"]
        self.assertEqual((m["state"], m["match_id"], m["result"]["ranking"]), ("done", "1f3a9c2e", [0]))
        self.assertIn("경기가 끝났습니다", self.notice())

    def test_결과는_도착하는_즉시_파일로_저장한다(self):
        self.lobby.handle(self.RESULT)
        self.assertTrue(self.lobby.has_result("1f3a9c2e"))
        self.assertFalse(self.lobby.has_replay("1f3a9c2e"))
        with open(self.lobby.replay_paths("1f3a9c2e")[1], encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual((saved["seed"], saved["config"]["duration"]), (5, 5.0))
        self.assertNotIn("type", self.snap()["match"]["result"])

    def test_실패하면_서버의_문구를_보인다(self):
        self.lobby.handle({"type": "match_failed", "match_id": "x", "room": "R", "code": "queue_full", "message": "작업이 너무 밀려 있다. 잠시 뒤에 다시 시도한다"})
        m = self.snap()["match"]
        self.assertEqual((m["state"], m["code"]), ("failed", "queue_full"))
        self.assertEqual(self.notice(), "작업이 너무 밀려 있다. 잠시 뒤에 다시 시도한다")
        self.lobby.handle({"type": "match_failed", "code": "weird_code", "message": ""})
        self.assertEqual(self.notice(), "경기를 계산하지 못했습니다")

    def test_이상한_경기_번호로는_파일을_만들지_않는다(self):
        for bad in ("../evil", "a/b", "a\\b", "", "x" * 65, None, 5, "한글", "..", "a.b"):
            with self.subTest(match_id=bad):
                self.lobby.handle({**self.RESULT, "match_id": bad})
                self.assertEqual(self.lobby.replay_paths(bad), (None, None))
        self.assertFalse(os.path.exists(self.dir) and os.listdir(self.dir))

    def test_경기_기록_목록(self):
        self.lobby.list_matches()
        self.reply("match_list", matches=[{"match_id": "a1", "winner": "x"}, "bad"])
        self.assertEqual(self.snap()["matches"], [{"match_id": "a1", "winner": "x"}])

    def test_끝난_결과는_방을_나가거나_끊겨도_남는다(self):
        self.lobby.handle(self.RESULT)
        self.lobby.handle({"type": "room_left"})
        self.lobby.disconnected()
        self.assertEqual(self.snap()["match"]["state"], "done")

    def test_저장한_리플레이는_오래된_것부터_지운다(self):
        for i in range(lobby_mod.KEEP_REPLAYS + 5):
            mid = f"m{i:04d}"
            self.lobby.handle({**self.RESULT, "match_id": mid})
            os.utime(self.lobby.replay_paths(mid)[1], (1000 + i, 1000 + i))
        self.lobby.handle({**self.RESULT, "match_id": "newest"})
        names = {os.path.splitext(n)[0] for n in os.listdir(self.dir)}
        self.assertEqual(len(names), lobby_mod.KEEP_REPLAYS)
        self.assertIn("newest", names)
        self.assertNotIn("m0000", names)


class ReplayTests(LobbyCase):
    DATA = bytes(i % 251 for i in range(100_000))
    MID = "1f3a9c2e"

    def setUp(self):
        super().setUp()
        self.lobby._save_meta(self.info())          # 결과 정보가 이미 저장돼 있는 경기 (없는 경우는 아래 match_info 시험들)

    def info(self, **over):
        """match_info 응답의 필드: match_result 와 같은 필드(type 제외) + ended_at."""
        base = {k: v for k, v in MatchTests.RESULT.items() if k != "type"}
        return {**base, "match_id": self.MID, "ended_at": 1_700_000_000, **over}

    def chunk(self, at, length=lobby_mod.REPLAY_CHUNK, **over):
        """서버가 at 위치부터 length 바이트를 돌려주는 replay_chunk. over 로 필드를 망가뜨릴 수 있다."""
        part = self.DATA[at:at + length]
        msg = {"match_id": self.MID, "offset": at, "total": len(self.DATA), "eof": at + len(part) >= len(self.DATA),
               "data": base64.b64encode(part).decode("ascii")}
        if at == 0:
            msg["sha256"] = hashlib.sha256(self.DATA).hexdigest()
        msg.update(over)
        return msg

    def serve_all(self):
        """다운로드가 끝날 때까지 서버처럼 구간을 돌려준다."""
        for _ in range(50):
            if not self.lobby.downloading:
                return
            req = self.last("replay_get")
            self.reply("replay_chunk", to=req, **self.chunk(req["offset"], req["length"]))

    def test_구간을_차례로_요청해서_이어_붙인다(self):
        self.lobby.handle({"type": "match_result", **MatchTests.RESULT, "match_id": self.MID})
        self.assertTrue(self.lobby.download_replay(self.MID))
        first = self.last("replay_get")
        self.assertEqual((first["match_id"], first["offset"], first["length"]), (self.MID, 0, 32768))
        self.serve_all()
        rep = self.snap()["replay"]
        self.assertEqual((rep["state"], rep["received"], rep["total"]), ("done", len(self.DATA), len(self.DATA)))
        self.assertEqual([m["offset"] for m in self.sent if m["type"] == "replay_get"], [0, 32768, 65536, 98304])
        with open(rep["path"], "rb") as f:
            self.assertEqual(f.read(), self.DATA)
        self.assertTrue(rep["meta_path"])
        self.assertTrue(self.lobby.has_replay(self.MID))

    def test_진행_상황이_보인다(self):
        self.lobby.download_replay(self.MID)
        req = self.last("replay_get")
        self.reply("replay_chunk", to=req, **self.chunk(0))
        rep = self.snap()["replay"]
        self.assertEqual((rep["state"], rep["received"], rep["total"]), ("downloading", 32768, 100_000))

    def test_결과_정보가_이미_있으면_match_info_를_보내지_않는다(self):
        self.lobby.download_replay(self.MID)
        self.assertEqual([m["type"] for m in self.sent], ["replay_get"])

    def test_결과_정보가_없으면_먼저_match_info_로_받아_저장하고_리플레이를_받는다(self):
        os.unlink(self.lobby.replay_paths(self.MID)[1])
        self.assertTrue(self.lobby.download_replay(self.MID))
        req = self.last("match_info")
        self.assertEqual((self.sent[-1]["type"], req["match_id"]), ("match_info", self.MID), "리플레이보다 먼저")
        self.assertEqual(self.snap()["replay"]["state"], "downloading")
        self.reply("match_info", to=req, **self.info())
        self.assertTrue(self.lobby.has_result(self.MID))
        with open(self.lobby.replay_paths(self.MID)[1], encoding="utf-8") as f:
            self.assertEqual(json.load(f)["ended_at"], 1_700_000_000)
        self.assertEqual(self.sent[-1]["type"], "replay_get")
        self.serve_all()
        self.assertEqual(self.snap()["replay"]["state"], "done")
        self.assertTrue(self.lobby.has_replay(self.MID))
        self.assertIsNone(self.snap()["match"], "알림인 match_result 와 달리 지금 경기 화면을 바꾸지 않는다")

    def test_match_info_가_거절하면_실패한다(self):
        os.unlink(self.lobby.replay_paths(self.MID)[1])
        self.lobby.download_replay(self.MID)
        self.reply("error", to=self.last("match_info"), code="no_such_match", message="")
        rep = self.snap()["replay"]
        self.assertEqual((rep["state"], rep["code"]), ("failed", "no_such_match"))
        self.assertNotIn("replay_get", [m["type"] for m in self.sent])
        self.assertFalse(self.lobby.has_result(self.MID))

    def test_다른_경기나_그릴_수_없는_정보는_저장하지_않는다(self):
        for bad in ({"match_id": "deadbeef"}, {"units": "x"}, {"config": None}):
            with self.subTest(bad=bad):
                os.path.exists(self.lobby.replay_paths(self.MID)[1]) and os.unlink(self.lobby.replay_paths(self.MID)[1])
                self.lobby.replay = None
                self.lobby.download_replay(self.MID)
                self.reply("match_info", to=self.last("match_info"), **self.info(**bad))
                self.assertEqual(self.snap()["replay"]["state"], "failed")
                self.assertFalse(self.lobby.has_result(self.MID))

    def test_match_info_를_기다리다_연결이_끊기면_실패한다(self):
        os.unlink(self.lobby.replay_paths(self.MID)[1])
        self.lobby.download_replay(self.MID)
        self.lobby.disconnected("lost")
        self.assertEqual(self.snap()["replay"]["state"], "failed")

    def fail_with(self, **override):
        self.lobby.download_replay(self.MID)
        req = self.last("replay_get")
        self.reply("replay_chunk", to=req, **self.chunk(0, **override))
        return self.snap()["replay"]

    def test_검증_값이_다르면_저장하지_않는다(self):
        self.lobby.download_replay(self.MID)
        req = self.last("replay_get")
        self.reply("replay_chunk", to=req, **self.chunk(0, length=len(self.DATA), sha256="0" * 64))
        rep = self.snap()["replay"]
        self.assertEqual((rep["state"], rep["code"]), ("failed", "bad_replay"))
        self.assertFalse(os.path.exists(self.lobby.replay_paths(self.MID)[0]))

    def test_base64_가_아니면_실패(self):
        self.assertEqual(self.fail_with(data="not base64!!")["code"], "bad_replay")

    def test_offset_이_어긋나면_실패(self):
        self.assertEqual(self.fail_with(offset=5)["code"], "bad_replay")

    def test_빈_조각은_실패한다(self):
        self.assertEqual(self.fail_with(data="")["code"], "bad_replay")

    def test_이상한_total_은_실패한다(self):
        for bad in (0, -5, None, "100", True, lobby_mod.MAX_REPLAY_BYTES + 1):
            with self.subTest(total=bad):
                self.setUp()
                self.assertEqual(self.fail_with(total=bad)["code"], "bad_replay")

    def test_조각마다_total_이_달라지면_실패한다(self):
        self.lobby.download_replay(self.MID)
        self.reply("replay_chunk", to=self.last("replay_get"), **self.chunk(0))
        self.reply("replay_chunk", to=self.last("replay_get"), **self.chunk(32768, total=999_999))
        self.assertEqual(self.snap()["replay"]["code"], "bad_replay")

    def test_total_보다_많이_보내면_실패한다(self):
        self.assertEqual(self.fail_with(total=10)["code"], "bad_replay")

    def test_eof_인데_길이가_모자라면_실패한다(self):
        self.assertEqual(self.fail_with(eof=True)["code"], "bad_replay")

    def test_서버의_에러는_그_코드로_실패한다(self):
        self.lobby.download_replay(self.MID)
        self.reply("error", code="bad_range", message="x", total=5)
        rep = self.snap()["replay"]
        self.assertEqual((rep["state"], rep["code"]), ("failed", "bad_range"))

    def test_받는_중에_연결이_끊기면_실패(self):
        self.lobby.download_replay(self.MID)
        self.reply("replay_chunk", to=self.last("replay_get"), **self.chunk(0))
        self.lobby.disconnected("connection_closed")
        self.assertEqual(self.snap()["replay"]["state"], "failed")
        self.assertFalse(os.path.exists(self.lobby.replay_paths(self.MID)[0]))

    def test_받는_중에_또_받을_수_없다(self):
        self.assertTrue(self.lobby.download_replay(self.MID))
        self.assertFalse(self.lobby.download_replay("aaaa"))

    def test_실패한_뒤에는_다시_받을_수_있다(self):
        self.fail_with(offset=5)
        self.assertTrue(self.lobby.download_replay(self.MID))

    def test_경기_번호_모양이_틀리면_요청하지_않는다(self):
        for bad in ("../x", "", None, "a b"):
            with self.subTest(match_id=bad):
                self.assertFalse(self.lobby.download_replay(bad))
        self.assertEqual([m for m in self.sent if m["type"] == "replay_get"], [])

    def test_저장_폴더가_없으면_받지_않는다(self):
        lb = Lobby(send=self.send, replay_dir=None)
        self.assertFalse(lb.download_replay(self.MID))

    def test_다운로드가_옛_연결의_늦은_응답에_망가지지_않는다(self):
        self.lobby.download_replay(self.MID)
        req = self.last("replay_get")
        self.lobby.disconnected()
        self.lobby.download_replay("bbbb")
        self.lobby.handle({"type": "replay_chunk", "rid": req["rid"], **self.chunk(0)})
        self.assertEqual(self.snap()["replay"]["match_id"], "bbbb")
        self.assertEqual(self.snap()["replay"]["received"], 0)


class FetchModelTests(LobbyCase):
    """서버에 올린 내 대표 모델을 이 PC로 불러온다 (model_get / model_chunk)."""

    DATA = {1: bytes(range(256)) * 300, 2: b"second-model" * 10, 3: b"third" * 9000}      # 칸 1은 76,800바이트라 세 구간

    def setUp(self):
        super().setUp()
        self.taken = []                                            # sink 가 받은 (칸, 번들, 정보)
        self.lobby.fetch_sink = self.sink
        self.lobby.connected()
        self.reply("model_info", slots=[1, 2, 3], models=[
            {"slot": s, "name": f"모델{s}", "sha256": hashlib.sha256(d).hexdigest(), "size": len(d), "generation": s} for s, d in self.DATA.items()])

    def sink(self, slot, blob, info):
        self.taken.append((slot, blob, info))
        return {"ok": True, "message": f"{slot}번 칸을 저장했습니다", "model_id": f"m{slot}"}

    def chunk(self, slot, at, length=lobby_mod.MODEL_CHUNK, **over):
        data = self.DATA[slot]
        part = data[at:at + length]
        msg = {"slot": slot, "offset": at, "total": len(data), "eof": at + len(part) >= len(data), "data": base64.b64encode(part).decode("ascii")}
        if at == 0:
            msg["sha256"] = hashlib.sha256(data).hexdigest()
        msg.update(over)
        return msg

    def serve(self, rounds=100):
        """끝날 때까지 서버처럼 요청마다 구간을 돌려준다."""
        for _ in range(rounds):
            if not self.lobby.fetching:
                return
            req = self.last("model_get")
            self.reply("model_chunk", to=req, **self.chunk(req["slot"], req["offset"], req["length"]))

    def gets(self):
        return [(m["slot"], m["offset"], m["length"]) for m in self.sent if m["type"] == "model_get"]

    def fetch_result(self):
        return self.snap()["fetch"]

    # ----- 정상 -----

    def test_구간을_차례로_요청해서_이어_붙이고_저장하는_쪽에_넘긴다(self):
        self.assertTrue(self.lobby.fetch_models([1]))
        self.assertEqual(self.gets(), [(1, 0, 32768)])
        self.serve()
        self.assertEqual(self.gets(), [(1, 0, 32768), (1, 32768, 32768), (1, 65536, 32768)])
        self.assertEqual(len(self.taken), 1)
        slot, blob, info = self.taken[0]
        self.assertEqual((slot, blob), (1, self.DATA[1]))
        self.assertEqual((info["name"], info["generation"]), ("모델1", 1), "서버가 model_info 로 알려 준 정보를 같이 넘긴다")
        f = self.fetch_result()
        self.assertEqual((f["state"], f["total"], f["done"]), ("done", 1, 1))
        self.assertTrue(f["results"][0]["ok"])
        self.assertEqual(f["results"][0]["model_id"], "m1")

    def test_진행_상황이_보인다(self):
        self.lobby.fetch_models([1])
        self.reply("model_chunk", to=self.last("model_get"), **self.chunk(1, 0))
        f = self.fetch_result()
        self.assertEqual((f["state"], f["slot"], f["received"], f["size"]), ("running", 1, 32768, len(self.DATA[1])))
        self.assertTrue(self.lobby.fetching)

    def test_여러_칸은_차례로_받는다(self):
        self.assertTrue(self.lobby.fetch_models([3, 1, 3]))                  # 중복은 한 번만, 순서는 준 대로
        self.serve()
        self.assertEqual([t[0] for t in self.taken], [3, 1])
        self.assertEqual([r["slot"] for r in self.fetch_result()["results"]], [3, 1])
        self.assertIn("2개를 불러왔습니다", self.notice())

    def test_끝나면_서버의_모델_정보를_다시_받는다(self):
        self.lobby.fetch_models([2])
        before = len([m for m in self.sent if m["type"] == "model_info"])
        self.serve()
        self.assertEqual(len([m for m in self.sent if m["type"] == "model_info"]), before + 1)

    def test_스냅샷은_JSON_으로_보낼_수_있고_번들_바이트가_없다(self):
        self.lobby.fetch_models([2])
        self.serve()
        text = json.dumps(self.snap())
        self.assertNotIn("second-model", text)

    # ----- 시작할 수 없는 경우 -----

    def test_서버에_없는_칸은_요청하지_않고_그_칸만_실패한다(self):
        self.lobby.handle({"type": "model_deleted", "slot": 2, "existed": True})
        self.lobby.fetch_models([2, 1])
        self.assertEqual(self.gets(), [(1, 0, 32768)], "2번 칸은 요청하지 않는다")
        self.serve()
        results = {r["slot"]: r for r in self.fetch_result()["results"]}
        self.assertEqual((results[2]["ok"], results[2]["code"]), (False, "no_model_in_slot"))
        self.assertTrue(results[1]["ok"])

    def test_칸_번호가_이상하면_받을_것이_없다(self):
        self.assertFalse(self.lobby.fetch_models([0, 4, True, "1", None]))
        self.assertIn("불러올 칸이 없습니다", self.notice())
        self.assertEqual(self.gets(), [])

    def test_받는_중에_또_시작할_수_없다(self):
        self.assertTrue(self.lobby.fetch_models([1]))
        self.assertFalse(self.lobby.fetch_models([2]))
        self.assertEqual(self.gets(), [(1, 0, 32768)])

    def test_올리는_중에는_시작할_수_없다(self):
        self.lobby.upload_many([(1, b"x" * 10)])
        self.assertFalse(self.lobby.fetch_models([1]))
        self.assertEqual(self.gets(), [])

    def test_저장하는_쪽이_없으면_받지_않는다(self):
        self.lobby.fetch_sink = None
        self.assertFalse(self.lobby.fetch_models([1]))
        self.assertEqual(self.gets(), [])

    def test_연결이_없으면_알린다(self):
        self.online = False
        self.assertTrue(self.lobby.fetch_models([1]))                        # 시작은 했고 곧 실패로 끝난다
        f = self.fetch_result()
        self.assertEqual((f["state"], f["results"][0]["code"]), ("aborted", "not_online"))

    # ----- 받은 것이 이상한 경우 -----

    def fail_with(self, **over):
        self.lobby.fetch_models([1])
        self.reply("model_chunk", to=self.last("model_get"), **self.chunk(1, 0, **over))
        return self.fetch_result()["results"][0] if self.fetch_result()["results"] else None

    def test_이어_붙인_것의_해시가_다르면_실패하고_저장하지_않는다(self):
        self.lobby.fetch_models([1])
        for _ in range(10):
            if not self.lobby.fetching:
                break
            req = self.last("model_get")
            self.reply("model_chunk", to=req, **self.chunk(1, req["offset"], req["length"], **({"sha256": "0" * 64} if req["offset"] == 0 else {})))
        r = self.fetch_result()["results"][0]
        self.assertEqual((r["ok"], r["code"]), (False, "bad_model_download"))
        self.assertEqual(self.taken, [])

    def test_해시가_없으면_실패한다(self):
        self.lobby.fetch_models([1])
        for _ in range(10):
            if not self.lobby.fetching:
                break
            req = self.last("model_get")
            msg = self.chunk(1, req["offset"], req["length"])
            msg.pop("sha256", None)
            self.reply("model_chunk", to=req, **msg)
        self.assertEqual(self.fetch_result()["results"][0]["code"], "bad_model_download")
        self.assertEqual(self.taken, [])

    def test_offset_이_어긋나면_실패(self):
        self.assertEqual(self.fail_with(offset=5)["code"], "bad_model_download")

    def test_다른_칸의_조각이면_실패(self):
        self.lobby.fetch_models([1])
        self.reply("model_chunk", to=self.last("model_get"), **{**self.chunk(1, 0), "slot": 2})
        self.assertEqual(self.fetch_result()["results"][0]["code"], "bad_model_download")

    def test_빈_조각은_실패한다(self):
        self.assertEqual(self.fail_with(data="")["code"], "bad_model_download")

    def test_base64_가_아니면_실패한다(self):
        self.assertEqual(self.fail_with(data="***")["code"], "bad_model_download")

    def test_이상한_total_은_실패한다(self):
        for bad in (0, -5, None, "100", True, lobby_mod.MAX_BUNDLE_BYTES + 1):
            with self.subTest(total=bad):
                self.setUp()
                self.assertEqual(self.fail_with(total=bad)["code"], "bad_model_download")

    def test_조각마다_total_이_달라지면_실패한다(self):
        self.lobby.fetch_models([1])
        self.reply("model_chunk", to=self.last("model_get"), **self.chunk(1, 0))
        self.reply("model_chunk", to=self.last("model_get"), **self.chunk(1, 32768, total=999_999))
        self.assertEqual(self.fetch_result()["results"][0]["code"], "bad_model_download")

    def test_total_보다_많이_보내면_실패한다(self):
        self.assertEqual(self.fail_with(total=10)["code"], "bad_model_download")

    def test_실패한_칸_다음_칸은_계속_받는다(self):
        self.lobby.fetch_models([1, 2])
        self.reply("model_chunk", to=self.last("model_get"), **self.chunk(1, 0, offset=7))      # 1번 칸이 깨짐
        self.serve()
        results = {r["slot"]: r["ok"] for r in self.fetch_result()["results"]}
        self.assertEqual(results, {1: False, 2: True})
        self.assertEqual([t[0] for t in self.taken], [2])
        self.assertIn("1개는 불러오지 못했습니다", self.notice())

    # ----- 서버의 에러 -----

    def test_서버가_모델_불러오기를_모르면_남은_칸도_시도하지_않고_멈춘다(self):
        self.lobby.fetch_models([1, 2, 3])
        self.reply("error", code="unknown_type", message="x")
        f = self.fetch_result()
        self.assertEqual(f["state"], "aborted")
        self.assertEqual([r["code"] for r in f["results"]], ["model_fetch_unsupported"])
        self.assertEqual(self.gets(), [(1, 0, 32768)], "2, 3번 칸은 요청하지 않는다 (에러가 쌓이면 서버가 연결을 닫는다)")
        self.assertIn("지원하지 않습니다", self.notice())

    def test_서버의_에러는_그_칸의_실패로_적고_계속한다(self):
        self.lobby.fetch_models([1, 2])
        self.reply("error", code="no_model_in_slot", message="x", slot=1)
        self.serve()
        results = {r["slot"]: r for r in self.fetch_result()["results"]}
        self.assertEqual((results[1]["ok"], results[1]["code"]), (False, "no_model_in_slot"))
        self.assertIn("1번 칸에 대표 모델이 없습니다", results[1]["message"])
        self.assertTrue(results[2]["ok"])

    def test_응답이_안_오면_시간_초과로_멈춘다(self):
        self.lobby.fetch_models([1, 2])
        self.clock.t += lobby_mod.REQUEST_TIMEOUT + 1
        self.lobby.poll()
        f = self.fetch_result()
        self.assertEqual(f["state"], "aborted")
        self.assertEqual(f["results"][0]["code"], "response_timeout")
        self.assertEqual(self.gets(), [(1, 0, 32768)])

    def test_받는_중에_연결이_끊기면_멈춘다(self):
        self.lobby.fetch_models([1, 2])
        self.reply("model_chunk", to=self.last("model_get"), **self.chunk(1, 0))
        self.lobby.disconnected("connection_closed")
        f = self.fetch_result()
        self.assertEqual(f["state"], "aborted")
        self.assertEqual(self.taken, [])
        self.assertFalse(self.lobby.fetching)

    def test_옛_연결의_늦은_응답은_새_작업을_망가뜨리지_않는다(self):
        self.lobby.fetch_models([1])
        old = self.last("model_get")
        self.lobby.disconnected()
        self.lobby.fetch_models([2])
        self.lobby.handle({"type": "model_chunk", "rid": old["rid"], **self.chunk(1, 0)})
        self.assertEqual((self.fetch_result()["slot"], self.fetch_result()["received"]), (2, 0))

    # ----- 저장하는 쪽 -----

    def test_저장하는_쪽의_실패는_그_칸의_실패로_적는다(self):
        self.lobby.fetch_sink = lambda slot, blob, info: {"ok": False, "message": "모델은 100개까지 둘 수 있다"}
        self.lobby.fetch_models([2])
        self.serve()
        r = self.fetch_result()["results"][0]
        self.assertEqual((r["ok"], r["message"]), (False, "모델은 100개까지 둘 수 있다"))

    def test_저장하는_쪽이_예외를_내도_끝까지_간다(self):
        def boom(slot, blob, info):
            raise RuntimeError("디스크가 가득 참")
        self.lobby.fetch_sink = boom
        self.lobby.fetch_models([1, 2])
        self.serve()
        f = self.fetch_result()
        self.assertEqual((f["state"], [r["ok"] for r in f["results"]]), ("done", [False, False]))
        self.assertIn("디스크가 가득 참", f["results"][0]["message"])

    def test_끝난_뒤에는_다시_불러올_수_있다(self):
        self.lobby.fetch_models([2])
        self.serve()
        self.assertTrue(self.lobby.fetch_models([2]))
        self.assertEqual(self.fetch_result()["done"], 0, "새 작업은 처음부터")


class RankingTests(LobbyCase):
    """훈련 랭킹: 순위표 받기(ranking_get / ranking)와 내 최고 기록 올리기(record_submit / record_stored). 서버의 프로토콜은 제안이다(C-35)."""

    ENTRIES = [{"rank": 1, "user": "alice", "model_name": "빠른 모델", "generation": 120, "finished": True, "time": 24.5, "distance": 51.2, "recorded_at": 1700000000.0},
               {"rank": 2, "user": "bob", "model_name": "", "generation": 3, "finished": False, "time": -1, "distance": 12.5, "recorded_at": 1700000100.0}]

    def setUp(self):
        super().setUp()
        self.lobby.connected()
        self.reply("model_info", slots=[], models=[])

    def board(self, weather="clear"):
        return self.snap()["ranking"][weather]

    def gets(self):
        return [m for m in self.sent if m["type"] == "ranking_get"]

    def submits(self):
        return [m for m in self.sent if m["type"] == "record_submit"]

    def record(self, weather="clear", **over):
        return {"weather": weather, "track_length": 50.0, "duration": 30.0, "seed": 7, "finished": True, "time": 31.2, "distance": 55.0,
                "generation": 12, "recorded_at": 1700000200.0, "model_name": "내 모델", **over}

    def stored(self, req, **over):
        self.reply("record_stored", to=req, **{"weather": req["weather"], "improved": True, "rank": 12, "total": 340, "best": {**self.ENTRIES[0], "user": "me", "rank": 12}, **over})

    # ----- 순위표 -----

    def test_순위표를_묻고_받는다(self):
        self.assertTrue(self.lobby.refresh_ranking("clear"))
        req = self.last("ranking_get")
        self.assertEqual((req["weather"], req["limit"]), ("clear", lobby_mod.RANKING_LIMIT))
        self.assertEqual(self.board()["state"], "loading")
        self.reply("ranking", to=req, weather="clear", entries=self.ENTRIES, total=7, me={**self.ENTRIES[1], "user": "me", "rank": 5})
        b = self.board()
        self.assertEqual((b["state"], b["total"], [e["user"] for e in b["entries"]], b["me"]["rank"]), ("ready", 7, ["alice", "bob"], 5))
        self.assertEqual(b["entries"][0]["model_name"], "빠른 모델")
        self.assertTrue(b["entries"][0]["finished"] and not b["entries"][1]["finished"])
        self.assertEqual(self.notice(), "", "정상 응답에는 알림이 없다")

    def test_내_순위가_없으면_me_는_None(self):
        self.lobby.refresh_ranking("rain")
        self.reply("ranking", weather="rain", entries=[], total=0)
        self.assertIsNone(self.board("rain")["me"])
        self.assertEqual(self.board("rain")["entries"], [])

    def test_서버가_보낸_순위표는_항목마다_검사한다(self):
        good = dict(self.ENTRIES[0])
        junk = [5, "x", None, {"rank": 0, "user": "a"}, {"rank": True, "user": "a"}, {"rank": 3}, {"rank": 3, "user": ""}, {"rank": 3, "user": "x" * 33},
                {"rank": 3, "user": "bad\x00name"}, {"rank": -1, "user": "a"}]
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries=junk + [good, {"rank": 4, "user": "z", "time": float("nan"), "distance": 1e30, "generation": -2,
                                                                      "model_name": 5, "finished": "yes", "extra": "버려진다"}], total=3)
        entries = self.board()["entries"]
        self.assertEqual([e["user"] for e in entries], ["alice", "z"])
        z = entries[1]
        self.assertEqual((z["time"], z["distance"], z["generation"], z["model_name"], z["finished"]), (-1.0, 0.0, 0, "", False))
        self.assertNotIn("extra", z)
        self.assertEqual(self.board()["total"], 3)

    def test_기록한_시각은_유닉스_시각_그대로_받는다(self):
        """서버 PC 의 결함 보고(S-25): 수의 범위를 10만으로 막아서 지금의 유닉스 시각(약 1.78e9)이 항상 0.0 이 되었다."""
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries=self.ENTRIES, total=2, me={**self.ENTRIES[1], "user": "me", "rank": 2})
        b = self.board()
        self.assertEqual([e["recorded_at"] for e in b["entries"]], [1700000000.0, 1700000100.0])
        self.assertEqual(b["me"]["recorded_at"], 1700000100.0)

    def test_기록한_시각이_이상하면_0_으로_본다(self):
        junk = [-1, 5e9, float("nan"), float("inf"), "어제", None, True, [1]]
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries=[{**self.ENTRIES[0], "rank": i + 1, "user": f"u{i}", "recorded_at": v} for i, v in enumerate(junk)], total=len(junk))
        self.assertEqual([e["recorded_at"] for e in self.board()["entries"]], [0.0] * len(junk))
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries=[{**self.ENTRIES[0], "recorded_at": v} for v in (0, 4e9, 1)], total=3)
        self.assertEqual([e["recorded_at"] for e in self.board()["entries"]], [0.0, 4e9, 1.0], "경계는 받는다")

    def test_전체_수가_보이는_줄_수보다_작으면_보이는_줄_수로_본다(self):
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries=self.ENTRIES, total=1)
        self.assertEqual(self.board()["total"], 2)
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries=self.ENTRIES, total="많이")
        self.assertEqual(self.board()["total"], 2)

    def test_entries_가_목록이_아니면_빈_순위표(self):
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries={"rank": 1}, total=0)
        self.assertEqual((self.board()["state"], self.board()["entries"]), ("ready", []))

    def test_너무_긴_순위표는_상위만_받는다(self):
        many = [{**self.ENTRIES[0], "rank": i + 1, "user": f"u{i}"} for i in range(lobby_mod.RANKING_LIMIT + 20)]
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries=many, total=500)
        self.assertEqual(len(self.board()["entries"]), lobby_mod.RANKING_LIMIT)
        self.assertEqual(self.board()["total"], 500)

    def test_다시_받는_동안에는_이전_순위표가_남는다(self):
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries=self.ENTRIES, total=2)
        self.lobby.refresh_ranking("clear")
        self.assertEqual((self.board()["state"], len(self.board()["entries"])), ("loading", 2))

    def test_서버가_모르는_요청이면_지원하지_않는다고_알리고_다시_묻지_않는다(self):
        self.lobby.refresh_ranking("clear", quiet=True)
        self.reply("error", code="unknown_type", message="x")
        self.assertEqual(self.board()["state"], "unsupported")
        self.assertIn("지원하지 않", self.board()["message"])
        self.assertFalse(self.snap()["rankingSupported"])
        self.assertEqual(self.notice(), "", "탭을 열 때 저절로 물은 것이면 위의 알림은 띄우지 않는다")
        before = len(self.sent)
        self.assertFalse(self.lobby.refresh_ranking("rain"))
        self.assertEqual(len(self.sent), before, "모른다고 한 서버에는 다시 묻지 않는다")
        self.assertEqual(self.board("rain")["state"], "unsupported")
        self.assertIn("지원하지 않", self.notice(), "사용자가 직접 누르면 알린다")

    def test_다시_접속하면_다시_물어볼_수_있다(self):
        self.lobby.refresh_ranking("clear")
        self.reply("error", code="unknown_type", message="x")
        self.lobby.connected(reconnected=True)
        self.assertTrue(self.snap()["rankingSupported"])
        self.assertEqual(self.snap()["ranking"], {})
        self.assertTrue(self.lobby.refresh_ranking("clear"))

    def test_다른_오류는_순위표에_이유를_적고_다시_물을_수_있다(self):
        self.lobby.refresh_ranking("clear")
        self.reply("error", code="internal_error", message="")
        self.assertEqual(self.board()["state"], "failed")
        self.assertIn("서버 내부 오류", self.board()["message"])
        self.assertIn("서버 내부 오류", self.notice())
        self.assertTrue(self.snap()["rankingSupported"])
        self.assertTrue(self.lobby.refresh_ranking("clear"))

    def test_저절로_물은_것의_오류는_위의_알림을_띄우지_않는다(self):
        self.lobby.refresh_ranking("clear", quiet=True)
        self.reply("error", code="internal_error", message="")
        self.assertEqual(self.board()["state"], "failed")
        self.assertEqual(self.notice(), "")

    def test_응답이_없으면_시간_초과로_실패한다(self):
        self.lobby.refresh_ranking("clear", quiet=True)
        self.clock.t += lobby_mod.REQUEST_TIMEOUT + 1
        self.lobby.poll()
        self.assertEqual(self.board()["state"], "failed")

    def test_연결이_끊기면_받던_순위표는_실패로_바뀐다(self):
        self.lobby.refresh_ranking("clear")
        self.lobby.disconnected("connection_closed")
        self.assertEqual(self.board()["state"], "failed")

    def test_이상한_날씨_이름은_보내지_않는다(self):
        for bad in ("", "../x", "a b", "한글", None, 5, "x" * 17):
            with self.subTest(bad=bad):
                self.assertFalse(self.lobby.refresh_ranking(bad))
        self.assertEqual(self.gets(), [])

    def test_접속이_없으면_보내지_못하고_상태는_그대로(self):
        self.online = False
        self.assertFalse(self.lobby.refresh_ranking("clear"))
        self.assertEqual(self.snap()["ranking"], {})
        self.assertIn("연결되어 있지 않", self.notice())

    # ----- 기록 올리기 -----

    def test_날씨마다_하나씩_보내고_모두_끝나면_알린다(self):
        self.assertTrue(self.lobby.submit_records([self.record("clear"), self.record("rain", finished=False, time=-1, distance=30.5)], names={"clear": "맑음", "rain": "비"}))
        a, b = self.submits()
        self.assertEqual((a["weather"], b["weather"]), ("clear", "rain"))
        self.assertEqual(set(a), {"type", "rid", "weather", "track_length", "duration", "seed", "finished", "time", "distance", "generation", "recorded_at", "model_name"})
        self.assertEqual((self.snap()["submit"]["state"], self.snap()["submit"]["done"]), ("running", 0))
        self.assertTrue(self.lobby.submitting)
        self.stored(a)
        self.assertEqual((self.snap()["submit"]["state"], self.snap()["submit"]["done"]), ("running", 1))
        self.stored(b, improved=False, rank=20, total=21)
        s = self.snap()["submit"]
        self.assertEqual((s["state"], s["done"], s["total"]), ("done", 2, 2))
        self.assertFalse(self.lobby.submitting)
        text = self.notice()
        self.assertIn("맑음: 12위 / 340명 (새 최고 기록)", text)
        self.assertIn("비: 20위 / 21명 (서버에 이미 더 좋은 기록이 있어서 그대로입니다)", text)
        self.assertEqual(self.snap()["notice"]["kind"], "info")
        self.assertEqual(sorted(m["weather"] for m in self.gets()), ["clear", "rain"], "올린 뒤의 순위표를 새로 받는다")

    def test_보내는_항목은_정해진_것만(self):
        self.lobby.submit_records([{**self.record(), "password": "비밀", "extra": 1}])
        sent = self.submits()[0]
        self.assertNotIn("password", sent)
        self.assertNotIn("extra", sent)

    def test_같은_날씨가_겹치면_하나만_보낸다(self):
        self.lobby.submit_records([self.record("clear"), self.record("clear", time=20.0)])
        self.assertEqual(len(self.submits()), 1)

    def test_올릴_기록이_없거나_날씨가_이상하면_보내지_않는다(self):
        self.assertFalse(self.lobby.submit_records([]))
        self.assertIn("올릴 기록이 없습니다", self.notice())
        self.assertFalse(self.lobby.submit_records([{"weather": "../x"}, 5, None]))
        self.assertEqual(self.submits(), [])
        self.assertIsNone(self.snap()["submit"])

    def test_한_날씨가_거절되어도_나머지는_올라간다(self):
        self.lobby.submit_records([self.record("clear"), self.record("rain")], names={"clear": "맑음", "rain": "비"})
        a, b = self.submits()
        self.reply("error", to=b, code="record_conditions", message="")
        self.stored(a)
        s = self.snap()["submit"]
        self.assertEqual(s["state"], "done")
        self.assertEqual([r["ok"] for r in s["results"]], [False, True])
        self.assertEqual(self.snap()["notice"]["kind"], "error")
        self.assertIn("비: 공식 조건", self.notice())
        self.assertIn("맑음: 12위", self.notice())
        self.assertEqual([m["weather"] for m in self.gets()], ["clear"], "올라간 날씨의 순위표만 새로 받는다")

    def test_서버가_기록을_모르면_지원하지_않는다고_알린다(self):
        self.lobby.submit_records([self.record("clear"), self.record("rain")])
        a, b = self.submits()
        self.reply("error", to=a, code="unknown_type", message="")
        self.reply("error", to=b, code="unknown_type", message="")
        self.assertFalse(self.snap()["rankingSupported"])
        self.assertEqual(self.snap()["submit"]["state"], "done")
        self.assertIn("지원하지 않", self.notice())
        self.assertEqual(self.gets(), [])
        self.assertFalse(self.lobby.submit_records([self.record()]))
        self.assertEqual(len(self.submits()), 2, "모른다고 한 서버에는 다시 보내지 않는다")

    def test_올리는_중에는_또_올리지_않는다(self):
        self.lobby.submit_records([self.record("clear")])
        self.assertFalse(self.lobby.submit_records([self.record("rain")]))
        self.assertEqual(len(self.submits()), 1)
        self.assertIn("올리는 중", self.notice())

    def test_응답이_없는_날씨는_시간_초과로_실패한다(self):
        self.lobby.submit_records([self.record("clear")])
        self.clock.t += lobby_mod.REQUEST_TIMEOUT + 1
        self.lobby.poll()
        s = self.snap()["submit"]
        self.assertEqual((s["state"], s["results"][0]["code"]), ("done", "response_timeout"))

    def test_올리는_중에_연결이_끊기면_중단으로_알린다(self):
        self.lobby.submit_records([self.record("clear"), self.record("rain")])
        self.lobby.disconnected("connection_closed")
        self.assertEqual(self.snap()["submit"]["state"], "aborted")
        self.assertFalse(self.lobby.submitting)
        self.assertEqual(self.snap()["notice"]["kind"], "error")

    def test_접속이_없으면_모두_실패로_끝난다(self):
        self.online = False
        self.assertTrue(self.lobby.submit_records([self.record("clear"), self.record("rain")]))
        s = self.snap()["submit"]
        self.assertEqual((s["state"], [r["code"] for r in s["results"]]), ("done", ["not_online", "not_online"]))

    def test_저장_응답의_모르는_값은_검사해서_받는다(self):
        self.lobby.submit_records([self.record("clear")])
        self.stored(self.submits()[0], rank="1등", total=-5, improved="네", best={"rank": 0})
        r = self.snap()["submit"]["results"][0]
        self.assertEqual((r["ok"], r["rank"], r["total"], r["improved"], r["best"]), (True, 0, 0, False, None))
        self.assertIn("순위를 알 수 없음", self.notice())

    def test_스냅샷은_JSON_으로_보낼_수_있다(self):
        self.lobby.refresh_ranking("clear")
        self.reply("ranking", weather="clear", entries=self.ENTRIES, total=2, me={**self.ENTRIES[0], "user": "me"})
        self.lobby.submit_records([self.record("rain")])
        json.dumps(self.snap())


class SnapshotTests(LobbyCase):
    def test_스냅샷은_JSON_으로_보낼_수_있다(self):
        self.lobby.connected()
        self.reply("model_info", models=[{"slot": 1, "name": "a"}])
        self.lobby.upload_many([(1, b"x" * 100)])
        self.lobby.handle({"type": "room_state", "code": "ABC234", "state": "open", "members": []})
        self.lobby.handle({"type": "match_result", **MatchTests.RESULT})
        self.lobby.download_replay("1f3a9c2e")
        self.assertEqual(set(json.loads(json.dumps(self.snap()))), {"models", "modelsLoaded", "upload", "fetch", "ranking", "rankingSupported", "submit", "batch", "room", "rooms", "match",
                                                                              "matches", "replay", "notice"})

    def test_poll_은_바뀐_것이_있을_때만_True(self):
        self.assertFalse(self.lobby.poll())
        self.lobby.list_rooms()
        self.reply("room_list", rooms=[])
        self.assertTrue(self.lobby.poll())
        self.assertFalse(self.lobby.poll())

    def test_알림은_번호가_늘고_지울_수_있다(self):
        self.lobby.handle({"type": "error", "code": "room_full", "message": ""})
        first = self.snap()["notice"]["seq"]
        self.lobby.handle({"type": "error", "code": "room_full", "message": ""})
        self.assertGreater(self.snap()["notice"]["seq"], first, "같은 문구가 다시 와도 화면이 새 알림으로 알아볼 수 있다")
        self.lobby.clear_notice()
        self.assertIsNone(self.snap()["notice"])


if __name__ == "__main__":
    unittest.main()
