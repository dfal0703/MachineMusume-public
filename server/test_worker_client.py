"""worker_client.py 단위 테스트: 가짜 워커(Unix 소켓 서버)를 상대로 요청 모양과 오류 처리를 확인한다.
표준 라이브러리만 쓴다. 진짜 워커와의 시험은 server/worker/test_worker_service.py. 실행: cd server && python3 -m unittest"""
import asyncio
import os
import sys
import tempfile
import unittest

import wproto
from worker_client import WorkerClient, WorkerError, WorkerUnavailable


class FakeWorker:
    """요청을 기록하고 behavior 에 따라 답하는 가짜 워커."""

    def __init__(self, behavior):
        self.behavior = behavior
        self.requests = []
        self._tmp = tempfile.TemporaryDirectory(prefix="mmfw-")
        self.path = os.path.join(self._tmp.name, "w.sock")
        self._server = None
        self._handlers = set()

    async def __aenter__(self):
        self._server = await asyncio.start_unix_server(self._serve, path=self.path)
        return self

    async def __aexit__(self, *exc):
        self._server.close()
        for task in list(self._handlers):  # 잠들어 있는 핸들러가 있으면 정리가 끝나지 않으므로 먼저 취소한다
            task.cancel()
        await asyncio.gather(*self._handlers, return_exceptions=True)
        await self._server.wait_closed()
        self._tmp.cleanup()

    async def _serve(self, reader, writer):
        task = asyncio.current_task()
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)
        try:
            msg = await wproto.read_message(reader)
            if msg is None:
                return
            self.requests.append(msg)
            await self.behavior(msg, writer)
        except (wproto.ProtocolError, ConnectionError):
            pass
        finally:
            writer.close()
            try:  # 닫힘이 끝날 때까지 기다린다. 안 그러면 루프가 먼저 끝나 소켓이 닫히지 않은 채 남는다
                await writer.wait_closed()
            except Exception:
                pass


async def reply_with(header, blobs=()):
    async def behavior(msg, writer):
        writer.write(wproto.encode(header, blobs))
        await writer.drain()
    return behavior


needs_unix = unittest.skipIf(sys.platform == "win32", "Unix 소켓이 필요하다 (워커는 리눅스 전용)")


def run(coro):
    return asyncio.run(coro)


@needs_unix
class RequestShapeTests(unittest.TestCase):
    def test_ping과_status(self):
        async def go():
            async with FakeWorker(await reply_with({"type": "pong"})) as fw:
                return await WorkerClient(fw.path).ping(), fw.requests
        ok, reqs = run(go())
        self.assertTrue(ok)
        self.assertEqual(reqs[0][0]["type"], "ping")

        async def go2():
            async with FakeWorker(await reply_with({"type": "status", "running": 1})) as fw:
                return await WorkerClient(fw.path).status()
        self.assertEqual(run(go2())["running"], 1)

    def test_번들_검증_요청의_모양(self):
        async def go():
            async with FakeWorker(await reply_with({"type": "result", "ok": True, "report": {"name": "m"}})) as fw:
                reply = await WorkerClient(fw.path).validate_bundle(b"BUNDLE", sim="race", job_id="v1")
                return reply, fw.requests
        reply, reqs = run(go())
        self.assertEqual(reply["report"]["name"], "m")
        header, blobs = reqs[0]
        self.assertEqual((header["type"], header["sim"], header["id"], blobs), ("validate_bundle", "race", "v1", [b"BUNDLE"]))

    def test_sim_과_id_는_안_주면_보내지_않는다(self):
        async def go():
            async with FakeWorker(await reply_with({"type": "result", "ok": True})) as fw:
                await WorkerClient(fw.path).validate_bundle(b"B")
                return fw.requests[0][0]
        header = run(go())
        self.assertNotIn("sim", header)
        self.assertNotIn("id", header)

    def test_경기_요청은_번들을_blob_으로_보내고_유닛은_번호로_가리킨다(self):
        async def go():
            async with FakeWorker(await reply_with({"type": "result", "ok": True}, [b"REPLAY"])) as fw:
                units = [{"user": "alice", "bundle": b"AAA"}, {"user": "bob", "bundle": b"BB"}]
                res, replay = await WorkerClient(fw.path).run_match({"seed": 1, "seconds": 30}, units, job_id=5)
                return res, replay, fw.requests[0]
        res, replay, (header, blobs) = run(go())
        self.assertEqual((res["ok"], replay), (True, b"REPLAY"))
        self.assertEqual(blobs, [b"AAA", b"BB"])
        self.assertEqual(header["units"], [{"user": "alice", "blob": 0}, {"user": "bob", "blob": 1}])
        self.assertEqual((header["type"], header["spec"], header["id"]), ("run_match", {"seed": 1, "seconds": 30}, 5))

    def test_리플레이가_없는_실패_응답(self):
        async def go():
            async with FakeWorker(await reply_with({"type": "result", "ok": False, "error": {"code": "queue_full"}})) as fw:
                return await WorkerClient(fw.path).run_match({}, [{"user": "a", "bundle": b"x"}])
        res, replay = run(go())
        self.assertEqual((res["error"]["code"], replay), ("queue_full", None))


@needs_unix
class FailureTests(unittest.TestCase):
    def test_소켓이_없으면_WorkerUnavailable(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(WorkerUnavailable) as cm:
                run(WorkerClient(os.path.join(d, "none.sock"), connect_timeout=0.3).ping())
        self.assertEqual(cm.exception.code, "unavailable")
        self.assertIsInstance(cm.exception, WorkerError)

    def test_답이_없으면_timeout(self):
        async def never(msg, writer):
            await asyncio.sleep(30)

        async def go():
            async with FakeWorker(never) as fw:
                await WorkerClient(fw.path).call({"type": "ping"}, timeout=0.3)
        with self.assertRaises(WorkerError) as cm:
            run(go())
        self.assertEqual(cm.exception.code, "timeout")

    def test_답하지_않고_닫으면_closed(self):
        async def hangup(msg, writer):
            return

        async def go():
            async with FakeWorker(hangup) as fw:
                await WorkerClient(fw.path).call({"type": "ping"}, timeout=5)
        with self.assertRaises(WorkerError) as cm:
            run(go())
        self.assertEqual(cm.exception.code, "closed")

    def test_쓰레기를_보내면_protocol(self):
        async def garbage(msg, writer):
            writer.write(b"\x00\x00\x00\x07not json")
            await writer.drain()

        async def go():
            async with FakeWorker(garbage) as fw:
                await WorkerClient(fw.path).call({"type": "ping"}, timeout=5)
        with self.assertRaises(WorkerError) as cm:
            run(go())
        self.assertEqual(cm.exception.code, "protocol")

    def test_응답이_한도를_넘으면_protocol(self):
        async def go():
            async with FakeWorker(await reply_with({"type": "result", "ok": True}, [b"x" * 2000])) as fw:
                await WorkerClient(fw.path, max_total=1000).call({"type": "ping"}, timeout=5)
        with self.assertRaises(WorkerError) as cm:
            run(go())
        self.assertEqual(cm.exception.code, "protocol")

    def test_요청이_너무_크면_보내기_전에_ValueError(self):
        async def go():
            async with FakeWorker(await reply_with({"type": "result"})) as fw:
                await WorkerClient(fw.path).call({"type": "x"}, [b""] * (wproto.MAX_BLOBS + 1))
        with self.assertRaises(ValueError):
            run(go())


if __name__ == "__main__":
    unittest.main()
