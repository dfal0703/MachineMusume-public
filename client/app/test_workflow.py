"""client/app/workflow.py 단위 테스트 (가짜 연결, 진짜 로컬 저장소). 실행: python -m unittest discover -s client/app -t .
numpy, wasmtime, mujoco 가 없으면 건너뛴다."""
import importlib.util
import os
import queue
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = all(importlib.util.find_spec(m) is not None for m in ("numpy", "wasmtime", "mujoco"))

if HAVE:
    from sdk import bundle
    from sim import rules
    from client.app.workflow import (DIFFERENT, EMPTY, GENERATION, NO_BUNDLE, SERVER_ONLY, SYNCED, TO_UPLOAD, Workflow)
    from client.net.connection import Event
    from client.net.session import Session
    from client.net.settings import ClientConfig
    from client.training import ModelStore
    from client.training.test_store import mlp, mlp2


class FakeConnection:
    instances = []

    def __init__(self, settings):
        self.settings, self.events, self.sent, self.pending_outgoing = settings, queue.Queue(), [], 0
        FakeConnection.instances.append(self)

    def start(self, user_id, password):
        pass

    def stop(self, wait=0.0):
        pass

    def send(self, msg):
        self.sent.append(msg)
        return True

    def push(self, kind, **data):
        self.events.put(Event(kind, data))


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class WorkflowTests(unittest.TestCase):
    def setUp(self):
        FakeConnection.instances = []
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ModelStore(os.path.join(self.tmp.name, "models"))
        self.session = Session(config=ClientConfig(), path=os.path.join(self.tmp.name, "c.json"), connection_factory=FakeConnection)
        self.session.login("127.0.0.1:1", "alice_1", "correct horse battery")
        self.conn = FakeConnection.instances[0]
        self.conn.push("login_ok", id="alice_1", created=False, reconnected=False, ping_interval=15.0)
        self.session.poll()
        self.flow = Workflow(self.session, self.store)

    def server_has(self, *models):
        """서버가 model_info 로 알려 주는 대표 모델들."""
        rid = next(m["rid"] for m in reversed(self.conn.sent) if m["type"] == "model_info")
        self.session.lobby.handle({"type": "model_info", "slots": [1, 2, 3], "models": list(models), "rid": rid})

    def server_model(self, slot, blob, name="x", generation=None):
        b = bundle.read_bundle(blob)
        return {"slot": slot, "name": name, "sha256": "aa", "size": len(blob), "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 100,
                "generation": bundle.generation_of(b.manifest) if generation is None else generation,
                "fingerprint": rules.model_fingerprint(blob).hex(), "uploaded_at": 1790000000.0}

    def put(self, slot, blob, name="모델"):
        m = self.store.create(name, bundle=blob)
        self.store.assign_slot(slot, m.id)
        return m

    def statuses(self):
        return {v["slot"]: v["status"] for v in self.flow.slots_view()}

    def types(self):
        return [m["type"] for m in self.conn.sent]

    # ----- 칸의 상태 -----

    def test_처음에는_모두_비어_있다(self):
        self.server_has()
        self.assertEqual(self.statuses(), {1: EMPTY, 2: EMPTY, 3: EMPTY})
        self.assertEqual(self.flow.local_models(), [])
        self.assertTrue(all(not v["uploadable"] for v in self.flow.slots_view()))

    def test_서버에_없는_로컬_모델은_올리기_전이다(self):
        self.put(1, mlp(1))
        self.server_has()
        v = self.flow.slots_view()[0]
        self.assertEqual((v["status"], v["uploadable"], v["server"]), (TO_UPLOAD, True, None))
        self.assertEqual((v["local"]["name"], v["local"]["generation"]), ("모델", 0))

    def test_같은_모델은_올라가_있음(self):
        blob = mlp(1)
        self.put(1, blob)
        self.server_has(self.server_model(1, blob))
        v = self.flow.slots_view()[0]
        self.assertEqual((v["status"], v["uploadable"]), (SYNCED, False))

    def test_내용이_같고_세대만_다르면_세대_갱신(self):
        blob = mlp(1)
        m = self.put(1, blob)
        self.store.bump_generation(m.id, by=3)
        self.server_has(self.server_model(1, blob, generation=0))
        v = self.flow.slots_view()[0]
        self.assertEqual((v["status"], v["uploadable"]), (GENERATION, True))

    def test_이름만_다른_같은_모델도_같다(self):
        blob = mlp(1, name="원래 이름")
        self.put(1, blob)
        self.server_has(self.server_model(1, mlp(1, name="다른 이름"), name="다른 이름"))
        self.assertEqual(self.statuses()[1], SYNCED)

    def test_내용이_다르면_덮어쓴다고_알린다(self):
        self.put(1, mlp(1))
        self.server_has(self.server_model(1, mlp(2)))
        v = self.flow.slots_view()[0]
        self.assertEqual((v["status"], v["uploadable"]), (DIFFERENT, True))
        self.assertIn("덮어씁니다", v["label"])

    def test_번들이_없는_모델은_올릴_수_없다(self):
        m = self.store.create("학습 중")
        self.store.assign_slot(2, m.id)
        self.server_has()
        v = self.flow.slots_view()[1]
        self.assertEqual((v["status"], v["uploadable"]), (NO_BUNDLE, False))

    def test_서버에만_있는_칸(self):
        self.server_has(self.server_model(3, mlp(1), name="서버 모델"))
        v = self.flow.slots_view()[2]
        self.assertEqual((v["status"], v["local"], v["server"]["name"]), (SERVER_ONLY, None, "서버 모델"))

    def test_지문은_번들이_바뀌어야_다시_계산한다(self):
        blob = mlp(1)
        m = self.put(1, blob)
        self.server_has(self.server_model(1, blob))
        self.assertEqual(self.statuses()[1], SYNCED)
        n = len(self.flow._fp_cache)
        self.flow.slots_view()
        self.assertEqual(len(self.flow._fp_cache), n)
        self.store.save_bundle(m.id, mlp(9))                         # 학습한 새 번들
        self.assertEqual(self.statuses()[1], DIFFERENT)

    def test_로컬_모델_목록은_칸과_훈련_데이터_수를_알려_준다(self):
        a, b = self.store.create("a", bundle=mlp(1)), self.store.create("b")
        self.store.assign_slot(2, a.id)
        self.store.record_episode(a.id, 1, [[0.0] * 38], [[0.0] * 10], [0.0])
        view = {m["id"]: m for m in self.flow.local_models()}
        self.assertEqual((view[a.id]["slot"], view[a.id]["slots"], view[a.id]["episodes"], view[a.id]["hasBundle"]), (2, [2], 1, True))
        self.assertEqual((view[b.id]["slot"], view[b.id]["slots"], view[b.id]["hasBundle"]), (0, [], False))

    def test_같은_모델을_여러_칸에_두면_모든_칸을_알려_준다(self):
        a = self.store.create("a", bundle=mlp(1))
        self.store.assign_slot(3, a.id)
        self.store.assign_slot(1, a.id)
        view = {m["id"]: m for m in self.flow.local_models()}
        self.assertEqual((view[a.id]["slot"], view[a.id]["slots"]), (1, [1, 3]))

    def test_같은_모델을_두_칸에_두고_둘_다_서버에_올린다(self):
        blob = mlp(1)
        m = self.store.create("a", bundle=blob)
        self.flow.assign(1, m.id)
        self.flow.assign(2, m.id)
        self.server_has()
        self.assertTrue(self.flow.register())
        begins = [x for x in self.conn.sent if x["type"] == "model_upload_begin"]
        self.assertEqual([b["slot"] for b in begins], [1], "한 연결에서는 차례로 올리므로 첫 요청은 1번 칸")

    # ----- 서버에서 불러오기 -----

    def serve_fetch(self, blobs):
        """불러오기가 끝날 때까지 서버처럼 구간을 돌려준다. blobs: {칸: 번들 바이트}."""
        import base64
        import hashlib
        for _ in range(50):
            if not self.session.lobby.fetching:
                return
            req = next(m for m in reversed(self.conn.sent) if m["type"] == "model_get")
            data = blobs[req["slot"]]
            part = data[req["offset"]:req["offset"] + req["length"]]
            msg = {"type": "model_chunk", "rid": req["rid"], "slot": req["slot"], "offset": req["offset"], "total": len(data),
                   "eof": req["offset"] + len(part) >= len(data), "data": base64.b64encode(part).decode("ascii")}
            if req["offset"] == 0:
                msg["sha256"] = hashlib.sha256(data).hexdigest()
            self.session.lobby.handle(msg)

    def fetched(self):
        return self.session.lobby.snapshot()["fetch"]

    def server_blobs(self, **slots):
        blobs = {int(k[1:]): v for k, v in slots.items()}
        self.server_has(*[self.server_model(s, b, name=f"서버{s}") for s, b in blobs.items()])
        return blobs

    def test_서버의_모델을_새_모델로_불러오고_빈_칸에_둔다(self):
        blobs = self.server_blobs(s1=mlp(1, generation=4, name="서버에서"))
        self.assertTrue(self.flow.fetch([1]))
        self.serve_fetch(blobs)
        r = self.fetched()["results"][0]
        self.assertEqual((r["ok"], r["imported"], r["assigned"]), (True, True, True))
        m = self.store.get(r["model_id"])
        self.assertEqual((m.name, m.generation, m.has_bundle), ("서버에서", 4, True), "세대는 번들에 적힌 값")
        self.assertEqual(self.store.bundle(m.id), blobs[1])
        self.assertEqual(self.store.slots()[1].id, m.id)
        self.assertEqual(self.statuses()[1], SYNCED, "불러온 직후에는 서버와 같다")
        self.assertIn("이 PC의 대표 모델 1번 칸에 두었습니다", r["message"])

    def test_이_PC에_같은_모델이_있으면_새로_만들지_않고_빈_칸에_둔다(self):
        blob = mlp(1, generation=2)
        mine = self.store.create("내 것", bundle=blob)
        blobs = self.server_blobs(s2=mlp(1, generation=9, name="이름만 다름"))          # 내용이 같다 (세대와 이름만 다르다)
        self.flow.fetch([2])
        self.serve_fetch(blobs)
        r = self.fetched()["results"][0]
        self.assertEqual((r["ok"], r["imported"], r["assigned"], r["model_id"]), (True, False, True, mine.id))
        self.assertEqual(len(self.store.models()), 1, "복사본을 만들지 않는다")
        self.assertEqual(self.store.slots()[2].id, mine.id)
        self.assertIn("이미", r["message"])

    def test_이_PC의_칸에_다른_모델이_있으면_칸은_그대로_두고_모델만_받는다(self):
        held = self.put(1, mlp(7), "지키는 모델")
        blobs = self.server_blobs(s1=mlp(1, name="서버 것"))
        self.flow.fetch([1])
        self.serve_fetch(blobs)
        r = self.fetched()["results"][0]
        self.assertEqual((r["ok"], r["imported"], r["assigned"]), (True, True, False))
        self.assertEqual(self.store.slots()[1].id, held.id, "내 칸은 덮어쓰지 않는다")
        self.assertEqual(self.store.get(r["model_id"]).name, "서버 것")
        self.assertIn(held.id, r["message"])

    def test_이_PC의_같은_칸에_이미_같은_모델이_있으면_그대로_둔다(self):
        blob = mlp(1)
        mine = self.put(3, blob)
        blobs = self.server_blobs(s3=blob)
        self.flow.fetch([3])
        self.serve_fetch(blobs)
        r = self.fetched()["results"][0]
        self.assertEqual((r["ok"], r["imported"], r["assigned"], r["model_id"]), (True, False, False, mine.id))
        self.assertIn("이미 놓여 있습니다", r["message"])

    def test_칸을_주지_않으면_서버에_있는_칸_전부를_불러온다(self):
        blobs = self.server_blobs(s1=mlp(1), s3=mlp(3))
        self.assertTrue(self.flow.fetch())
        self.serve_fetch(blobs)
        self.assertEqual([(r["slot"], r["ok"]) for r in self.fetched()["results"]], [(1, True), (3, True)])
        self.assertEqual({s: m.name for s, m in self.store.slots().items() if m}, {1: "mlp1", 3: "mlp3"})

    def test_서버가_보낸_것이_모델_파일이_아니면_저장하지_않는다(self):
        blobs = self.server_blobs(s1=mlp(1))
        blobs[1] = b"not a bundle"                                  # 해시는 맞지만 번들이 아니다
        self.server_has({"slot": 1, "name": "x", "sha256": "aa", "size": 12})
        self.flow.fetch([1])
        self.serve_fetch(blobs)
        r = self.fetched()["results"][0]
        self.assertFalse(r["ok"])
        self.assertIn("올바르지 않습니다", r["message"])
        self.assertEqual(self.store.models(), [])

    def test_이_PC의_모델이_가득_차면_그_칸의_실패로_알린다(self):
        from unittest import mock
        from client.training import store as store_mod
        blobs = self.server_blobs(s1=mlp(1))
        with mock.patch.object(store_mod, "MAX_MODELS", 0):
            self.flow.fetch([1])
            self.serve_fetch(blobs)
        r = self.fetched()["results"][0]
        self.assertFalse(r["ok"])
        self.assertIn("까지 둘 수 있다", r["message"])

    def test_같은_모델을_두_번_불러와도_하나만_있다(self):
        blobs = self.server_blobs(s1=mlp(1), s2=mlp(1))               # 칸 1, 2 에 같은 모델
        self.flow.fetch([1, 2])
        self.serve_fetch(blobs)
        self.assertEqual(len(self.store.models()), 1)
        self.assertEqual(set(self.store.slots_of(self.store.models()[0].id)), {1, 2})

    def test_연결된_로비에_저장하는_쪽이_이어져_있다(self):
        self.assertEqual(self.session.lobby.fetch_sink, self.flow._store_fetched)

    # ----- 서버에 등록 -----

    def test_다른_것만_올린다(self):
        synced, fresh, changed = mlp(1), mlp(2), mlp(3)
        self.put(1, synced)
        self.put(2, fresh)
        self.put(3, changed)
        self.server_has(self.server_model(1, synced), self.server_model(3, mlp(9)))
        before = len(self.conn.sent)
        self.assertTrue(self.flow.register())
        begins = [m for m in self.conn.sent[before:] if m["type"] == "model_upload_begin"]
        self.assertEqual([m["slot"] for m in begins], [2], "첫 칸은 이미 같고, 둘째는 새것, 셋째는 다르다. 차례로 올리므로 처음 요청은 2번 칸")
        self.assertEqual(self.session.lobby.batch["total"], 2)
        self.assertEqual([i[0] for i in self.session.lobby.batch["items"]], [3])

    def test_올릴_것이_없으면_알린다(self):
        self.server_has()
        self.assertFalse(self.flow.register())
        self.assertIn("모두 비어 있습니다", self.session.lobby.snapshot()["notice"]["text"])
        blob = mlp(1)
        self.put(1, blob)
        self.server_has(self.server_model(1, blob))
        self.assertFalse(self.flow.register())
        self.assertIn("모두 서버에 올라가 있습니다", self.session.lobby.snapshot()["notice"]["text"])

    def test_하나라도_문제가_있으면_아무것도_올리지_않는다(self):
        self.put(1, mlp(1), "정상")
        self.put(2, mlp2(2, 300), "너무 큼")
        self.put(3, mlp(3), "정상 둘째")
        self.server_has()
        before = self.types()
        self.assertFalse(self.flow.register())
        self.assertEqual(self.types(), before, "서버로 아무것도 보내지 않았다")
        text = self.session.lobby.snapshot()["notice"]["text"]
        self.assertIn("아무것도 올리지 않았습니다", text)
        self.assertIn("2번 칸", text)
        self.assertIn("1,000,000", text)
        self.assertEqual(self.session.lobby.snapshot()["notice"]["kind"], "error")

    def test_문제를_모두_알려_준다(self):
        self.put(1, mlp2(1, 300), "큼 1")
        self.put(2, mlp2(2, 300), "큼 2")
        self.server_has()
        self.flow.register()
        text = self.session.lobby.snapshot()["notice"]["text"]
        self.assertIn("1번 칸", text)
        self.assertIn("2번 칸", text)

    def test_번들이_없으면_올리지_않는다(self):
        m = self.store.create("학습 중")
        self.store.assign_slot(1, m.id)
        self.server_has()
        self.assertFalse(self.flow.register())
        self.assertIn("번들이 없다", self.session.lobby.snapshot()["notice"]["text"])

    def test_서버에서_지우기와_올라간_칸(self):
        self.server_has(self.server_model(1, mlp(1)), self.server_model(3, mlp(2)))
        self.assertEqual(self.flow.registered_slots(), [1, 3])
        self.assertTrue(self.flow.delete_on_server(3))
        self.assertEqual(self.conn.sent[-1]["type"], "model_delete")

    def test_칸에_두고_비운다(self):
        m = self.store.create("a", bundle=mlp(1))
        self.flow.assign(2, m.id)
        self.assertEqual(self.store.slot_of(m.id), 2)
        self.flow.clear(2)
        self.assertIsNone(self.store.slot_of(m.id))

    # ---------- 훈련 랭킹 ----------

    def rec(self, weather="clear", **kw):
        from client.training import records
        args = {"finished": True, "time": 21.2, "distance": 55.0, "generation": 3, "seed": 7, "at": 1700000000.0}
        args.update(kw)
        return records.make(weather, args["seed"], args["finished"], args["time"], args["distance"], args["generation"], args["at"])

    def test_기록이_없으면_빈_값(self):
        self.assertEqual(self.flow.records_view(), {})
        self.assertEqual(self.flow.record_rules(), {"trackLength": 50.0, "duration": 30.0})

    def test_내_기록은_날씨별로_좋은_순이고_첫_줄이_이_PC의_최고(self):
        a = self.store.create("가", bundle=mlp(1))
        b = self.store.create("나", bundle=mlp(2))
        self.store.update_record(a.id, self.rec("clear", time=25.0))
        self.store.update_record(b.id, self.rec("clear", time=22.0, generation=9))
        self.store.update_record(a.id, self.rec("rain", finished=False, distance=12.0))
        view = self.flow.records_view()
        self.assertEqual(sorted(view), ["clear", "rain"])
        self.assertEqual([(r["modelId"], r["best"]) for r in view["clear"]], [(b.id, True), (a.id, False)])
        top = view["clear"][0]
        self.assertEqual((top["modelName"], top["generation"], top["finished"], top["time"], top["label"]), ("나", 9, True, 22.0, "완주 22.0초"))
        self.assertEqual((view["rain"][0]["label"], view["rain"][0]["best"]), ("미완주 12.0m", True))

    def test_읽을_수_없는_모델의_기록은_건너뛴다(self):
        a = self.store.create("가", bundle=mlp(1))
        self.store.update_record(a.id, self.rec())
        os.makedirs(os.path.join(self.store.root, "m50"))              # meta.json 이 없는 폴더
        self.assertEqual(list(self.flow.records_view()), ["clear"])

    def test_기록_올리기는_날씨마다_가장_좋은_기록을_모델_이름과_함께_보낸다(self):
        a = self.store.create("가", bundle=mlp(1))
        b = self.store.create("나", bundle=mlp(2))
        self.store.update_record(a.id, self.rec("clear", time=25.0))
        self.store.update_record(b.id, self.rec("clear", time=22.0))
        self.store.update_record(a.id, self.rec("dust", time=28.0))
        self.assertTrue(self.flow.submit_records())
        sent = [m for m in self.conn.sent if m["type"] == "record_submit"]
        self.assertEqual([(m["weather"], m["model_name"], m["time"]) for m in sent], [("clear", "나", 22.0), ("dust", "가", 28.0)])
        for m in sent:
            self.assertEqual((m["track_length"], m["duration"]), (50.0, 30.0))
            self.assertNotIn("model_id", m, "이 PC의 모델 번호는 서버에 보내지 않는다")

    def test_올릴_기록이_없으면_이유를_알린다(self):
        self.assertFalse(self.flow.submit_records())
        self.assertIn("올릴 기록이 없습니다", self.session.lobby.snapshot()["notice"]["text"])
        self.assertEqual([m for m in self.conn.sent if m["type"] == "record_submit"], [])

    def test_결과_알림에는_날씨_이름이_한국어로_나온다(self):
        a = self.store.create("가", bundle=mlp(1))
        self.store.update_record(a.id, self.rec("rain", time=28.0))
        self.flow.submit_records()
        req = next(m for m in self.conn.sent if m["type"] == "record_submit")
        self.session.lobby.handle({"type": "record_stored", "rid": req["rid"], "weather": "rain", "improved": True, "rank": 3, "total": 10})
        self.assertIn("비: 3위 / 10명", self.session.lobby.snapshot()["notice"]["text"])


if __name__ == "__main__":
    unittest.main()
