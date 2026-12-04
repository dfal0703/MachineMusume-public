"""로비 서버가 경기 워커에게 작업을 맡기는 클라이언트. 표준 라이브러리만 쓴다 (로비 서버와 같은 환경에서 돈다).

    client = WorkerClient("/run/machinemusume-worker/worker.sock")
    result = await client.validate_bundle(bundle_bytes, sim="race")      # {"ok": True, "report": ...} 또는 {"ok": False, "error": ...}
    result, replay = await client.run_match({"seed": 1, "config": {"duration": 30}}, [{"user": "alice", "bundle": b"..."}, ...])

요청마다 연결을 새로 연다. 워커에 닿지 못하거나 통신 규칙이 깨지면 WorkerError(WorkerUnavailable), 작업이 한도를 넘거나 번들이
규칙에 어긋나는 것은 오류가 아니라 돌려받는 결과(ok=False, error.code)다. 워커는 server/worker/worker_main.py.
"""
import asyncio
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import wproto  # noqa: E402


class WorkerError(Exception):
    """워커와 주고받지 못했다. code: unavailable | timeout | protocol | closed"""

    def __init__(self, code, message=""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


class WorkerUnavailable(WorkerError):
    def __init__(self, message=""):
        super().__init__("unavailable", message)


class WorkerClient:
    def __init__(self, socket_path, connect_timeout=3.0, max_total=wproto.DEFAULT_MAX_TOTAL):
        self.socket_path = socket_path
        self.connect_timeout = connect_timeout
        self.max_total = max_total

    async def call(self, header, blobs=(), timeout=120.0):
        """요청 하나를 보내고 응답 (header, [blob...]) 을 받는다."""
        request = wproto.encode(header, blobs)  # 연결하기 전에 만든다. 요청이 잘못됐으면(ValueError) 연결을 열지 않는다
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(self.socket_path), self.connect_timeout)
        except (OSError, asyncio.TimeoutError) as e:
            raise WorkerUnavailable(f"{self.socket_path} 에 연결할 수 없다 ({type(e).__name__})") from None
        try:
            writer.write(request)
            await writer.drain()
            msg = await asyncio.wait_for(wproto.read_message(reader, self.max_total), timeout)
        except asyncio.TimeoutError:
            raise WorkerError("timeout", f"워커가 {timeout:g}초 안에 답하지 않았다") from None
        except wproto.ProtocolError as e:
            raise WorkerError("protocol", str(e)) from None
        except (ConnectionError, OSError) as e:
            raise WorkerError("closed", f"워커와의 연결이 끊어졌다 ({type(e).__name__})") from None
        finally:
            writer.close()
            try:
                await writer.wait_closed()  # 닫힘이 끝날 때까지 기다린다
            except Exception:
                pass
        if msg is None:
            raise WorkerError("closed", "워커가 답하지 않고 연결을 닫았다")
        return msg

    async def ping(self, timeout=5.0):
        header, _ = await self.call({"type": "ping"}, timeout=timeout)
        return header.get("type") == "pong"

    async def status(self, timeout=5.0):
        header, _ = await self.call({"type": "status"}, timeout=timeout)
        return header

    async def validate_bundle(self, bundle_bytes, sim=None, timeout=60.0, job_id=None):
        header = {"type": "validate_bundle"}
        if sim is not None:
            header["sim"] = sim
        if job_id is not None:
            header["id"] = job_id
        reply, _ = await self.call(header, [bundle_bytes], timeout)
        return reply

    async def run_match(self, spec, units, timeout=90.0, job_id=None):
        """units: [{"user": 주인, "slot": 대표 모델 칸(선택), "bundle": 번들 바이트}, ...]. 봇과 방 규칙은 spec["options"] 에 있다.
        (결과 헤더, 리플레이 바이트 또는 None) 을 돌려준다."""
        header = {"type": "run_match", "spec": spec,
                  "units": [{"user": u["user"], **({"slot": u["slot"]} if "slot" in u else {}), "blob": i} for i, u in enumerate(units)]}
        if job_id is not None:
            header["id"] = job_id
        reply, blobs = await self.call(header, [u["bundle"] for u in units], timeout)
        return reply, (blobs[0] if blobs else None)
