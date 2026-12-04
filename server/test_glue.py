"""machine_server.py 의 작업 실행(모델 검증, 삭제, 경기) 단위 테스트. 소켓 없이 스텁 워커와 스텁 저장소로 오류 매핑을 본다.
통합 시험(실제 소켓)은 tests/test_lobby_integration.py. 여기서는 거기서 만들기 어려운 분기를 다룬다:
워커의 각종 오류, 저장소가 터졌을 때, 경기를 시작한 뒤에 모델이 바뀐 경우, 어떤 일이 있어도 Hub 에 결과를 알려 주는지.
실행: cd server && python3 -m unittest
"""
import asyncio
import unittest

import hub as hubmod
import machine_server
import worker_client
from hub import Config, DeleteModelJob, MatchJob, RecordJob, UploadJob


class StubModels:
    """blobs 의 키는 (사용자, 칸)."""

    def __init__(self, blobs=None):
        self.blobs = dict(blobs or {})
        self.puts = []
        self.fail_on = set()

    def put(self, user, slot, blob, report, now):
        if "put" in self.fail_on:
            raise OSError("디스크가 가득 참")
        self.puts.append((user, slot, blob, report, now))
        replaced = (user, slot) in self.blobs
        self.blobs[(user, slot)] = blob
        return replaced

    def info(self, user, slot):
        return {"name": "stub", "size": len(self.blobs[(user, slot)])} if (user, slot) in self.blobs else None

    def has(self, user, slot):
        return (user, slot) in self.blobs

    def get_blob(self, user, slot):
        if "get" in self.fail_on:
            raise OSError("읽지 못함")
        return self.blobs.get((user, slot))

    def delete(self, user, slot):
        if "delete" in self.fail_on:
            raise OSError("지우지 못함")
        return self.blobs.pop((user, slot), None) is not None


class StubWorker:
    def __init__(self, validate=None, run=None, exc=None):
        self.validate, self.run, self.exc = validate, run, exc
        self.calls = []

    async def validate_bundle(self, blob, sim=None):
        self.calls.append(("validate", blob, sim))
        if self.exc:
            raise self.exc
        return self.validate

    async def run_match(self, spec, units):
        self.calls.append(("run", spec, units))
        if self.exc:
            raise self.exc
        return self.run


class Recorder:
    """Hub 대신 finish_* 호출을 기록한다."""

    def __init__(self):
        self.calls = []

    def finish_upload(self, job, outcome, now):
        self.calls.append(("upload", outcome))
        return []

    def finish_delete(self, job, existed, now):
        self.calls.append(("delete", existed))
        return []

    def finish_match(self, job, outcome, now):
        self.calls.append(("match", outcome))
        return []

    def finish_record(self, job, result, now):
        self.calls.append(("record", result))
        return []


def make_server(models, worker, cfg=None, **kw):
    logs = []
    srv = machine_server.Server(None, cfg or Config(), models=models, worker=worker, wall=lambda: 1234.5, logger=logs.append, **kw)
    srv.hub = Recorder()
    srv.logs = logs
    return srv


def run(coro):
    return asyncio.run(coro)


UPLOAD = UploadJob(1, "alice", 2, b"BUNDLE", "0" * 64, 7)
OPTIONS = {"kind": "private", "models_per_player": 2, "bots": ["limp"]}
MATCH = MatchJob("m1", "ROOM01", ("alice", "bob", "carol"), (("alice", 1), ("alice", 3), ("bob", 2)),
                 {"seed": 5, "config": {}, "replay_hz": 25, "options": OPTIONS})
GOOD_RESULT = {"type": "result", "ok": True, "kind": "match", "seed": 5, "config": {}, "options": OPTIONS,
               "units": [{"lane": 0, "user": "alice", "name": "alice#1"}, {"lane": 1, "user": "alice", "name": "alice#3"},
                         {"lane": 2, "user": "bob", "name": "bob"}, {"lane": 3, "user": "", "name": "흐물이"}],
               "ranking": [3, 0, 1, 2], "time_used": 3.0}
FULL = {("alice", 1): b"A1" * 5, ("alice", 3): b"A3" * 5, ("bob", 2): b"B2" * 5}


