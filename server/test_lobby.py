"""lobby.py 단위 테스트 (Hub 를 거쳐서): 대표 모델 업로드(칸 1~3), 사설 방(옵션, 출전 선택, 봇), 경기, 리플레이.
소켓/워커/디스크 없이 시간을 건너뛰며 규칙만 시험한다.
워커 호출과 디스크는 껍데기의 일이라 여기서는 작업(UploadJob, MatchJob...)이 나오는지와, 그 결과를 알려 줬을 때의 동작만 본다.
실행: cd server && python3 -m unittest"""
import base64
import hashlib
import itertools
import random
import unittest

from hub import Config, DeleteModelJob, Hub, LoginJob, MatchJob, ReadModelJob, RecordJob, Send, UploadJob  # hub 가 저장소 루트를 import 경로에 넣어 준다
from common import wire
from records import RecordStore
from test_hub import FakeAccounts

REPORT = {"name": "내모델", "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 4321}
SLOTS = (1, 2, 3)


def make_cfg(**kw):
    """접속 수/에러 수 한도는 느슨하게 (여기서는 로비 규칙만 본다)."""
    return Config(**{"max_conns_per_addr": 99, "max_conns": 999, "max_errors": 10 ** 6, **kw})


class FakeModels:
    """ModelStore 의 메모리 캐시 쪽(has/info/slots/infos/total_bytes)만 흉내 낸다."""

    def __init__(self):
        self.data = {}   # (사용자, 칸) -> 메타 정보

    def has(self, user, slot):
        return (user, slot) in self.data

    def info(self, user, slot):
        return dict(self.data[(user, slot)]) if (user, slot) in self.data else None

    def slots(self, user):
        return [s for s in SLOTS if (user, s) in self.data]

    def infos(self, user):
        return [{"slot": s, **self.data[(user, s)]} for s in self.slots(user)]

    def total_bytes(self):
        return sum(i["size"] for i in self.data.values())

    def give(self, user, slot=1, name="m", size=10, fingerprint=None, generation=0):
        """fingerprint 를 안 주면 (사용자, 칸) 마다 다른 모델이다. 같은 모델을 흉내 내려면 같은 값을 준다."""
        self.data[(user, slot)] = {"name": name, "sha256": "0" * 64, "size": size, "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 1,
                                   "generation": generation, "fingerprint": fingerprint or f"fp-{user}-{slot}", "uploaded_at": 1.0}

    def take(self, user, slot=1):
        return self.data.pop((user, slot), None)


class World:
    """접속한 여러 사용자를 가진 Hub. 로그인 작업은 그 자리에서 처리하고, 나머지 작업은 호출한 쪽에 돌려준다."""

    def __init__(self, cfg=None, records=None):
        self.models = FakeModels()
        self.accounts = FakeAccounts()
        codes, ids = itertools.count(), itertools.count(1)
        self.hub = Hub(self.accounts, cfg or make_cfg(), self.models,
                       rng=lambda alphabet: alphabet[next(codes) % len(alphabet)],
                       new_match_id=lambda: f"m{next(ids)}", new_seed=lambda: 12345, records=records)
        self.now = 0.0
        self.cid = {}
        self._next = itertools.count(1)

    def join(self, user):
        cid = next(self._next)
        self.hub.connect(cid, f"10.0.{cid // 200}.{cid % 200}", self.now)
        out = self.send(cid, {"type": "login", "v": 1, "id": user, "password": "password-1"})
        assert any(a.msg.get("type") == "login_ok" for a in out if isinstance(a, Send)), out
        self.cid[user] = cid
        return cid

    def send(self, who, msg):
        cid = self.cid.get(who, who)
        actions = self.hub.on_message(cid, msg, self.now)
        out = []
        for a in actions:
            if isinstance(a, LoginJob):
                r = self.accounts.login_or_register(a.user_id, a.password, 0.0, a.allow_create)
                out += self.hub.finish_login(a, r, self.now)
            else:
                out.append(a)
        self.hub.check_invariants()
        return out

    def advance(self, seconds):
        self.now += seconds
        out = self.hub.tick(self.now)
        self.hub.check_invariants()
        return out

    def idle(self, seconds):
        """시간을 건너뛰되 접속한 사람은 ping 으로 연결을 유지한다 (유휴 시간 초과로 끊기지 않게)."""
        out = []
        while seconds > 0:
            step = min(seconds, 15.0)
            self.now += step
            seconds -= step
            for u in [u for u in self.cid if self.cid[u] in self.hub._conns]:
                self.send(u, {"type": "ping"})
            out += self.hub.tick(self.now)
            self.hub.check_invariants()
        return out

    def check(self):
        self.hub.check_invariants()


def msgs(actions, who, world=None):
    cid = world.cid.get(who, who) if world else who
    return [a.msg for a in actions if isinstance(a, Send) and a.conn_id == cid]


def of_type(actions, mtype):
    return [a for a in actions if isinstance(a, tuple) and type(a).__name__ == mtype]


def b64(data):
    return base64.b64encode(data).decode("ascii")


def codes_of(actions, w, who):
    return [m["code"] for m in msgs(actions, who, w) if m["type"] == "error"]


H64 = "a" * 64


def begin(size=10, slot=1, sha=H64, **kw):
    return {"type": "model_upload_begin", "slot": slot, "size": size, "sha256": sha, **kw}


def upload_all(w, user, blob, chunk=1000, slot=1):
    """업로드의 begin..end 를 보내고 마지막 end 의 결과 액션을 돌려준다."""
    out = w.send(user, begin(len(blob), slot, hashlib.sha256(blob).hexdigest()))
    assert msgs(out, user, w)[0]["type"] == "model_upload_ready", out
    for seq, off in enumerate(range(0, len(blob), chunk)):
        assert w.send(user, {"type": "model_upload_chunk", "seq": seq, "data": b64(blob[off:off + chunk])}) == []
    return w.send(user, {"type": "model_upload_end", "rid": 9})


def unit_row(lane, name, user="", slot=0, bot_id=""):
    return {"lane": lane, "name": name, "user": user, "slot": slot, "bot_id": bot_id, "distance": 10.0 - lane, "finished": False,
            "finish_time": -1.0, "dq": "", "dq_message": "", "dq_time": -1.0, "violations": 0, "max_fuel": 5}


def match_outcome(job, order=None, wall=1000.0, replay=b"R" * 100):
    """워커가 돌려줄 법한 성공 결과를 job(MatchJob) 에서 만든다. 라인 이름은 '아이디#칸', 봇은 봇 id. 기본 순위는 마지막 라인이 1등."""
    units = [unit_row(i, f"{u}#{slot}", u, slot) for i, (u, slot) in enumerate(job.entries)]
    for bot in job.spec["options"]["bots"]:
        units.append(unit_row(len(units), bot, bot_id=bot))
    summary = {"seed": job.spec["seed"], "config": dict(job.spec["config"]), "options": job.spec["options"], "units": units,
               "ranking": list(reversed(range(len(units)))) if order is None else list(order), "time_used": 10.0}
    return {"ok": True, "summary": summary, "replay": replay, "wall": wall}


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.w.join("alice")

    def test_업로드의_정상_경로(self):
        blob = bytes(range(256)) * 20  # 5120 바이트, 6개 청크
        out = upload_all(self.w, "alice", blob, slot=2)
        jobs = of_type(out, "UploadJob")
        self.assertEqual(len(jobs), 1)
        self.assertEqual((jobs[0].user, jobs[0].slot, jobs[0].blob, jobs[0].sha256, jobs[0].rid),
                         ("alice", 2, blob, hashlib.sha256(blob).hexdigest(), 9))
        info = {"name": "내모델", "sha256": jobs[0].sha256, "size": len(blob), "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 4321, "uploaded_at": 5.0}
        done = self.w.hub.finish_upload(jobs[0], {"kind": "stored", "info": info, "replaced": False}, 1.0)
        m = msgs(done, "alice", self.w)[0]
        self.assertEqual((m["type"], m["slot"], m["replaced"], m["name"], m["size"], m["rid"]), ("model_stored", 2, False, "내모델", len(blob), 9))
        self.w.check()

    def test_begin_은_청크_크기를_알려_준다(self):
        out = self.w.send("alice", begin(slot=3, rid=1))
        self.assertEqual(msgs(out, "alice", self.w)[0], {"type": "model_upload_ready", "slot": 3, "chunk_size": 32768, "rid": 1})

    def test_가득_찬_청크_메시지도_프레임_한도_안이다(self):
        msg = {"type": "model_upload_chunk", "seq": 123456, "data": b64(bytes(self.w.hub.cfg.chunk_size)), "rid": "x" * 64}
        self.assertLessEqual(len(wire.encode(msg)) - 4, wire.MAX_FRAME)

    def test_begin_검사(self):
        for bad in (0, -1, 17 * 1024 * 1024, 1.5, True, "10", None):
            with self.subTest(size=bad):
                self.assertEqual(codes_of(self.w.send("alice", begin(size=bad)), self.w, "alice"), ["invalid_size"])
        for bad in ("abc", "g" * 64, "a" * 63, 5, None):
            with self.subTest(sha=bad):
                self.assertEqual(codes_of(self.w.send("alice", begin(sha=bad)), self.w, "alice"), ["bad_message"])
        for bad in (0, 4, -1, 1.0, True, "1", None, [1]):
            with self.subTest(slot=bad):
                self.assertEqual(codes_of(self.w.send("alice", begin(slot=bad)), self.w, "alice"), ["bad_slot"])
        out = self.w.send("alice", {"type": "model_upload_begin", "size": 10, "sha256": H64})  # 칸을 안 주면 거절한다
        self.assertEqual(codes_of(out, self.w, "alice"), ["bad_slot"])

    def test_세_칸_모두_올릴_수_있다(self):
        for slot in SLOTS:
            job = of_type(upload_all(self.w, "alice", f"model-{slot}".encode(), slot=slot), "UploadJob")[0]
            self.assertEqual(job.slot, slot)
            self.w.hub.finish_upload(job, {"kind": "stored", "info": {**REPORT, "sha256": "x", "size": 7, "uploaded_at": 1.0}, "replaced": False}, 1.0)
        self.assertEqual(self.w.hub.lobby.uploads, {})

    def test_sha256_은_대문자도_받는다(self):
        blob = b"x" * 50
        self.w.send("alice", begin(50, sha=hashlib.sha256(blob).hexdigest().upper()))
        self.w.send("alice", {"type": "model_upload_chunk", "seq": 0, "data": b64(blob)})
        self.assertEqual(len(of_type(self.w.send("alice", {"type": "model_upload_end"}), "UploadJob")), 1)

    def test_업로드는_한_번에_하나(self):
        self.w.send("alice", begin())
        self.assertEqual(codes_of(self.w.send("alice", begin(slot=2)), self.w, "alice"), ["upload_in_progress"])

    def test_동시_업로드_수_한도와_해제(self):
        users = [f"user{i}" for i in range(self.w.hub.cfg.max_uploads + 1)]
        for u in users:
            self.w.join(u)
        for u in users[:-1]:
            self.assertEqual(msgs(self.w.send(u, begin()), u, self.w)[0]["type"], "model_upload_ready")
        self.assertEqual(codes_of(self.w.send(users[-1], begin()), self.w, users[-1]), ["uploads_busy"])
        self.w.send(users[0], {"type": "model_upload_cancel"})  # 하나가 끝나면 자리가 난다
        self.assertEqual(msgs(self.w.send(users[-1], begin()), users[-1], self.w)[0]["type"], "model_upload_ready")

    def test_서버_전체_저장_용량_한도(self):
        w = World(make_cfg(max_total_model_bytes=100))
        w.join("alice")
        w.join("bob")
        w.models.give("alice", 1, size=60)
        self.assertEqual(codes_of(w.send("alice", begin(50, slot=2)), w, "alice"), ["storage_full"])  # 새 칸: 60 + 50 > 100
        self.assertEqual(msgs(w.send("alice", begin(40, slot=2)), "alice", w)[0]["type"], "model_upload_ready")  # 60 + 40 = 100
        w.send("alice", {"type": "model_upload_cancel"})
        self.assertEqual(msgs(w.send("alice", begin(100, slot=1)), "alice", w)[0]["type"], "model_upload_ready")  # 덮어쓰면 그 칸의 옛 크기는 빠진다
        w.send("alice", {"type": "model_upload_cancel"})
        self.assertEqual(codes_of(w.send("alice", begin(101, slot=1)), w, "alice"), ["storage_full"])

    def test_받는_중인_업로드도_용량에_넣는다(self):
        w = World(make_cfg(max_total_model_bytes=100))
        w.join("alice")
        w.join("bob")
        self.assertEqual(msgs(w.send("alice", begin(70)), "alice", w)[0]["type"], "model_upload_ready")
        self.assertEqual(codes_of(w.send("bob", begin(40)), w, "bob"), ["storage_full"])  # 70 + 40 > 100: 동시에 받는 것까지 합한다
        w.send("alice", {"type": "model_upload_cancel"})
        self.assertEqual(msgs(w.send("bob", begin(40)), "bob", w)[0]["type"], "model_upload_ready")

    def test_청크_오류는_업로드를_취소한다(self):
        cases = {
            "순서가 다름": {"seq": 1, "data": b64(b"abc")},
            "base64 가 아님": {"seq": 0, "data": "!!!not base64!!!"},
            "빈 데이터": {"seq": 0, "data": ""},
            "문자열이 아님": {"seq": 0, "data": 5},
            "seq 가 정수가 아님": {"seq": "0", "data": b64(b"abc")},
            "선언보다 많음": {"seq": 0, "data": b64(b"x" * 11)},
        }
        for name, chunk in cases.items():
            with self.subTest(name):
                w = World()
                w.join("alice")
                w.send("alice", begin())
                self.assertEqual(codes_of(w.send("alice", {"type": "model_upload_chunk", **chunk}), w, "alice"), ["bad_chunk"])
                self.assertEqual(codes_of(w.send("alice", {"type": "model_upload_chunk", "seq": 0, "data": b64(b"abc")}), w, "alice"), ["no_upload"])  # 취소됐다

    def test_청크_크기_한도는_선언한_크기와_따로_본다(self):
        """선언한 size 가 충분히 커도 청크 하나는 chunk_size 를 넘을 수 없다 (넘는 청크는 base64 가 프레임 한도에 가까워진다)."""
        size = 4 * self.w.hub.cfg.chunk_size
        self.w.send("alice", begin(size))
        out = self.w.send("alice", {"type": "model_upload_chunk", "seq": 0, "data": b64(bytes(self.w.hub.cfg.chunk_size + 1))})
        self.assertEqual(codes_of(out, self.w, "alice"), ["bad_chunk"])
        self.assertEqual(self.w.hub.lobby.uploads, {})
        self.w.send("alice", begin(size))  # 딱 chunk_size 는 받는다
        self.assertEqual(self.w.send("alice", {"type": "model_upload_chunk", "seq": 0, "data": b64(bytes(self.w.hub.cfg.chunk_size))}), [])

    def test_중복_청크와_건너뛴_청크(self):
        self.w.send("alice", begin(100))
        self.assertEqual(self.w.send("alice", {"type": "model_upload_chunk", "seq": 0, "data": b64(b"a" * 10)}), [])
        out = self.w.send("alice", {"type": "model_upload_chunk", "seq": 0, "data": b64(b"a" * 10)})  # 같은 청크를 또 보냄
        self.assertEqual(codes_of(out, self.w, "alice"), ["bad_chunk"])

    def test_끝에서_크기와_해시를_확인한다(self):
        w = self.w
        digest = hashlib.sha256(b"0123456789").hexdigest()
        w.send("alice", begin(10, sha=digest))
        w.send("alice", {"type": "model_upload_chunk", "seq": 0, "data": b64(b"01234")})
        self.assertEqual(codes_of(w.send("alice", {"type": "model_upload_end"}), w, "alice"), ["bad_chunk"])  # 모자람
        w.send("alice", begin(10, sha=digest))
        w.send("alice", {"type": "model_upload_chunk", "seq": 0, "data": b64(b"0123456780")})  # 한 바이트가 다름
        self.assertEqual(codes_of(w.send("alice", {"type": "model_upload_end"}), w, "alice"), ["checksum_mismatch"])
        self.assertEqual(codes_of(w.send("alice", {"type": "model_upload_end"}), w, "alice"), ["no_upload"])  # 해시가 틀리면 취소된다

    def test_begin_없이_chunk_end_cancel(self):
        for msg in ({"type": "model_upload_chunk", "seq": 0, "data": b64(b"x")}, {"type": "model_upload_end"}, {"type": "model_upload_cancel"}):
            with self.subTest(msg["type"]):
                self.assertEqual(codes_of(self.w.send("alice", msg), self.w, "alice"), ["no_upload"])

    def test_취소하면_자리가_난다(self):
        self.w.send("alice", begin())
        self.assertEqual(msgs(self.w.send("alice", {"type": "model_upload_cancel", "rid": 4}), "alice", self.w)[0], {"type": "model_upload_cancelled", "rid": 4})
        self.assertEqual(self.w.hub.lobby.uploads, {})

    def _end_with_job(self, blob=b"hello world!", slot=1):
        return of_type(upload_all(self.w, "alice", blob, slot=slot), "UploadJob")[0]

    def test_검증에서_거절되면_그_이유를_알려_주고_자리가_난다(self):
        job = self._end_with_job(slot=3)
        err = {"source": "runner", "code": "out_of_fuel", "message": "연산량 초과"}
        m = msgs(self.w.hub.finish_upload(job, {"kind": "rejected", "error": err}, 1.0), "alice", self.w)[0]
        self.assertEqual((m["type"], m["slot"], m["source"], m["code"], m["rid"]), ("model_rejected", 3, "runner", "out_of_fuel", 9))
        self.assertEqual(self.w.hub.lobby.uploads, {})

    def test_워커를_쓸_수_없거나_실패하면_오류로_알린다(self):
        job = self._end_with_job()
        out = self.w.hub.finish_upload(job, {"kind": "unavailable", "message": "소켓 없음"}, 1.0)
        self.assertEqual(codes_of(out, self.w, "alice"), ["worker_unavailable"])
        job = self._end_with_job()
        out = self.w.hub.finish_upload(job, {"kind": "failed", "code": "queue_full", "message": "밀려 있음"}, 1.0)
        m = msgs(out, "alice", self.w)[0]
        self.assertEqual((m["code"], m["worker_code"]), ("worker_failed", "queue_full"))

    def test_검증_중에는_다른_업로드와_타임아웃이_끼어들지_않는다(self):
        self._end_with_job()
        self.assertEqual(codes_of(self.w.send("alice", begin()), self.w, "alice"), ["upload_in_progress"])
        self.assertEqual(codes_of(self.w.send("alice", {"type": "model_upload_chunk", "seq": 0, "data": b64(b"x")}), self.w, "alice"), ["no_upload"])
        self.assertEqual(codes_of(self.w.send("alice", {"type": "model_upload_end"}), self.w, "alice"), ["no_upload"])  # 검사를 두 번 맡기지 않는다
        self.assertEqual(codes_of(self.w.send("alice", {"type": "model_upload_cancel"}), self.w, "alice"), ["no_upload"])  # 검사가 시작된 뒤에는 취소할 수 없다
        self.assertEqual(self.w.idle(self.w.hub.cfg.upload_timeout + 30), [])  # 검증 중에는 타임아웃으로 취소하지 않는다 (워커의 한도가 있다)
        self.assertEqual(len(self.w.hub.lobby.uploads), 1)

    def test_업로드_시간_초과(self):
        self.w.send("alice", begin())
        out = self.w.idle(self.w.hub.cfg.upload_timeout + 1)
        self.assertEqual(codes_of(out, self.w, "alice"), ["upload_timeout"])
        self.assertEqual(self.w.hub.lobby.uploads, {})

    def test_연결이_끊기면_업로드_자리가_난다(self):
        self.w.send("alice", begin())
        self.w.hub.disconnect(self.w.cid["alice"])
        self.assertEqual(self.w.hub.lobby.uploads, {})

    def test_검증_중에_연결이_끊기면_결과는_버려지고_자리는_난다(self):
        job = self._end_with_job()
        self.w.hub.disconnect(self.w.cid["alice"])
        self.assertEqual(self.w.hub.finish_upload(job, {"kind": "stored", "info": REPORT, "replaced": False}, 1.0), [])
        self.assertEqual(self.w.hub.lobby.uploads, {})
        self.w.check()

    def test_같은_아이디로_다시_로그인해_옛_연결이_쫓겨나면_옛_연결의_결과는_버려진다(self):
        job = self._end_with_job()
        self.w.join("alice")  # 새 연결이 이긴다
        out = self.w.hub.finish_upload(job, {"kind": "stored", "info": {**REPORT, "sha256": "x", "size": 1, "uploaded_at": 1.0}, "replaced": False}, 1.0)
        self.assertEqual([a for a in out if isinstance(a, Send) and a.conn_id == job.conn_id], [])

    def test_모델_정보는_칸_목록이다(self):
        m = msgs(self.w.send("alice", {"type": "model_info", "rid": 1}), "alice", self.w)[0]
        self.assertEqual(m, {"type": "model_info", "slots": [1, 2, 3], "models": [], "rid": 1})
        self.w.models.give("alice", 3, name="셋째")
        self.w.models.give("alice", 1, name="첫째")
        m = msgs(self.w.send("alice", {"type": "model_info"}), "alice", self.w)[0]
        self.assertEqual([(x["slot"], x["name"]) for x in m["models"]], [(1, "첫째"), (3, "셋째")])  # 칸 순서
        self.assertEqual((m["models"][0]["obs_dim"], m["models"][0]["act_dim"], m["models"][0]["size"]), (38, 10, 10))
        self.w.join("bob")
        self.assertEqual(msgs(self.w.send("bob", {"type": "model_info"}), "bob", self.w)[0]["models"], [])  # 남의 모델은 안 보인다

    def test_삭제는_칸을_정해서(self):
        self.w.models.give("alice", 2)
        out = self.w.send("alice", {"type": "model_delete", "slot": 2, "rid": 2})
        job = of_type(out, "DeleteModelJob")[0]
        self.assertEqual((job.user, job.slot, job.rid), ("alice", 2, 2))
        m = msgs(self.w.hub.finish_delete(job, True, 1.0), "alice", self.w)[0]
        self.assertEqual((m["type"], m["slot"], m["existed"], m["rid"]), ("model_deleted", 2, True, 2))
        for bad in (0, 4, None, "1", True, 1.0):
            with self.subTest(slot=bad):
                self.assertEqual(codes_of(self.w.send("alice", {"type": "model_delete", "slot": bad}), self.w, "alice"), ["bad_slot"])
        self.assertEqual(codes_of(self.w.send("alice", {"type": "model_delete"}), self.w, "alice"), ["bad_slot"])

    def test_로그인_전에는_쓸_수_없다(self):
        w = World()
        w.hub.connect(50, "9.9.9.9", 0.0)
        out = w.hub.on_message(50, begin(), 0.0)
        self.assertEqual([a.msg["code"] for a in out if isinstance(a, Send)], ["not_logged_in"])

    def test_로비_기능이_꺼진_Hub_는_모르는_종류로_답한다(self):
        h = Hub(FakeAccounts(), Config())
        h.connect(1, "1.1.1.1", 0.0)
        for a in h.on_message(1, {"type": "login", "v": 1, "id": "alice", "password": "password-1"}, 0.0):
            if isinstance(a, LoginJob):
                h.finish_login(a, FakeAccounts().login_or_register(a.user_id, a.password, 0.0), 0.0)
        out = h.on_message(1, {"type": "room_create"}, 1.0)
        self.assertEqual([a.msg["code"] for a in out if isinstance(a, Send)], ["unknown_type"])


class RoomTests(unittest.TestCase):
    def setUp(self):
        self.w = World()
        for u in ("alice", "bob", "carol"):
            self.w.join(u)

    def create(self, user="alice", **kw):
        """열린 방을 만든다(다른 사람이 들어오려면 열려 있어야 한다). options 를 주면 거기에 open 이 없을 때만 True 로 채운다."""
        kw["options"] = {"open": True, **kw.get("options", {})}
        out = self.w.send(user, {"type": "room_create", **kw})
        return msgs(out, user, self.w)[0]

    def test_방_만들기(self):
        m = msgs(self.w.send("alice", {"type": "room_create", "rid": 1}), "alice", self.w)[0]  # 기본은 열지 않는 방이다
        self.assertEqual((m["type"], m["host"], m["state"], m["match_id"], m["rid"]), ("room_state", "alice", "open", None, 1))
        self.assertEqual(len(m["code"]), 6)
        self.assertTrue(set(m["code"]) <= set("ABCDEFGHJKLMNPQRSTUVWXYZ23456789"))
        self.assertEqual(m["members"], [{"id": "alice", "models": [], "entries": []}])
        self.assertEqual((m["config"], m["max_members"]), ({}, 16))
        self.assertEqual(m["options"], {"kind": "private", "models_per_player": 1, "lanes": 8, "bots": [], "open": False})

    def test_코드는_서로_다르고_중복되지_않는다(self):
        w = World()
        users = [f"user{i:02d}" for i in range(10)]
        for u in users:
            w.join(u)
        seen = {msgs(w.send(u, {"type": "room_create"}), u, w)[0]["code"] for u in users}
        self.assertEqual(len(seen), 10)

    def test_한_사람은_방_하나(self):
        self.create()
        self.assertEqual(codes_of(self.w.send("alice", {"type": "room_create"}), self.w, "alice"), ["already_in_room"])
        self.assertEqual(codes_of(self.w.send("alice", {"type": "room_join", "code": "AAAAAA"}), self.w, "alice"), ["already_in_room"])

    def test_설정_검사(self):
        ok = self.create("bob", config={"weather": "rain", "duration": 20, "track_length": 150.5})
        self.assertEqual(ok["config"], {"weather": "rain", "duration": 20, "track_length": 150.5})
        for name, cfg in {"객체가 아님": "x", "숫자": 5, "null": None, "빈 목록": [], "목록": ["weather"], "모르는 항목": {"nope": 1}, "weather 형식": {"weather": "Rain!"}, "모르는 날씨": {"weather": "snow"},
                          "weather 가 문자열이 아님": {"weather": 5}, "duration 너무 짧음": {"duration": 1}, "duration 너무 김": {"duration": 61},
                          "duration NaN": {"duration": float("nan")}, "track 너무 짧음": {"track_length": 19}, "track 너무 김": {"track_length": 501},
                          "bool": {"duration": True}, "문자열 수": {"duration": "30"}}.items():
            with self.subTest(name):
                w = World()
                w.join("zed")
                self.assertEqual(codes_of(w.send("zed", {"type": "room_create", "config": cfg}), w, "zed"), ["bad_message"])

    def test_날씨는_아는_것만(self):
        for weather in ("clear", "dust", "rain"):
            self.assertEqual(World().hub.lobby._check_config({"weather": weather}), ({"weather": weather}, None))

    def test_방_옵션_검사(self):
        ok = self.create("bob", options={"models_per_player": 3, "lanes": 12, "bots": ["lurcher", "lurcher", "limp"]})
        self.assertEqual(ok["options"], {"kind": "private", "models_per_player": 3, "lanes": 12, "bots": ["lurcher", "lurcher", "limp"], "open": True})
        partial = self.create("carol", options={"models_per_player": 2, "open": False})  # 빠진 항목은 기본값
        self.assertEqual(partial["options"], {"kind": "private", "models_per_player": 2, "lanes": 8, "bots": [], "open": False})
        cases = {
            "객체가 아님(문자열)": ("x", "bad_room_options"), "객체가 아님(숫자)": (5, "bad_room_options"), "객체가 아님(null)": (None, "bad_room_options"),
            "객체가 아님(빈 목록)": ([], "bad_room_options"), "객체가 아님(목록)": (["kind"], "bad_room_options"), "모르는 항목": ({"nope": 1}, "bad_room_options"),
            "종류가 모름": ({"kind": "arena"}, "bad_room_kind"), "종류가 문자열이 아님": ({"kind": 1}, "bad_room_kind"),
            "훈련장은 서버에 없음": ({"kind": "training"}, "bad_room_kind"),
            "개인당 0": ({"models_per_player": 0}, "bad_models_per_player"), "개인당 4": ({"models_per_player": 4}, "bad_models_per_player"),
            "개인당 bool": ({"models_per_player": True}, "bad_models_per_player"), "개인당 실수": ({"models_per_player": 2.0}, "bad_models_per_player"),
            "라인 수 0": ({"lanes": 0}, "bad_lanes"), "라인 수가 서버 상한(16) 초과": ({"lanes": 17}, "bad_lanes"), "라인 수 bool": ({"lanes": True}, "bad_lanes"),
            "라인 수 실수": ({"lanes": 8.0}, "bad_lanes"), "라인 수 문자열": ({"lanes": "8"}, "bad_lanes"),
            "open 이 bool 이 아님(1)": ({"open": 1}, "bad_open"), "open 이 문자열": ({"open": "true"}, "bad_open"), "open 이 null": ({"open": None}, "bad_open"),
            "봇이 목록이 아님": ({"bots": "lurcher"}, "bad_bots"), "봇 id 가 문자열이 아님": ({"bots": [1]}, "bad_bots"),
            "없는 봇": ({"bots": ["nobody"]}, "unknown_bot"),
            "봇이 기본 라인 수(8)보다 많음": ({"bots": ["limp"] * 9}, "too_many_units"), "봇이 라인 수보다 많음": ({"lanes": 2, "bots": ["limp"] * 3}, "too_many_units"),
        }
        for name, (options, code) in cases.items():
            with self.subTest(name):
                w = World()
                w.join("zed")
                self.assertEqual(codes_of(w.send("zed", {"type": "room_create", "options": options}), w, "zed"), [code])
                self.assertEqual(w.hub.lobby.rooms, {})  # 거절하면 방이 만들어지지 않는다

    def test_봇은_라인_수까지(self):
        self.assertEqual(len(self.create("bob", options={"bots": ["limp"] * 8})["options"]["bots"]), 8)  # 기본 라인 수 8
        self.assertEqual(len(self.create("carol", options={"lanes": 16, "bots": ["limp"] * 16})["options"]["bots"]), 16)

    def test_방_수_한도(self):
        w = World(make_cfg(max_rooms=2))
        for u in ("u1aa", "u2bb", "u3cc"):
            w.join(u)
        for u in ("u1aa", "u2bb"):
            self.assertEqual(msgs(w.send(u, {"type": "room_create"}), u, w)[0]["type"], "room_state")
        self.assertEqual(codes_of(w.send("u3cc", {"type": "room_create"}), w, "u3cc"), ["room_limit"])

    def test_코드로_입장하면_모두에게_방_상태가_간다(self):
        code = self.create()["code"]
        out = self.w.send("bob", {"type": "room_join", "code": code.lower(), "rid": 3})  # 소문자로 쳐도 된다
        mine = msgs(out, "bob", self.w)
        self.assertEqual((mine[0]["type"], mine[0]["rid"], [x["id"] for x in mine[0]["members"]]), ("room_state", 3, ["alice", "bob"]))
        theirs = msgs(out, "alice", self.w)
        self.assertEqual((len(theirs), theirs[0]["type"], "rid" in theirs[0]), (1, "room_state", False))  # 밀어 주는 메시지에는 rid 가 없다
        self.assertEqual(msgs(out, "carol", self.w), [])

    def test_입장_실패(self):
        self.create()
        for bad in ("ZZZZZZ", "", "x" * 40, 5, None, ["A"]):
            with self.subTest(code=bad):
                self.assertEqual(codes_of(self.w.send("bob", {"type": "room_join", "code": bad}), self.w, "bob"), ["no_such_room"])
        self.assertEqual(codes_of(self.w.send("bob", {"type": "room_join"}), self.w, "bob"), ["no_such_room"])

    def test_방이_가득_차면_입장_못_한다(self):
        w = World(make_cfg(room_max_members=2))
        for u in ("u1aa", "u2bb", "u3cc"):
            w.join(u)
        code = msgs(w.send("u1aa", {"type": "room_create", "options": {"open": True}}), "u1aa", w)[0]["code"]
        w.send("u2bb", {"type": "room_join", "code": code})
        self.assertEqual(codes_of(w.send("u3cc", {"type": "room_join", "code": code}), w, "u3cc"), ["room_full"])

    def test_나가기와_방장_교체(self):
        code = self.create()["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        self.w.send("carol", {"type": "room_join", "code": code})
        out = self.w.send("alice", {"type": "room_leave", "rid": 5})  # 방장이 나간다
        self.assertEqual(msgs(out, "alice", self.w), [{"type": "room_left", "rid": 5}])
        m = msgs(out, "bob", self.w)[0]
        self.assertEqual((m["host"], [x["id"] for x in m["members"]]), ("bob", ["bob", "carol"]))  # 먼저 들어온 사람이 방장
        self.assertEqual(codes_of(self.w.send("alice", {"type": "room_leave"}), self.w, "alice"), ["not_in_room"])
        self.assertEqual(msgs(self.w.send("alice", {"type": "room_create"}), "alice", self.w)[0]["type"], "room_state")  # 다시 만들 수 있다

    def test_마지막_사람이_나가면_방이_없어진다(self):
        code = self.create()["code"]
        self.w.send("alice", {"type": "room_leave"})
        self.assertEqual(self.w.hub.lobby.rooms, {})
        self.assertEqual(codes_of(self.w.send("bob", {"type": "room_join", "code": code}), self.w, "bob"), ["no_such_room"])

    def test_접속이_끊기면_방에서_빠지고_남은_사람에게_알린다(self):
        code = self.create()["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        out = self.w.hub.disconnect(self.w.cid["alice"])  # 방장이 끊긴다
        m = msgs(out, "bob", self.w)[0]
        self.assertEqual((m["type"], m["host"], [x["id"] for x in m["members"]]), ("room_state", "bob", ["bob"]))
        self.w.check()

    def test_같은_아이디로_다시_로그인하면_방에서_빠진다(self):
        code = self.create()["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        self.w.join("bob")  # bob 의 새 연결이 옛 연결을 쫓아낸다
        self.assertNotIn("bob", self.w.hub.lobby.rooms[code].members)
        self.assertEqual(codes_of(self.w.send("bob", {"type": "room_leave"}), self.w, "bob"), ["not_in_room"])
        self.w.check()

    def test_방에는_보유_칸과_출전_칸이_보이고_들어올_때_가장_낮은_칸이_기본_출전이다(self):
        self.w.models.give("alice", 2)
        self.w.models.give("alice", 3)
        code = self.create()["code"]
        self.w.models.give("bob", 3)
        out = self.w.send("bob", {"type": "room_join", "code": code})
        self.assertEqual(msgs(out, "bob", self.w)[0]["members"], [{"id": "alice", "models": [2, 3], "entries": [2]}, {"id": "bob", "models": [3], "entries": [3]}])
        out = self.w.send("carol", {"type": "room_join", "code": code})  # 모델이 없으면 출전도 없다
        self.assertEqual(msgs(out, "carol", self.w)[0]["members"][2], {"id": "carol", "models": [], "entries": []})

    def test_모델을_새_칸에_처음_올리면_방에_알린다(self):
        code = self.create()["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        job = of_type(upload_all(self.w, "bob", b"x" * 50, slot=2), "UploadJob")[0]
        self.w.models.give("bob", 2)  # 껍데기가 저장소에 넣은 뒤에 알려 준다
        out = self.w.hub.finish_upload(job, {"kind": "stored", "info": self.w.models.info("bob", 2), "replaced": False}, 1.0)
        self.assertEqual([m["type"] for m in msgs(out, "bob", self.w)], ["model_stored", "room_state"])
        pushed = msgs(out, "alice", self.w)
        self.assertEqual([m["type"] for m in pushed], ["room_state"])
        self.assertEqual(pushed[0]["members"], [{"id": "alice", "models": [], "entries": []}, {"id": "bob", "models": [2], "entries": []}])  # 출전은 직접 고른다
        self.assertNotIn("rid", pushed[0])

    def test_모델을_덮어쓰면_방에_알리지_않는다(self):
        code = self.create()["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        self.w.models.give("bob", 1)
        job = of_type(upload_all(self.w, "bob", b"y" * 50, slot=1), "UploadJob")[0]
        out = self.w.hub.finish_upload(job, {"kind": "stored", "info": self.w.models.info("bob", 1), "replaced": True}, 1.0)
        self.assertEqual([m["type"] for m in msgs(out, "bob", self.w)], ["model_stored"])
        self.assertEqual(msgs(out, "alice", self.w), [])

    def test_모델을_지우면_방에_알리고_그_칸의_출전을_뺀다(self):
        self.w.models.give("alice", 1)
        self.w.models.give("alice", 2)
        code = self.create("alice", options={"models_per_player": 2})["code"]
        self.w.send("alice", {"type": "room_entry", "slots": [1, 2]})
        self.w.send("bob", {"type": "room_join", "code": code})
        job = of_type(self.w.send("alice", {"type": "model_delete", "slot": 2}), "DeleteModelJob")[0]
        self.w.models.take("alice", 2)
        out = self.w.hub.finish_delete(job, True, 1.0)
        self.assertEqual([m["type"] for m in msgs(out, "alice", self.w)], ["model_deleted", "room_state"])
        self.assertEqual(msgs(out, "bob", self.w)[0]["members"][0], {"id": "alice", "models": [1], "entries": [1]})
        self.w.check()

    def test_경기_설정은_방장만_바꾼다(self):
        code = self.create("alice", config={"duration": 20}, options={"models_per_player": 2, "bots": ["limp"]})["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        self.assertEqual(codes_of(self.w.send("bob", {"type": "room_set", "config": {"weather": "rain"}}), self.w, "bob"), ["not_host"])
        out = self.w.send("alice", {"type": "room_set", "config": {"weather": "rain", "duration": 10}, "rid": 1})
        m = msgs(out, "alice", self.w)[0]
        self.assertEqual((m["config"], m["rid"]), ({"weather": "rain", "duration": 10}, 1))  # 통째로 바뀐다 (빠진 항목은 기본값)
        self.assertEqual(m["options"], {"kind": "private", "models_per_player": 2, "lanes": 8, "bots": ["limp"], "open": True})  # 옵션은 그대로
        self.assertEqual(msgs(out, "bob", self.w)[0]["config"], {"weather": "rain", "duration": 10})
        self.assertEqual(codes_of(self.w.send("alice", {"type": "room_set", "config": {"duration": 1}}), self.w, "alice"), ["bad_message"])
        self.assertEqual(codes_of(self.w.send("alice", {"type": "room_set"}), self.w, "alice"), ["bad_message"])  # config 가 없으면 바꿀 것이 없다
        self.assertEqual(codes_of(self.w.send("carol", {"type": "room_set", "config": {}}), self.w, "carol"), ["not_in_room"])

    def test_방_옵션은_만든_뒤에_바꿀_수_없다(self):
        """사용자 결정(C-10): 다르게 하려면 새 방을 만든다. 그래서 이미 낸 모델을 어떻게 할지 같은 문제도 없다."""
        code = self.create("alice", config={"duration": 20}, options={"models_per_player": 2, "bots": ["limp"]})["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        room = self.w.hub.lobby.rooms[code]
        before = (dict(room.config), dict(room.options))
        for msg in ({"options": {"bots": []}}, {"options": {}}, {"options": None}, {"config": {"duration": 30}, "options": {"models_per_player": 3}}):
            with self.subTest(msg=msg):
                self.assertEqual(codes_of(self.w.send("alice", {"type": "room_set", **msg}), self.w, "alice"), ["options_locked"])
                self.assertEqual((room.config, room.options), before)  # config 도 같이 안 바뀐다
        self.assertEqual(codes_of(self.w.send("bob", {"type": "room_set", "options": {}}), self.w, "bob"), ["not_host"])  # 방장이 아니면 그 에러가 먼저다

    def test_출전_선택(self):
        for slot in (1, 2, 3):
            self.w.models.give("alice", slot)
        code = self.create("alice", options={"models_per_player": 2})["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        out = self.w.send("alice", {"type": "room_entry", "slots": [3, 1], "rid": 4})
        mine = msgs(out, "alice", self.w)[0]
        self.assertEqual((mine["type"], mine["rid"], mine["members"][0]["entries"]), ("room_state", 4, [1, 3]))  # 칸 순서로 정렬된다
        self.assertEqual(msgs(out, "bob", self.w)[0]["members"][0]["entries"], [1, 3])
        self.assertNotIn("rid", msgs(out, "bob", self.w)[0])
        out = self.w.send("alice", {"type": "room_entry", "slots": []})  # 구경만
        self.assertEqual(msgs(out, "alice", self.w)[0]["members"][0]["entries"], [])

    def test_출전_선택_검사(self):
        for slot in (1, 2, 3):
            self.w.models.give("alice", slot)
        self.create("alice", options={"models_per_player": 2})
        cases = {"칸이 3개": ({"slots": [1, 2, 3]}, "too_many_models"), "같은 칸 둘": ({"slots": [1, 1]}, "duplicate_entry"),
                 "없는 칸 번호": ({"slots": [4]}, "bad_slot"), "칸이 정수가 아님": ({"slots": ["1"]}, "bad_slot"), "bool": ({"slots": [True]}, "bad_slot"),
                 "목록이 아님": ({"slots": 1}, "bad_message"), "slots 없음": ({}, "bad_message")}
        for name, (msg, code) in cases.items():
            with self.subTest(name):
                self.assertEqual(codes_of(self.w.send("alice", {"type": "room_entry", **msg}), self.w, "alice"), [code])
        self.w.models.take("alice", 2)
        out = self.w.send("alice", {"type": "room_entry", "slots": [1, 2]})  # 모델이 없는 칸
        m = [m for m in msgs(out, "alice", self.w) if m["type"] == "error"][0]
        self.assertEqual((m["code"], m["slot"]), ("no_model_in_slot", 2))
        self.assertEqual(self.w.hub.lobby.rooms[list(self.w.hub.lobby.rooms)[0]].entries["alice"], [1])  # 거절되면 그대로
        self.assertEqual(codes_of(self.w.send("bob", {"type": "room_entry", "slots": []}), self.w, "bob"), ["not_in_room"])

    def test_열려_있지_않은_방에는_들어갈_수_없다(self):
        code = msgs(self.w.send("alice", {"type": "room_create", "options": {"open": False}}), "alice", self.w)[0]["code"]
        self.assertEqual(codes_of(self.w.send("bob", {"type": "room_join", "code": code}), self.w, "bob"), ["room_not_open"])
        self.assertEqual(list(self.w.hub.lobby.rooms[code].members), ["alice"])
        self.assertEqual(codes_of(self.w.send("bob", {"type": "room_join", "code": "ZZZZZZ"}), self.w, "bob"), ["no_such_room"])  # 없는 방과 구별된다

    def test_열린_방_목록(self):
        w = World(make_cfg(room_max_members=2))
        for u in ("u1aa", "u2bb", "u3cc", "u4dd"):
            w.join(u)
        self.assertEqual(msgs(w.send("u1aa", {"type": "room_list", "rid": 1}), "u1aa", w)[0], {"type": "room_list", "rooms": [], "rid": 1})
        closed = msgs(w.send("u1aa", {"type": "room_create"}), "u1aa", w)[0]["code"]  # 열지 않은 방은 목록에 없다
        opened = msgs(w.send("u2bb", {"type": "room_create", "config": {"duration": 10}, "options": {"open": True, "bots": ["limp"]}}), "u2bb", w)[0]["code"]
        w.now += 1
        second = msgs(w.send("u3cc", {"type": "room_create", "options": {"open": True}}), "u3cc", w)[0]["code"]
        rooms = msgs(w.send("u4dd", {"type": "room_list"}), "u4dd", w)[0]["rooms"]
        self.assertEqual([r["code"] for r in rooms], [opened, second])  # 오래된 방이 앞
        self.assertNotIn(closed, [r["code"] for r in rooms])
        first = rooms[0]
        self.assertEqual((first["host"], first["members"], first["max_members"], first["config"]), ("u2bb", 1, 2, {"duration": 10}))
        self.assertEqual(first["options"], {"kind": "private", "models_per_player": 1, "lanes": 8, "bots": ["limp"], "open": True})
        w.send("u4dd", {"type": "room_join", "code": opened})  # 가득 차면 목록에서 빠진다
        self.assertEqual([r["code"] for r in msgs(w.send("u1aa", {"type": "room_list"}), "u1aa", w)[0]["rooms"]], [second])

    def test_경기_중인_방은_목록에_없다(self):
        self.w.models.give("alice", 1)
        code = self.create()["code"]
        self.w.send("alice", {"type": "room_start"})
        self.assertEqual(msgs(self.w.send("bob", {"type": "room_list"}), "bob", self.w)[0]["rooms"], [])
        self.assertEqual(code in self.w.hub.lobby.rooms, True)

    def test_같은_모델도_여러_번_낼_수_있다(self):
        """사용자 결정(C-32): 서버의 방은 모두 사설방이라 내용이 같은 모델을 여러 번 낼 수 있다. 같은 칸을 두 번 내는 것만 안 된다."""
        self.w.models.give("alice", 1, fingerprint="same")
        self.w.models.give("alice", 2, fingerprint="same")  # 같은 모델을 다른 칸에 올렸다
        self.w.models.give("bob", 1, fingerprint="same")    # 다른 사람이 같은 모델을 올렸다
        self.w.models.give("bob", 2, fingerprint="other")
        code = self.create("alice", options={"models_per_player": 2})["code"]
        out = self.w.send("bob", {"type": "room_join", "code": code})
        self.assertEqual(msgs(out, "bob", self.w)[0]["members"][1], {"id": "bob", "models": [1, 2], "entries": [1]})  # 기본 출전은 같은 모델이어도 그대로 낸다
        self.assertEqual(self.w.hub.lobby.rooms[code].entries, {"alice": [1], "bob": [1]})
        self.assertEqual(msgs(self.w.send("alice", {"type": "room_entry", "slots": [1, 2]}), "alice", self.w)[0]["type"], "room_state")  # 같은 사람의 두 칸도 된다
        self.assertEqual(codes_of(self.w.send("alice", {"type": "room_entry", "slots": [2, 2]}), self.w, "alice"), ["duplicate_entry"])  # 같은 칸 두 번은 안 된다
        self.assertEqual(self.w.hub.lobby.rooms[code].entries, {"alice": [1, 2], "bob": [1]})
        (job,) = of_type(self.w.send("alice", {"type": "room_start"}), "MatchJob")  # 같은 모델 셋으로 시작한다
        self.assertEqual(job.entries, (("alice", 1), ("alice", 2), ("bob", 1)))

    def test_출전한_뒤에_칸의_모델이_다른_모델과_같아져도_시작할_수_있다(self):
        self.w.models.give("alice", 1)
        self.w.models.give("bob", 1)
        code = self.create()["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        self.w.models.give("bob", 1, fingerprint="fp-alice-1")  # 출전한 뒤에 bob 이 1번 칸을 alice 의 것과 같은 모델로 덮어썼다
        out = self.w.send("alice", {"type": "room_start"})
        self.assertEqual((codes_of(out, self.w, "alice"), len(of_type(out, "MatchJob"))), ([], 1))
        self.assertEqual(self.w.hub.lobby.rooms[code].state, "running")

    def test_나가면_출전_정보도_사라진다(self):
        self.w.models.give("bob", 1)
        code = self.create()["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        self.w.send("bob", {"type": "room_leave"})
        self.assertEqual(list(self.w.hub.lobby.rooms[code].entries), ["alice"])
        self.w.send("bob", {"type": "room_join", "code": code})
        self.assertEqual(self.w.hub.lobby.rooms[code].entries["bob"], [1])  # 다시 들어오면 기본 출전으로
        self.w.check()

    def test_방에_없으면_시작도_설정도_출전도_못_한다(self):
        for msg in ({"type": "room_start"}, {"type": "room_leave"}, {"type": "room_entry", "slots": []}):
            self.assertEqual(codes_of(self.w.send("bob", msg), self.w, "bob"), ["not_in_room"])

    def test_열려_있는_방은_오래_조용하면_닫힌다(self):
        code = self.create()["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        out = self.w.idle(self.w.hub.cfg.room_idle + 1)  # 연결은 ping 으로 유지한다
        self.assertEqual([m for m in msgs(out, "bob", self.w) if m["type"] == "room_closed"], [{"type": "room_closed", "code": code, "reason": "idle"}])
        self.assertEqual((self.w.hub.lobby.rooms, self.w.hub.lobby.user_room), ({}, {}))


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.w = World()
        for u in ("alice", "bob", "carol"):
            self.w.join(u)
            self.w.models.give(u, 1)
        self.w.models.give("alice", 2)
        self.w.models.give("alice", 3)
        self.code = msgs(self.w.send("alice", {"type": "room_create", "config": {"weather": "rain", "duration": 10}, "options": {"open": True}}), "alice", self.w)[0]["code"]
        self.w.send("bob", {"type": "room_join", "code": self.code})

    def start(self, who="alice", **kw):
        return self.w.send(who, {"type": "room_start", **kw})

    def reroom(self, options, config=None):
        """방 옵션은 만든 뒤에 바꿀 수 없어서, 옵션이 필요한 시험은 방을 새로 만든다 (alice 방장, bob 참가)."""
        self.w.send("bob", {"type": "room_leave"})
        self.w.send("alice", {"type": "room_leave"})
        self.code = msgs(self.w.send("alice", {"type": "room_create", "config": config or {}, "options": {"open": True, **options}}), "alice", self.w)[0]["code"]
        self.w.send("bob", {"type": "room_join", "code": self.code})

    def job(self):
        return list(self.w.hub.lobby.running.values())[0]

    def finish(self, outcome=None, now=5.0):
        job = self.job()
        return self.w.hub.finish_match(job, match_outcome(job) if outcome is None else outcome, now)

    def test_시작하면_작업과_알림이_나온다(self):
        out = self.start(rid=7)
        job = of_type(out, "MatchJob")[0]
        self.assertEqual((job.match_id, job.room, job.users), ("m1", self.code, ("alice", "bob")))
        self.assertEqual(job.entries, (("alice", 1), ("bob", 1)))  # 기본 출전: 가장 낮은 칸. 순서가 라인 번호
        self.assertEqual(job.spec, {"seed": 12345, "config": {"weather": "rain", "duration": 10}, "replay_hz": 25,
                                    "options": {"kind": "private", "models_per_player": 1, "lanes": 8, "bots": [], "open": True}})
        for u in ("alice", "bob"):
            kinds = [m["type"] for m in msgs(out, u, self.w)]
            self.assertIn("match_started", kinds)
            self.assertIn("room_state", kinds)
        started = [m for m in msgs(out, "bob", self.w) if m["type"] == "match_started"][0]
        self.assertEqual((started["match_id"], started["users"], started["seed"]), ("m1", ["alice", "bob"], 12345))
        self.assertEqual(started["entries"], [{"user": "alice", "slot": 1}, {"user": "bob", "slot": 1}])
        self.assertEqual(started["options"], {"kind": "private", "models_per_player": 1, "lanes": 8, "bots": [], "open": True})
        self.assertEqual(msgs(out, "alice", self.w)[-1], {"type": "room_start_ok", "match_id": "m1", "rid": 7})
        self.assertEqual(msgs(out, "carol", self.w), [])
        view = [m for m in msgs(out, "alice", self.w) if m["type"] == "room_state"][0]
        self.assertEqual((view["state"], view["match_id"]), ("running", "m1"))

    def test_한_사람이_여러_모델을_내면_라인이_칸_순서로_이어진다(self):
        self.reroom({"models_per_player": 3})
        self.w.send("alice", {"type": "room_entry", "slots": [3, 1, 2]})
        job = of_type(self.start(), "MatchJob")[0]
        self.assertEqual(job.entries, (("alice", 1), ("alice", 2), ("alice", 3), ("bob", 1)))

    def test_봇은_출전_목록_뒤에_붙고_옵션으로_워커에_간다(self):
        self.reroom({"lanes": 6, "bots": ["lurcher", "limp"]})
        out = self.start()
        job = of_type(out, "MatchJob")[0]
        self.assertEqual(job.entries, (("alice", 1), ("bob", 1)))
        self.assertEqual(job.spec["options"], {"kind": "private", "models_per_player": 1, "lanes": 6, "bots": ["lurcher", "limp"], "open": True})

    def test_사람이_없고_봇만_있어도_시작된다(self):
        self.reroom({"bots": ["stander", "limp"]})
        self.w.send("alice", {"type": "room_entry", "slots": []})
        self.w.send("bob", {"type": "room_entry", "slots": []})
        job = of_type(self.start(), "MatchJob")[0]
        self.assertEqual((job.entries, job.users), ((), ("alice", "bob")))
        out = self.finish()
        self.assertEqual([m["type"] for m in msgs(out, "bob", self.w)][:1], ["match_result"])  # 구경만 하던 사람도 결과를 받는다

    def test_출전하지_않는_사람도_참가자라서_결과와_리플레이를_받는다(self):
        self.w.send("bob", {"type": "room_entry", "slots": []})  # bob 은 구경만
        job = of_type(self.start(), "MatchJob")[0]
        self.assertEqual((job.entries, job.users), ((("alice", 1),), ("alice", "bob")))
        out = self.finish()
        self.assertEqual([m["type"] for m in msgs(out, "bob", self.w) if m["type"] == "match_result"], ["match_result"])
        self.assertEqual(msgs(self.w.send("bob", {"type": "replay_get", "match_id": "m1"}), "bob", self.w)[0]["type"], "replay_chunk")

    def test_출전도_봇도_없으면_시작하지_않는다(self):
        self.w.send("alice", {"type": "room_entry", "slots": []})
        self.w.send("bob", {"type": "room_entry", "slots": []})
        out = self.start()
        self.assertEqual((codes_of(out, self.w, "alice"), of_type(out, "MatchJob")), (["empty_lineup"], []))

    def test_유닛_수는_라인_수까지(self):
        self.reroom({"lanes": 3, "bots": ["limp", "limp"]})
        out = self.start()
        self.assertEqual((codes_of(out, self.w, "alice"), of_type(out, "MatchJob")), (["too_many_units"], []))  # 사람 2 + 봇 2 > 라인 3
        self.reroom({"lanes": 3, "bots": ["limp"]})
        self.assertEqual(len(of_type(self.start(), "MatchJob")), 1)  # 3 은 된다
        self.w.hub.finish_match(self.job(), {"ok": False, "code": "queue_full", "message": "m"}, 1.0)
        self.reroom({"lanes": 1})
        self.assertEqual(codes_of(self.start(), self.w, "alice"), ["too_many_units"])  # 라인이 1개면 둘이 못 뛴다
        self.w.send("bob", {"type": "room_entry", "slots": []})
        self.assertEqual(len(of_type(self.start(), "MatchJob")), 1)

    def test_방장만_시작한다(self):
        self.assertEqual(codes_of(self.start("bob"), self.w, "bob"), ["not_host"])

    def test_시작_직전에_출전_칸의_모델이_사라졌으면_시작하지_않는다(self):
        self.w.models.take("bob", 1)  # 지우는 중이라 출전 목록에는 아직 있다
        out = self.start()
        m = [m for m in msgs(out, "alice", self.w) if m["type"] == "error"][0]
        self.assertEqual((m["code"], m["user"], m["slot"]), ("no_model_in_slot", "bob", 1))
        self.assertEqual(of_type(out, "MatchJob"), [])

    def test_모델_크기의_합은_출전하는_것만_센다(self):
        w = World(make_cfg(max_match_bundle_bytes=25))
        for u in ("u1aa", "u2bb", "u3cc"):
            w.join(u)
            w.models.give(u, 1)  # 모델 하나가 10 바이트
        w.models.give("u1aa", 2)  # 출전하지 않는 칸은 세지 않는다
        code = msgs(w.send("u1aa", {"type": "room_create", "options": {"open": True}}), "u1aa", w)[0]["code"]
        w.send("u2bb", {"type": "room_join", "code": code})
        self.assertEqual(len(of_type(w.send("u1aa", {"type": "room_start"}), "MatchJob")), 1)  # 20 <= 25
        w.hub.finish_match(list(w.hub.lobby.running.values())[0], {"ok": False, "code": "queue_full", "message": "m"}, 1.0)
        w.send("u3cc", {"type": "room_join", "code": code})
        out = w.send("u1aa", {"type": "room_start"})  # 30 > 25
        m = [m for m in msgs(out, "u1aa", w) if m["type"] == "error"][0]
        self.assertEqual((m["code"], m["total"], m["limit"]), ("models_too_large", 30, 25))
        self.assertEqual(of_type(out, "MatchJob"), [])

    def test_경기를_계산하는_중인_방은_유휴로_닫히지_않는다(self):
        self.start()
        out = self.w.idle(self.w.hub.cfg.room_idle + 60)  # 워커가 오래 걸려도 방은 그대로다
        self.assertEqual([m for m in msgs(out, "alice", self.w) if m["type"] == "room_closed"], [])
        self.assertEqual(self.w.hub.lobby.rooms[self.code].state, "running")
        self.finish(now=self.w.now)  # 끝난 시각부터 유휴 시간을 새로 센다
        out = self.w.idle(self.w.hub.cfg.room_idle - 60)
        self.assertEqual([m for m in msgs(out, "alice", self.w) if m["type"] == "room_closed"], [])
        out = self.w.idle(120)
        self.assertEqual([m["reason"] for m in msgs(out, "alice", self.w) if m["type"] == "room_closed"], ["idle"])

    def test_진행_중에는_다시_시작_입장_설정_출전_못_한다(self):
        self.start()
        self.assertEqual(codes_of(self.start(), self.w, "alice"), ["room_running"])
        self.assertEqual(codes_of(self.w.send("carol", {"type": "room_join", "code": self.code}), self.w, "carol"), ["room_running"])
        self.assertEqual(codes_of(self.w.send("alice", {"type": "room_set", "config": {}}), self.w, "alice"), ["room_running"])
        self.assertEqual(codes_of(self.w.send("alice", {"type": "room_entry", "slots": []}), self.w, "alice"), ["room_running"])

    def test_서버_전체_동시_경기_수_한도(self):
        w = World(make_cfg(max_running_matches=1))
        for u in ("u1aa", "u2bb"):
            w.join(u)
            w.models.give(u, 1)
            w.send(u, {"type": "room_create"})
        self.assertEqual(len(of_type(w.send("u1aa", {"type": "room_start"}), "MatchJob")), 1)
        self.assertEqual(codes_of(w.send("u2bb", {"type": "room_start"}), w, "u2bb"), ["too_many_matches"])

    def test_결과가_오면_참가자_모두에게_순위를_라인_번호로_알린다(self):
        self.reroom({"models_per_player": 2, "bots": ["lurcher"]}, config={"weather": "rain", "duration": 10})
        self.w.send("alice", {"type": "room_entry", "slots": [1, 2]})
        self.start()
        job = self.job()
        out = self.w.hub.finish_match(job, match_outcome(job, order=[2, 0, 3, 1]), 5.0)
        for u in ("alice", "bob"):
            m = [m for m in msgs(out, u, self.w) if m["type"] == "match_result"][0]
            self.assertEqual((m["match_id"], m["ranking"], m["users"], m["replay_bytes"], m["seed"]), ("m1", [2, 0, 3, 1], ["alice", "bob"], 100, 12345))
            self.assertEqual([(x["user"], x["slot"], x["bot_id"], x["name"]) for x in m["units"]],
                             [("alice", 1, "", "alice#1"), ("alice", 2, "", "alice#2"), ("bob", 1, "", "bob#1"), ("", 0, "lurcher", "lurcher")])
            self.assertEqual((m["options"]["bots"], m["config"]["weather"]), (["lurcher"], "rain"))
        self.assertEqual(msgs(out, "carol", self.w), [])
        room = self.w.hub.lobby.rooms[self.code]
        self.assertEqual((room.state, room.match_id, self.w.hub.lobby.running), ("open", None, {}))
        self.assertEqual(msgs(out, "alice", self.w)[-1]["state"], "open")  # 방이 다시 열렸다
        self.w.check()

    def test_실패하면_실패를_알리고_방은_다시_열린다(self):
        self.start()
        out = self.finish({"ok": False, "code": "queue_full", "message": "밀려 있음"})
        m = [m for m in msgs(out, "bob", self.w) if m["type"] == "match_failed"][0]
        self.assertEqual((m["code"], m["match_id"], m["room"]), ("queue_full", "m1", self.code))
        self.assertEqual(self.w.hub.lobby.rooms[self.code].state, "open")
        self.assertEqual(len(of_type(self.start(), "MatchJob")), 1)  # 바로 다시 시작할 수 있다

    def test_결과_요약의_모양이_이상하면_방이_경기_중으로_남지_않고_실패로_알린다(self):
        breakers = {"units 없음": lambda s: s.pop("units"), "ranking 없음": lambda s: s.pop("ranking"), "options 없음": lambda s: s.pop("options"),
                    "ranking 이 범위 밖": lambda s: s.update(ranking=[0, 9]), "ranking 이 정수가 아님": lambda s: s.update(ranking=["a"]),
                    "1등의 이름 없음": lambda s: s["units"][s["ranking"][0]].pop("name"), "seed 없음": lambda s: s.pop("seed")}
        for name, breaker in breakers.items():
            with self.subTest(name):
                job = of_type(self.start(), "MatchJob")[0]
                outcome = match_outcome(job)
                breaker(outcome["summary"])
                out = self.w.hub.finish_match(job, outcome, 5.0)
                self.assertEqual([m["code"] for m in msgs(out, "alice", self.w) if m["type"] == "match_failed"], ["bad_result"])
                self.assertEqual((self.w.hub.lobby.rooms[self.code].state, self.w.hub.lobby.running, self.w.hub.lobby.matches), ("open", {}, {}))
                self.w.check()

    def test_리플레이가_보관_한도를_넘으면_실패로_처리한다(self):
        self.start()
        out = self.finish(match_outcome(self.job(), replay=b"x" * (self.w.hub.cfg.max_replay_bytes + 1)))
        self.assertEqual([m["code"] for m in msgs(out, "alice", self.w) if m["type"] == "match_failed"], ["result_too_large"])
        self.assertEqual(self.w.hub.lobby.matches, {})

    def test_경기_중에_방이_없어져도_결과는_참가자에게_간다(self):
        self.start()
        self.w.send("alice", {"type": "room_leave"})
        self.w.send("bob", {"type": "room_leave"})  # 방이 사라진다
        self.assertEqual(self.w.hub.lobby.rooms, {})
        out = self.finish()
        self.assertEqual([m["type"] for m in msgs(out, "alice", self.w)], ["match_result"])
        self.assertEqual([m["type"] for m in msgs(out, "bob", self.w)], ["match_result"])
        self.w.check()

    def test_경기_중에_접속이_끊긴_참가자는_나중에_기록을_받을_수_있다(self):
        self.start()
        self.w.hub.disconnect(self.w.cid["bob"])
        out = self.finish()
        self.assertEqual(msgs(out, "bob", self.w), [])  # 끊긴 사람에게는 못 보낸다
        self.w.join("bob")  # 다시 접속
        listing = msgs(self.w.send("bob", {"type": "match_list"}), "bob", self.w)[0]["matches"]
        self.assertEqual([m["match_id"] for m in listing], ["m1"])

    def _play(self, w, host, others):
        code = msgs(w.send(host, {"type": "room_create", "options": {"open": True}}), host, w)[0]["code"]
        for o in others:
            w.send(o, {"type": "room_join", "code": code})
        job = of_type(w.send(host, {"type": "room_start"}), "MatchJob")[0]
        return code, job

    def test_경기_목록은_참가한_경기만_최근순으로_10개까지이고_이긴_라인의_이름이_나온다(self):
        w = World()
        for u in ("u1aa", "u2bb", "u3cc"):
            w.join(u)
            w.models.give(u, 1)
        for n in range(12):
            users = ("u1aa", "u2bb") if n % 2 == 0 else ("u2bb", "u3cc")
            _, job = self._play(w, users[0], [users[1]])
            w.hub.finish_match(job, match_outcome(job, order=[0, 1], wall=100.0 + n), 10.0 + n)
            w.send(users[1], {"type": "room_leave"})
            w.send(users[0], {"type": "room_leave"})
        listing = msgs(w.send("u2bb", {"type": "match_list"}), "u2bb", w)[0]["matches"]
        self.assertEqual(len(listing), 10)
        self.assertEqual([m["ended_at"] for m in listing], sorted((m["ended_at"] for m in listing), reverse=True))  # 최근순
        self.assertEqual(listing[0]["winner"], f"{listing[0]['users'][0]}#1")  # ranking[0] 라인(방장)의 이름
        only1 = msgs(w.send("u1aa", {"type": "match_list"}), "u1aa", w)[0]["matches"]
        self.assertTrue(all("u1aa" in m["users"] for m in only1))
        self.assertEqual(len(only1), 6)  # u1aa 는 짝수 번째 6판에만 참가했다

    def test_봇이_이기면_봇의_이름이_나온다(self):
        w = World()
        w.join("u1aa")
        w.models.give("u1aa", 1)
        w.send("u1aa", {"type": "room_create", "options": {"bots": ["stander"]}})
        job = of_type(w.send("u1aa", {"type": "room_start"}), "MatchJob")[0]
        w.hub.finish_match(job, match_outcome(job, order=[1, 0]), 1.0)  # 라인 1 은 봇
        self.assertEqual(msgs(w.send("u1aa", {"type": "match_list"}), "u1aa", w)[0]["matches"][0]["winner"], "stander")

    def test_보관하는_경기_수_한도와_보관_기간(self):
        w = World(make_cfg(max_matches_kept=2, match_ttl=100.0))
        w.join("u1aa")
        w.models.give("u1aa", 1)
        ids = []
        for n in range(4):
            _, job = self._play(w, "u1aa", [])
            w.hub.finish_match(job, match_outcome(job, wall=1.0), 10.0 + n)
            w.send("u1aa", {"type": "room_leave"})
            ids.append(job.match_id)
        self.assertEqual(list(w.hub.lobby.matches), ids[2:])  # 오래된 것부터 밀려난다
        w.now = 10.0 + 3 + 101
        w.send("u1aa", {"type": "ping"})
        w.advance(1)
        self.assertEqual(w.hub.lobby.matches, {})  # 보관 기간이 지났다


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.w = World()
        for u in ("alice", "bob", "carol"):
            self.w.join(u)
            self.w.models.give(u, 1)
        code = msgs(self.w.send("alice", {"type": "room_create", "options": {"open": True}}), "alice", self.w)[0]["code"]
        self.w.send("bob", {"type": "room_join", "code": code})
        job = of_type(self.w.send("alice", {"type": "room_start"}), "MatchJob")[0]
        self.replay = random.Random(1).randbytes(100_000)
        self.w.hub.finish_match(job, match_outcome(job, replay=self.replay, wall=1.0), 5.0)

    def get(self, user, **kw):
        return msgs(self.w.send(user, {"type": "replay_get", "match_id": "m1", **kw}), user, self.w)[0]

    def test_구간으로_나눠_받아_이어_붙이면_원본과_같다(self):
        got, offset = b"", 0
        first = None
        while True:
            m = self.get("bob", offset=offset)
            self.assertEqual((m["type"], m["offset"], m["total"]), ("replay_chunk", offset, len(self.replay)))
            if offset == 0:
                first = m
            else:
                self.assertNotIn("sha256", m)
            chunk = base64.b64decode(m["data"], validate=True)
            self.assertLessEqual(len(chunk), 32768)
            got += chunk
            offset += len(chunk)
            self.assertEqual(m["eof"], offset >= len(self.replay))
            if m["eof"]:
                break
        self.assertEqual(got, self.replay)
        self.assertEqual(first["sha256"], hashlib.sha256(self.replay).hexdigest())  # 다 받은 뒤 확인할 수 있다

    def test_각_청크_메시지는_프레임_한도_안이다(self):
        m = self.get("alice", offset=0)
        self.assertLessEqual(len(wire.encode(m)) - 4, wire.MAX_FRAME)

    def test_length_를_줄_수_있다(self):
        m = self.get("alice", offset=10, length=5)
        self.assertEqual(base64.b64decode(m["data"]), self.replay[10:15])
        self.assertFalse(m["eof"])
        m = self.get("alice", offset=len(self.replay) - 3, length=100)
        self.assertEqual((base64.b64decode(m["data"]), m["eof"]), (self.replay[-3:], True))

    def test_구간이_틀리면_bad_range(self):
        for kw in ({"offset": len(self.replay)}, {"offset": -1}, {"offset": 1.5}, {"offset": "0"}, {"offset": True},
                   {"length": 0}, {"length": 32769}, {"length": "5"}):
            with self.subTest(**kw):
                m = self.get("alice", **kw)
                self.assertEqual((m["type"], m["code"], m["total"]), ("error", "bad_range", len(self.replay)))

    def test_참가하지_않았거나_없는_경기는_있는지도_알려_주지_않는다(self):
        self.assertEqual(self.get("carol")["code"], "no_such_match")
        for mid in ("nope", "", 5, None, ["m1"]):
            with self.subTest(match_id=mid):
                out = self.w.send("alice", {"type": "replay_get", "match_id": mid})
                self.assertEqual(codes_of(out, self.w, "alice"), ["no_such_match"])
        self.assertEqual(codes_of(self.w.send("alice", {"type": "replay_get"}), self.w, "alice"), ["no_such_match"])

    def info(self, user, **kw):
        return msgs(self.w.send(user, {"type": "match_info", "match_id": "m1", **kw}), user, self.w)[0]

    def test_match_info_는_참가자에게_match_result_와_같은_본문과_ended_at_을_준다(self):
        rec = self.w.hub.lobby.matches["m1"]
        for user in ("alice", "bob"):
            m = self.info(user)
            self.assertEqual(m["type"], "match_info")
            self.assertEqual(m.pop("ended_at"), 1.0)
            self.assertEqual(m, {"type": "match_info", **rec.summary})  # 경기가 끝날 때 보낸 match_result 본문 그대로
        self.assertLessEqual(len(wire.encode(self.info("alice"))) - 4, wire.MAX_FRAME)

    def test_match_info_는_참가하지_않았거나_없는_경기는_있는지도_알려_주지_않는다(self):
        self.assertEqual(self.info("carol")["code"], "no_such_match")
        for mid in ("nope", "", 5, None, ["m1"], {"a": 1}):
            with self.subTest(match_id=mid):
                out = self.w.send("alice", {"type": "match_info", "match_id": mid})
                self.assertEqual(codes_of(out, self.w, "alice"), ["no_such_match"])
        self.assertEqual(codes_of(self.w.send("alice", {"type": "match_info"}), self.w, "alice"), ["no_such_match"])
        self.assertEqual(self.info("carol"), self.info("alice", match_id="nope"))  # 같은 에러: 없는 경기와 구별되지 않는다

    def test_match_info_는_보관_기간이_지난_경기에는_no_such_match(self):
        self.w.hub.lobby.matches.clear()
        self.assertEqual(self.info("alice")["code"], "no_such_match")

    def test_match_info_는_로그인하기_전에는_쓸_수_없다(self):
        self.w.hub.connect(50, "9.9.9.9", 0.0)
        out = self.w.hub.on_message(50, {"type": "match_info", "match_id": "m1", "rid": 1}, 0.0)
        self.assertEqual([a.msg["code"] for a in out if isinstance(a, Send)], ["not_logged_in"])


class ModelGetTests(unittest.TestCase):
    """model_get: 내 대표 모델(번들 바이트)을 구간으로 받는다(C-32, replay_get 과 같은 방식). 읽기는 스레드 작업(ReadModelJob)이라
    여기서는 작업이 나오는지와, 읽은 결과를 알려 줬을 때의 응답을 본다. 디스크로 읽는 것은 test_models.py 가 본다."""
    SIZE = 100_000

    def setUp(self):
        self.w = World()
        self.w.join("alice")
        self.w.join("bob")
        self.w.models.give("alice", 2, size=self.SIZE)
        self.bundle = random.Random(2).randbytes(self.SIZE)
        self.digest = hashlib.sha256(self.bundle).hexdigest()

    def get(self, user="alice", **kw):
        return self.w.send(user, {"type": "model_get", **kw})

    def served(self, out, user="alice"):
        """작업이 나왔으면 스레드가 읽는 것을 흉내 내서(번들을 잘라) 결과를 알려 주고 응답 메시지를 돌려준다."""
        (job,) = of_type(out, "ReadModelJob")
        chunk = self.bundle[job.offset:job.offset + job.length]
        return msgs(self.w.hub.finish_model_read(job, (len(self.bundle), self.digest, chunk), 1.0), user, self.w)[0]

    def test_구간으로_나눠_받아_이어_붙이면_원본과_같다(self):
        got, offset, first = b"", 0, None
        while True:
            m = self.served(self.get(slot=2, offset=offset, length=32768, rid="L7"))
            self.assertEqual((m["type"], m["slot"], m["offset"], m["total"], m["rid"]), ("model_chunk", 2, offset, self.SIZE, "L7"))
            self.assertEqual("sha256" in m, offset == 0)  # 전체 해시는 첫 구간에만
            first = first or m
            got += base64.b64decode(m["data"])
            offset = len(got)
            self.assertEqual(m["eof"], offset >= self.SIZE)
            if m["eof"]:
                break
        self.assertEqual((got, first["sha256"]), (self.bundle, self.digest))
        self.assertEqual(self.w.hub.lobby.rooms, {})  # 방과 상관없이 받는다

    def test_offset_과_length_의_기본값은_처음부터_한_구간이다(self):
        (job,) = of_type(self.get(slot=2), "ReadModelJob")
        self.assertEqual((job.user, job.slot, job.offset, job.length), ("alice", 2, 0, self.w.hub.cfg.chunk_size))
        m = self.served(self.get(slot=2))
        self.assertEqual((m["offset"], m["eof"], len(base64.b64decode(m["data"]))), (0, False, self.w.hub.cfg.chunk_size))

    def test_마지막_구간만_받아도_eof(self):
        m = self.served(self.get(slot=2, offset=self.SIZE - 1, length=100))
        self.assertEqual((base64.b64decode(m["data"]), m["eof"], "sha256" in m), (self.bundle[-1:], True, False))

    def test_칸이_잘못되었거나_모델이_없으면(self):
        for bad in (None, 0, 4, "2", True, 1.0):
            self.assertEqual(codes_of(self.get(slot=bad), self.w, "alice"), ["bad_slot"], bad)
        self.assertEqual(codes_of(self.w.send("alice", {"type": "model_get"}), self.w, "alice"), ["bad_slot"])
        out = self.get(slot=1)  # 1번 칸은 비었다
        (err,) = msgs(out, "alice", self.w)
        self.assertEqual((err["code"], err["slot"]), ("no_model_in_slot", 1))

    def test_남의_모델은_받을_수_없다(self):
        (err,) = msgs(self.get("bob", slot=2), "bob", self.w)  # alice 의 2번 칸에는 있지만 bob 의 2번 칸은 비었다
        self.assertEqual((err["code"], err["slot"]), ("no_model_in_slot", 2))
        self.w.models.give("bob", 1, size=50)
        self.assertEqual(len(of_type(self.get("bob", slot=1), "ReadModelJob")), 1)  # 자기 모델은 받는다

    def test_범위가_잘못되면_bad_range_와_total(self):
        chunk = self.w.hub.cfg.chunk_size
        cases = [{"offset": -1}, {"offset": self.SIZE}, {"offset": 1.5}, {"offset": "0"}, {"offset": True}, {"offset": None},
                 {"length": 0}, {"length": chunk + 1}, {"length": "5"}, {"length": True}, {"length": -3}]
        for kw in cases:
            (err,) = msgs(self.get(slot=2, **kw), "alice", self.w)
            self.assertEqual((err["code"], err["total"]), ("bad_range", self.SIZE), kw)

    def test_읽는_사이에_모델이_바뀐_경우(self):
        (job,) = of_type(self.get(slot=2, offset=50_000), "ReadModelJob")
        (err,) = msgs(self.w.hub.finish_model_read(job, None, 1.0), "alice", self.w)  # 그 사이에 지웠다
        self.assertEqual((err["code"], err["slot"]), ("no_model_in_slot", 2))
        (err,) = msgs(self.w.hub.finish_model_read(job, (1000, "0" * 64, b""), 1.0), "alice", self.w)  # 그 사이에 더 작은 모델로 덮어썼다
        self.assertEqual((err["code"], err["total"]), ("bad_range", 1000))
        (err,) = msgs(self.w.hub.finish_model_read(job, False, 1.0), "alice", self.w)  # 디스크 오류
        self.assertEqual(err["code"], "internal_error")

    def test_읽는_사이에_연결이_끊겼으면_아무에게도_보내지_않는다(self):
        (job,) = of_type(self.get(slot=2), "ReadModelJob")
        self.w.hub.disconnect(self.w.cid["alice"])
        self.assertEqual(self.w.hub.finish_model_read(job, (self.SIZE, self.digest, b"x"), 1.0), [])

    def test_로그인_전에는_받을_수_없다(self):
        self.w.hub.connect(99, "10.9.9.9", 0.0)
        out = self.w.hub.on_message(99, {"type": "model_get", "slot": 1}, 0.0)
        self.assertEqual([a.msg["code"] for a in out if isinstance(a, Send)], ["not_logged_in"])


class InvariantFuzzTests(unittest.TestCase):
    def _finish(self, w, rng, job):
        """작업 하나를 무작위 결과로 끝낸다 (성공/거절/실패)."""
        h = w.hub
        if isinstance(job, UploadJob):
            kind = rng.choice(["stored", "stored", "rejected", "unavailable", "failed"])
            if kind == "stored":
                replaced = w.models.has(job.user, job.slot)
                w.models.give(job.user, job.slot)
                return h.finish_upload(job, {"kind": "stored", "info": w.models.info(job.user, job.slot), "replaced": replaced}, w.now)
            outcome = {"rejected": {"kind": "rejected", "error": {"source": "runner", "code": "x", "message": "m"}},
                       "unavailable": {"kind": "unavailable", "message": "m"},
                       "failed": {"kind": "failed", "code": "queue_full", "message": "m"}}[kind]
            return h.finish_upload(job, outcome, w.now)
        if isinstance(job, DeleteModelJob):
            existed = w.models.take(job.user, job.slot) is not None
            return h.finish_delete(job, existed, w.now)
        if rng.random() < 0.25:
            return h.finish_match(job, {"ok": False, "code": "queue_full", "message": "m"}, w.now)
        order = list(range(len(job.entries) + len(job.spec["options"]["bots"])))
        rng.shuffle(order)
        replay = rng.randbytes(rng.choice([1, 100, 70_000]))
        return h.finish_match(job, match_outcome(job, order=order, replay=replay, wall=1000.0 + w.now), w.now)

    def test_무작위_시나리오에서_장부가_어긋나지_않는다(self):
        reached = set()
        for seed in range(80):
            rng = random.Random(seed)
            w = World(make_cfg(max_rooms=4, room_max_members=3, max_uploads=2, max_running_matches=2, upload_timeout=50.0,
                               room_idle=200.0, match_ttl=300.0, max_matches_kept=3, max_lanes=3, max_total_model_bytes=60))
            users = [f"user{i}" for i in range(6)]
            online = set()
            jobs = []

            def sync_online():
                for x in list(online):  # 시간이 지나 끊긴 사람을 반영한다
                    if x not in w.hub._online:
                        online.discard(x)

            for _ in range(300):
                op = rng.choice(["join", "join", "room", "room", "join_room", "join_room", "leave", "start", "start", "set", "set_options", "list",
                                 "entry", "entry", "upload", "upload", "chunk", "chunk", "end", "end", "model", "finish", "finish", "finish",
                                 "drop", "advance", "advance", "idle", "relogin", "replay", "replay", "delete", "info", "list", "cancel", "match_info"])
                u = rng.choice(users)
                slot = rng.choice([1, 2, 3])
                out = []
                if op == "join":
                    if u not in online:
                        w.join(u)
                        online.add(u)
                elif u not in online:
                    pass
                elif op == "room":
                    out = w.send(u, {"type": "room_create", "options": {"models_per_player": rng.choice([1, 2, 3]), "lanes": rng.choice([1, 2, 3]),
                                                                        "open": rng.random() < 0.8, "bots": rng.choice([[], ["limp"], ["limp", "stander"]])}})
                elif op == "join_room":
                    if w.hub.lobby.rooms:
                        out = w.send(u, {"type": "room_join", "code": rng.choice(sorted(w.hub.lobby.rooms))})
                elif op == "leave":
                    out = w.send(u, {"type": "room_leave"})
                elif op == "start":
                    out = w.send(u, {"type": "room_start"})
                elif op == "set":
                    out = w.send(u, {"type": "room_set", "config": {"duration": rng.choice([10, 20])}})
                elif op == "set_options":
                    out = w.send(u, {"type": "room_set", "options": {"models_per_player": rng.choice([1, 2, 3])}})  # 항상 options_locked
                elif op == "entry":
                    out = w.send(u, {"type": "room_entry", "slots": rng.sample([1, 2, 3], rng.choice([0, 1, 2, 3]))})
                elif op == "upload":
                    out = w.send(u, begin(4, slot, hashlib.sha256(b"abcd").hexdigest()))
                elif op == "chunk":
                    out = w.send(u, {"type": "model_upload_chunk", "seq": 0, "data": b64(b"abcd")})
                elif op == "end":
                    out = w.send(u, {"type": "model_upload_end"})
                elif op == "cancel":
                    out = w.send(u, {"type": "model_upload_cancel"})
                elif op == "model":
                    if rng.random() < 0.7:
                        w.models.give(u, slot)
                    else:
                        w.models.take(u, slot)
                elif op == "delete":
                    out = w.send(u, {"type": "model_delete", "slot": slot})
                elif op == "info":
                    out = w.send(u, {"type": "model_info"})
                elif op == "list":
                    out = w.send(u, {"type": rng.choice(["match_list", "room_list"])})
                elif op == "match_info":
                    out = w.send(u, {"type": "match_info", "match_id": rng.choice(list(w.hub.lobby.matches) + ["nope"])})
                elif op == "replay":
                    out = w.send(u, {"type": "replay_get", "match_id": rng.choice(list(w.hub.lobby.matches) + ["nope"]),
                                     "offset": rng.choice([0, 0, 5, 69_999, 70_000])})
                elif op == "finish":
                    if jobs:
                        for a in self._finish(w, rng, jobs.pop(rng.randrange(len(jobs)))):
                            reached.add(a.msg["type"] if isinstance(a, Send) else type(a).__name__)
                elif op == "drop":
                    w.hub.disconnect(w.cid[u])
                    online.discard(u)
                elif op == "relogin":
                    w.join(u)
                elif op == "advance":
                    out = w.advance(rng.choice([1.0, 5.0, 20.0, 20.0] if rng.random() < 0.97 else [60.0, 300.0]))  # 가끔만 길게 건너뛴다(모두 유휴로 끊긴다)
                    sync_online()
                elif op == "idle":
                    out = w.idle(rng.choice([60.0, 250.0]))
                    sync_online()
                for a in out:
                    if isinstance(a, Send):
                        reached.add(a.msg["type"] if a.msg["type"] != "error" else "error:" + a.msg["code"])
                    else:
                        reached.add(type(a).__name__)
                jobs += [a for a in out if isinstance(a, (UploadJob, MatchJob, DeleteModelJob))]
                w.check()
            # 마무리: 작업을 끝내고 모두 끊으면 장부가 비어야 한다
            for job in jobs:
                self._finish(w, rng, job)
            for u in list(w.hub._online):
                w.hub.disconnect(w.hub._online[u])
            w.check()
            lobby = w.hub.lobby
            self.assertEqual((lobby.rooms, lobby.user_room, lobby.uploads, lobby.running), ({}, {}, {}, {}), f"seed={seed}")
        # 퍼즈가 주요 경로에 실제로 닿았는지 (빈 시나리오만 돌지 않도록)
        for needed in ("model_stored", "model_rejected", "model_deleted", "match_started", "match_result", "match_failed", "replay_chunk",
                       "room_closed", "match_list", "model_info", "MatchJob", "UploadJob", "error:too_many_models", "error:storage_full",
                       "error:empty_lineup", "error:too_many_units", "error:no_model_in_slot", "error:options_locked", "error:room_not_open",
                       "room_list", "match_info"):
            self.assertIn(needed, reached)


class RecordTests(unittest.TestCase):
    """훈련 랭킹(C-35): record_submit 은 검사하고 저장 작업(RecordJob)을 내고, ranking_get 은 메모리에서 바로 답한다.
    디스크에 쓰는 것은 스레드의 일이라 여기서는 작업이 나오는지와 결과를 알려 줬을 때의 응답을 본다. 저장소 자체는 test_records.py 가 본다."""

    def setUp(self):
        self.store = RecordStore(":memory:")
        self.addCleanup(self.store.close)
        self.w = World(records=self.store)
        self.w.join("alice")
        self.w.join("bob")
        self.wall = itertools.count(1000)

    @staticmethod
    def record(**kw):
        base = {"type": "record_submit", "weather": "clear", "track_length": 50.0, "duration": 30.0, "seed": 1234, "finished": True, "time": 21.2,
                "distance": 55.0, "generation": 12, "recorded_at": 1700000000.0, "model_name": "내 모델", "rid": "L9"}
        base.update(kw)
        return base

    def submit(self, user="alice", **kw):
        return self.w.send(user, self.record(**kw))

    def stored(self, out):
        """작업이 나왔으면 스레드가 저장하는 것을 흉내 내서 결과를 알려 주고 그 사용자가 받는 응답 메시지를 돌려준다."""
        (job,) = of_type(out, "RecordJob")
        result = self.store.submit(job.user, job.record, float(next(self.wall)))
        return msgs(self.w.hub.finish_record(job, result, 1.0), job.user, self.w)

    def test_올리면_작업이_나오고_저장한_뒤_record_stored_로_답한다(self):
        out = self.submit(rid="L9")
        self.assertEqual(msgs(out, "alice", self.w), [])   # 저장하기 전에는 답하지 않는다
        (job,) = of_type(out, "RecordJob")
        self.assertEqual((job.user, job.rid), ("alice", "L9"))
        self.assertEqual(job.record, {"weather": "clear", "seed": 1234, "finished": True, "time": 21.2, "distance": 55.0, "generation": 12,
                                      "recorded_at": 1700000000.0, "model_name": "내 모델"})
        (m,) = self.stored(out)
        self.assertEqual((m["type"], m["weather"], m["improved"], m["rank"], m["total"], m["rid"]), ("record_stored", "clear", True, 1, 1, "L9"))
        self.assertEqual(m["best"], {"rank": 1, "user": "alice", "model_name": "내 모델", "generation": 12, "finished": True, "time": 21.2,
                                     "distance": 55.0, "recorded_at": 1700000000.0})

    def test_rid_가_없으면_응답에도_없다(self):
        out = self.w.send("alice", {k: v for k, v in self.record().items() if k != "rid"})
        (m,) = self.stored(out)
        self.assertNotIn("rid", m)

    def test_다른_사람이_더_좋으면_순위가_갈린다(self):
        self.stored(self.submit("alice", time=25.0))
        (m,) = self.stored(self.submit("bob", time=20.0))
        self.assertEqual((m["rank"], m["total"]), (1, 2))
        (m,) = self.stored(self.submit("alice", time=24.0))   # 더 좋아졌지만 bob 보다는 느리다
        self.assertEqual((m["improved"], m["rank"], m["total"]), (True, 2, 2))

    def test_더_나쁜_기록은_바꾸지_않고_저장된_것을_알려_준다(self):
        self.stored(self.submit(time=20.0, model_name="옛"))
        (m,) = self.stored(self.submit(time=22.0, model_name="새"))
        self.assertEqual((m["improved"], m["rank"], m["best"]["time"], m["best"]["model_name"]), (False, 1, 20.0, "옛"))

    def test_ranking_get_은_바로_답한다(self):
        self.stored(self.submit("alice", time=25.0, model_name="가"))
        self.stored(self.submit("bob", finished=False, time=-1, distance=30.0, model_name="나"))
        out = self.w.send("alice", {"type": "ranking_get", "weather": "clear", "limit": 50, "rid": "L8"})
        (m,) = msgs(out, "alice", self.w)
        self.assertEqual((m["type"], m["weather"], m["total"], m["rid"]), ("ranking", "clear", 2, "L8"))
        self.assertEqual([(e["rank"], e["user"], e["finished"], e["time"]) for e in m["entries"]], [(1, "alice", True, 25.0), (2, "bob", False, -1)])
        self.assertEqual((m["me"]["user"], m["me"]["rank"]), ("alice", 1))

    def test_내_기록이_없으면_me_가_null_이고_빈_날씨는_빈_표다(self):
        self.stored(self.submit("alice"))
        (m,) = msgs(self.w.send("bob", {"type": "ranking_get", "weather": "clear"}), "bob", self.w)
        self.assertEqual((m["total"], m["me"], len(m["entries"])), (1, None, 1))
        (m,) = msgs(self.w.send("bob", {"type": "ranking_get", "weather": "rain"}), "bob", self.w)
        self.assertEqual((m["entries"], m["total"], m["me"]), ([], 0, None))

    def test_limit_은_1에서_50이고_기본은_50이다(self):
        for i in range(3):
            self.w.join(f"user{i}")
            self.stored(self.submit(f"user{i}", time=20.0 + i))
        (m,) = msgs(self.w.send("alice", {"type": "ranking_get", "weather": "clear", "limit": 2}), "alice", self.w)
        self.assertEqual(([e["user"] for e in m["entries"]], m["total"]), (["user0", "user1"], 3))
        (m,) = msgs(self.w.send("alice", {"type": "ranking_get", "weather": "clear"}), "alice", self.w)
        self.assertEqual(len(m["entries"]), 3)
        for bad in (0, 51, -1, 1.5, "5", True, None):
            out = self.w.send("alice", {"type": "ranking_get", "weather": "clear", "limit": bad})
            self.assertEqual(codes_of(out, self.w, "alice"), ["bad_message"], bad)

    def test_날씨가_이상하면_bad_weather(self):
        for bad in ("snow", None, 3):
            self.assertEqual(codes_of(self.w.send("alice", {"type": "ranking_get", "weather": bad}), self.w, "alice"), ["bad_weather"], bad)
        self.assertEqual(codes_of(self.w.send("alice", {"type": "ranking_get"}), self.w, "alice"), ["bad_weather"])
        out = self.submit(weather="snow")
        self.assertEqual((codes_of(out, self.w, "alice"), of_type(out, "RecordJob")), (["bad_weather"], []))

    def test_검사에_걸리면_에러이고_작업이_나오지_않는다(self):
        cases = {"record_conditions": {"track_length": 100.0}, "bad_record": {"seed": -1}}
        for code, kw in cases.items():
            out = self.submit(rid="R", **kw)
            self.assertEqual((codes_of(out, self.w, "alice"), of_type(out, "RecordJob")), ([code], []), code)
            (err,) = msgs(out, "alice", self.w)
            self.assertEqual(err["rid"], "R")
        self.assertEqual(self.store.count(), 0)

    def test_에러는_연결을_닫지_않는다(self):
        out = self.submit(seed=-1)
        self.assertFalse([a for a in out if type(a).__name__ == "Close"])

    def test_너무_자주_올리면_record_limited(self):
        limit = self.w.hub.cfg.record_limit
        for _ in range(limit):
            self.assertTrue(of_type(self.submit(), "RecordJob"))
        out = self.submit()
        self.assertEqual((codes_of(out, self.w, "alice"), of_type(out, "RecordJob")), (["record_limited"], []))
        self.assertTrue(of_type(self.submit("bob"), "RecordJob"))   # 다른 사람은 따로 센다
        self.w.idle(self.w.hub.cfg.record_window + 1)
        self.assertTrue(of_type(self.submit(), "RecordJob"))        # 시간이 지나면 다시 올릴 수 있다

    def test_잘못된_기록도_횟수에_든다(self):
        for _ in range(self.w.hub.cfg.record_limit):
            self.assertEqual(codes_of(self.submit(seed=-1), self.w, "alice"), ["bad_record"])
        self.assertEqual(codes_of(self.submit(), self.w, "alice"), ["record_limited"])

    def test_횟수_제한은_다시_접속해도_이어진다(self):
        for _ in range(self.w.hub.cfg.record_limit):
            self.submit()
        self.w.hub.disconnect(self.w.cid["alice"])
        self.w.join("alice")
        self.assertEqual(codes_of(self.submit(), self.w, "alice"), ["record_limited"])

    def test_지난_횟수_장부는_비운다(self):
        self.submit()
        self.assertIn("alice", self.w.hub.lobby._record_times)
        self.w.advance(self.w.hub.cfg.record_window + 1)
        self.w.hub.lobby.tick(self.w.now)
        self.assertNotIn("alice", self.w.hub.lobby._record_times)

    def test_저장하는_사이_연결이_바뀌면_응답은_버리고_기록은_남는다(self):
        out = self.submit()
        self.w.hub.disconnect(self.w.cid["alice"])
        self.assertEqual(self.stored(out), [])
        self.assertEqual(self.store.ranking("clear", "alice")["total"], 1)

    def test_저장하지_못하면_internal_error(self):
        (job,) = of_type(self.submit(), "RecordJob")
        out = self.w.hub.finish_record(job, False, 1.0)
        self.assertEqual([m["code"] for m in msgs(out, "alice", self.w)], ["internal_error"])

    def test_로그인하기_전에는_쓸_수_없다(self):
        self.w.hub.connect(99, "10.9.9.9", 0.0)
        for m in (self.record(), {"type": "ranking_get", "weather": "clear"}):
            out = self.w.send(99, m)
            self.assertEqual([x["code"] for x in msgs(out, 99)], ["not_logged_in"])

    def test_방_안에서도_쓸_수_있고_방에는_영향이_없다(self):
        self.w.send("alice", {"type": "room_create"})
        before = dict(self.w.hub.lobby.rooms)
        self.stored(self.submit())
        self.assertEqual(self.w.hub.lobby.rooms.keys(), before.keys())

    def test_저장소가_없으면_랭킹_메시지는_모르는_종류다(self):
        w = World()   # records 없음 = 랭킹을 지원하지 않는 서버
        w.join("alice")
        for m in (self.record(), {"type": "ranking_get", "weather": "clear"}):
            self.assertEqual(codes_of(w.send("alice", m), w, "alice"), ["unknown_type"])


if __name__ == "__main__":
    unittest.main()