class UploadOutcomeTests(unittest.TestCase):
    def outcome(self, models=None, worker="stub", **kw):
        models = models or StubModels()
        srv = make_server(models, StubWorker(**kw) if worker == "stub" else worker)
        return run(srv._upload_outcome(UPLOAD)), models, srv

    def test_통과하면_저장하고_정보를_돌려준다(self):
        report = {"name": "n", "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 5}
        out, models, srv = self.outcome(validate={"ok": True, "report": report})
        self.assertEqual(out, {"kind": "stored", "info": {"name": "stub", "size": 6}, "replaced": False})
        self.assertEqual(sorted(models.blobs), [("alice", 2)])  # 다른 칸에는 손대지 않는다
        self.assertEqual(models.puts, [("alice", 2, b"BUNDLE", report, 1234.5)])  # 칸과 벽시계 시각으로 저장한다
        self.assertEqual(srv.worker.calls, [("validate", b"BUNDLE", "race")])

    def test_다시_올리면_replaced(self):
        report = {"name": "n", "obs_dim": 38, "act_dim": 10, "max_fuel_per_step": 5}
        out, models, _ = self.outcome(models=StubModels({("alice", 2): b"old", ("alice", 1): b"other"}), validate={"ok": True, "report": report})
        self.assertTrue(out["replaced"])
        self.assertEqual(models.blobs, {("alice", 2): b"BUNDLE", ("alice", 1): b"other"})  # 같은 칸만 덮어쓴다

    def test_번들이_규칙에_어긋나면_거절하고_저장하지_않는다(self):
        for source in ("bundle", "runner"):
            out, models, _ = self.outcome(validate={"ok": False, "error": {"source": source, "code": "dim_mismatch", "message": "차원이 다름"}})
            self.assertEqual(out, {"kind": "rejected", "error": {"source": source, "code": "dim_mismatch", "message": "차원이 다름"}})
            self.assertEqual(models.puts, [])

    def test_워커의_사정은_거절이_아니다(self):
        out, models, _ = self.outcome(validate={"ok": False, "error": {"code": "queue_full", "message": "밀려 있음"}})
        self.assertEqual(out, {"kind": "failed", "code": "queue_full", "message": "밀려 있음"})
        self.assertEqual(models.puts, [])
        out, _, _ = self.outcome(validate={"ok": False})  # 오류 설명이 아예 없어도 터지지 않는다
        self.assertEqual((out["kind"], out["code"]), ("failed", "worker_failed"))

    def test_워커에_닿지_못하면(self):
        out, _, _ = self.outcome(exc=worker_client.WorkerUnavailable("소켓 없음"))
        self.assertEqual(out, {"kind": "unavailable", "message": "소켓 없음"})
        out, _, _ = self.outcome(worker=None)
        self.assertEqual(out["kind"], "unavailable")

    def test_워커와의_통신이_깨지면(self):
        for code in ("timeout", "protocol", "closed"):
            out, _, _ = self.outcome(exc=worker_client.WorkerError(code, "상세"))
            self.assertEqual(out, {"kind": "failed", "code": code, "message": "상세"})

    def test_저장소가_터져도_Hub_에_결과를_알린다(self):
        models = StubModels()
        models.fail_on.add("put")
        srv = make_server(models, StubWorker(validate={"ok": True, "report": {"name": "n", "obs_dim": 1, "act_dim": 1, "max_fuel_per_step": 1}}))
        run(srv._run_upload(UPLOAD))
        self.assertEqual(srv.hub.calls, [("upload", {"kind": "failed", "code": "internal_error", "message": "서버 내부 오류"})])
        self.assertTrue(any("INTERNAL ERROR" in line for line in srv.logs))


class MatchOutcomeTests(unittest.TestCase):
    def outcome(self, models=None, cfg=None, **kw):
        models = models if models is not None else StubModels(FULL)
        worker = StubWorker(**kw)
        srv = make_server(models, worker, cfg)
        return run(srv._match_outcome(MATCH)), worker, srv

    def test_성공하면_요약과_리플레이를_돌려준다(self):
        out, worker, _ = self.outcome(run=(GOOD_RESULT, b"REPLAY"))
        self.assertEqual(out, {"ok": True, "summary": GOOD_RESULT, "replay": b"REPLAY", "wall": 1234.5})
        kind, spec, units = worker.calls[0]
        self.assertEqual(spec, MATCH.spec)
        self.assertEqual(units, [{"user": "alice", "slot": 1, "bundle": b"A1" * 5}, {"user": "alice", "slot": 3, "bundle": b"A3" * 5},
                                 {"user": "bob", "slot": 2, "bundle": b"B2" * 5}])  # 출전 목록의 순서가 라인 순서. carol 은 구경만이라 없다

    def test_시작한_뒤_모델이_사라졌으면(self):
        out, worker, _ = self.outcome(models=StubModels({k: v for k, v in FULL.items() if k != ("alice", 3)}), run=(GOOD_RESULT, b"R"))
        self.assertEqual((out["ok"], out["code"]), (False, "model_missing"))
        self.assertIn("alice", out["message"])
        self.assertIn("3번", out["message"])
        self.assertEqual(worker.calls, [])  # 워커는 부르지 않는다

    def test_시작한_뒤_모델이_커져서_한도를_넘으면(self):
        cfg = Config(max_match_bundle_bytes=25)  # 모델 셋의 합은 30
        out, worker, _ = self.outcome(cfg=cfg, run=(GOOD_RESULT, b"R"))
        self.assertEqual((out["ok"], out["code"]), (False, "models_too_large"))
        self.assertEqual(worker.calls, [])
        out, _, _ = self.outcome(cfg=Config(max_match_bundle_bytes=30), run=(GOOD_RESULT, b"R"))  # 딱 한도면 된다
        self.assertTrue(out["ok"])

    def test_워커가_경기를_못_했다고_하면_그_코드를_그대로_전한다(self):
        out, _, _ = self.outcome(run=({"ok": False, "error": {"code": "match_timeout", "message": "너무 오래 걸림"}}, None))
        self.assertEqual(out, {"ok": False, "code": "match_timeout", "message": "너무 오래 걸림"})
        out, _, _ = self.outcome(run=({"ok": False}, None))
        self.assertEqual((out["ok"], out["code"]), (False, "worker_failed"))

    def test_리플레이가_없으면_실패(self):
        out, _, _ = self.outcome(run=(GOOD_RESULT, None))
        self.assertEqual((out["ok"], out["code"]), (False, "worker_failed"))

    def test_워커에_닿지_못하거나_통신이_깨지면(self):
        out, _, _ = self.outcome(exc=worker_client.WorkerUnavailable("소켓 없음"))
        self.assertEqual((out["ok"], out["code"], out["message"]), (False, "worker_unavailable", "소켓 없음"))
        out, _, _ = self.outcome(exc=worker_client.WorkerError("timeout", "90초"))
        self.assertEqual((out["ok"], out["code"]), (False, "worker_failed"))
        self.assertIn("timeout", out["message"])
        models = StubModels({"alice": b"A", "bob": b"B"})
        srv = make_server(StubModels(FULL), None)
        self.assertEqual(run(srv._match_outcome(MATCH))["code"], "worker_unavailable")

    def test_저장소가_터져도_Hub_에_결과를_알린다(self):
        models = StubModels(FULL)
        models.fail_on.add("get")
        srv = make_server(models, StubWorker(run=(GOOD_RESULT, b"R")))
        run(srv._run_match(MATCH))
        self.assertEqual([(kind, out["ok"], out["code"]) for kind, out in srv.hub.calls], [("match", False, "internal_error")])
        self.assertTrue(any("INTERNAL ERROR" in line for line in srv.logs))

    def test_성공과_실패가_로그에_남는다(self):
        srv = make_server(StubModels(FULL), StubWorker(run=(GOOD_RESULT, b"R")))
        run(srv._run_match(MATCH))
        self.assertTrue(any(line.startswith("[MATCH]") and "m1" in line for line in srv.logs))
        self.assertEqual(srv.hub.calls[0][0], "match")


    def test_결과_요약의_모양이_이상해도_로그가_터지지_않고_Hub_에_알린다(self):
        for summary in ({"units": [{"lane": 0}], "ranking": [0]}, {"ranking": [7]}, {}):
            with self.subTest(summary=summary):
                srv = make_server(StubModels(FULL), StubWorker(run=({"ok": True, **summary}, b"R")))
                run(srv._run_match(MATCH))
                self.assertEqual([(kind, out["ok"]) for kind, out in srv.hub.calls], [("match", True)])  # 판단은 Hub(로비)가 한다
                self.assertFalse([line for line in srv.logs if "INTERNAL ERROR" in line])


class DeleteTests(unittest.TestCase):
    JOB = DeleteModelJob(1, "alice", 2, 3)

    def test_지운_결과를_알린다(self):
        models = StubModels({("alice", 2): b"A", ("alice", 1): b"keep"})
        srv = make_server(models, None)
        run(srv._run_delete(self.JOB))
        run(srv._run_delete(self.JOB))
        self.assertEqual(srv.hub.calls, [("delete", True), ("delete", False)])
        self.assertEqual(models.blobs, {("alice", 1): b"keep"})  # 그 칸만 지운다

    def test_지우지_못하면_None_으로_알린다(self):
        models = StubModels({("alice", 2): b"A"})
        models.fail_on.add("delete")
        srv = make_server(models, None)
        run(srv._run_delete(self.JOB))
        self.assertEqual(srv.hub.calls, [("delete", None)])
        self.assertTrue(any("INTERNAL ERROR" in line for line in srv.logs))


class StubRecords:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def submit(self, user, record, stored_at):
        if self.fail:
            raise OSError("디스크가 가득 참")
        self.calls.append((user, record, stored_at))
        return {"improved": True, "rank": 2, "total": 5, "best": {"rank": 2}}


class RecordTests(unittest.TestCase):
    DONE = {"weather": "clear", "seed": 1, "finished": True, "time": 21.2, "distance": 55.0, "generation": 3, "recorded_at": 1.0, "model_name": "m"}
    FAIL = {**DONE, "finished": False, "time": -1.0, "distance": 12.5}

    def test_저장하고_결과를_알린다(self):
        records = StubRecords()
        srv = make_server(None, None, records=records)
        run(srv._run_record(RecordJob(1, "alice", self.DONE, "L9")))
        self.assertEqual(records.calls, [("alice", self.DONE, 1234.5)])   # 저장 시각은 서버의 벽시계다
        self.assertEqual(srv.hub.calls, [("record", {"improved": True, "rank": 2, "total": 5, "best": {"rank": 2}})])
        self.assertTrue(any(line == "[RECORD] alice clear 완주 21.2초 -> 새 기록 2위/5명" for line in srv.logs), srv.logs)

    def test_못_넘은_기록의_로그(self):
        srv = make_server(None, None, records=StubRecords())
        run(srv._run_record(RecordJob(1, "bob", self.FAIL, None)))
        self.assertTrue(any(line == "[RECORD] bob clear 미완주 12.5m -> 새 기록 2위/5명" for line in srv.logs), srv.logs)

    def test_저장하지_못해도_False_로_알린다(self):
        srv = make_server(None, None, records=StubRecords(fail=True))
        run(srv._run_record(RecordJob(1, "alice", self.DONE, "L9")))
        self.assertEqual(srv.hub.calls, [("record", False)])
        self.assertTrue(any("INTERNAL ERROR" in line for line in srv.logs))


class StopTests(unittest.TestCase):
    def test_정지하면_진행_중인_작업을_취소하고_끝날_때까지_기다린다(self):
        """RunningServer.stop() 은 남은 작업을 따로 취소하므로, Server.stop() 자체가 하는지 여기서 본다."""
        async def go():
            srv = make_server(StubModels(), None, host="127.0.0.1", port=0)
            await srv.start()
            started, state = asyncio.Event(), {}

            async def slow_job():
                started.set()
                try:
                    await asyncio.sleep(3600)
                except asyncio.CancelledError:
                    state["cancelled"] = True
                    await asyncio.sleep(0.05)  # 정리하는 데 시간이 걸려도 stop() 은 기다려야 한다
                    state["cleaned"] = True
                    raise

            srv._spawn(slow_job())
            await started.wait()
            await srv.stop()
            return dict(state), set(srv._tasks)

        state, left = run(go())
        self.assertEqual(state, {"cancelled": True, "cleaned": True})
        self.assertEqual(left, set())


class HubIntegrationTests(unittest.TestCase):
    """진짜 Hub 와 이어서: 지우지 못했다(None)는 알림이 연결을 닫는 오류로 나간다."""

    def test_삭제_실패는_internal_error(self):
        from test_lobby import World
        w = World()
        w.join("alice")
        job = [a for a in w.send("alice", {"type": "model_delete", "slot": 1, "rid": 4}) if isinstance(a, DeleteModelJob)][0]
        out = w.hub.finish_delete(job, None, 1.0)
        self.assertEqual([a.msg["code"] for a in out if isinstance(a, hubmod.Send)], ["internal_error"])
        self.assertTrue(any(isinstance(a, hubmod.Close) for a in out))


if __name__ == "__main__":
    unittest.main()
