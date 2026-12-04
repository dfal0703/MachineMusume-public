"""클라이언트의 로비 시험용 환경: 서버의 **진짜 로비 코드**와, 소켓 없이 메모리에서 **진짜 워커 로직**(server/worker/jobs.py)을 부르는 워커.

서버 PC 의 시험은 가짜 워커나 진짜 워커 서비스를 Unix 소켓으로 부른다. Unix 소켓이 없는 Windows 에서는 그 시험이 건너뛰어진다.
여기서는 워커의 일(번들 검사, 경기 계산)을 `jobs.validate_bundle`/`jobs.run_match` 로 직접 하므로 어디서든 진짜 `sdk`/`sim` 으로 끝까지 돈다.
(OS 수준 격리는 워커 서비스의 일이라 여기에 없다.) 서버 코드(server/)와 support.py 는 고치지 않는다.

이 파일 이름이 `test` 로 시작하지 않아서 시험으로 수집되지 않는다. numpy, mujoco, wasmtime 이 있어야 쓸 수 있다(`HAVE_SIM`).
"""
import asyncio
import importlib.util
import os
import sys
import tempfile
import threading

import support
from support import RunningServer, accounts, machine_server, modelsmod, recordsmod, tlsutil

HAVE_SIM = all(importlib.util.find_spec(m) is not None for m in ("numpy", "mujoco", "wasmtime"))

_WORKER_DIR = os.path.join(support.SERVER_DIR, "worker")


class InProcessWorker:
    """server/worker_client.WorkerClient 와 같은 비동기 인터페이스(ping, status, validate_bundle, run_match)를 메모리에서 흉내 낸다."""

    def __init__(self, wall_seconds=60.0):
        self.wall_seconds = wall_seconds        # 경기 한 판의 벽시계 한도 (서버의 워커 기본값 60초). 느린 환경에서 시험할 때 늘린다
        if _WORKER_DIR not in sys.path:
            sys.path.insert(0, _WORKER_DIR)
        import jobs
        self.jobs = jobs
        self.requests = []

    async def ping(self, timeout=5.0):
        return True

    async def status(self, timeout=5.0):
        return {"type": "status", "in_process": True}

    def _error(self, e):
        return {"type": "result", "ok": False, "error": {"code": e.code, "message": e.message}}

    async def validate_bundle(self, bundle_bytes, sim=None, timeout=60.0, job_id=None):
        self.requests.append(("validate_bundle", len(bundle_bytes)))
        try:
            payload, _ = await asyncio.to_thread(self.jobs.validate_bundle, bundle_bytes, sim)
        except self.jobs.JobError as e:
            return self._error(e)
        return {"type": "result", **payload}

    async def run_match(self, spec, units, timeout=90.0, job_id=None):
        self.requests.append(("run_match", spec, [u["user"] for u in units]))
        try:
            payload, out = await asyncio.to_thread(self.jobs.run_match, spec, units, self.wall_seconds)
        except self.jobs.JobError as e:
            return self._error(e), None
        return {"type": "result", **payload}, (out[0] if out else None)


class LobbyServer(RunningServer):
    """RunningServer 와 같지만 로비 기능이 켜져 있고 워커가 InProcessWorker 다."""

    def __init__(self, config=None, tls=False, tick_interval=0.05, data_dir=None):
        super().__init__(config, tls=tls, tick_interval=tick_interval, data_dir=data_dir, lobby=True)
        self.worker = InProcessWorker()

    def start(self):                    # RunningServer.start 와 같다. 워커만 우리 것을 꽂는다.
        self._tmp = None
        if self._given_dir is None:
            self._tmp = tempfile.TemporaryDirectory()
            self.data_dir = self._tmp.name
        else:
            self.data_dir = self._given_dir
        self.store = accounts.AccountStore(os.path.join(self.data_dir, "accounts.sqlite3"))
        self.models = modelsmod.ModelStore(os.path.join(self.data_dir, "models.sqlite3"))
        self.records = recordsmod.RecordStore(os.path.join(self.data_dir, "records.sqlite3"))
        ctx = None
        if self.tls:
            cert, key, self.fingerprint = tlsutil.ensure_cert(os.path.join(self.data_dir, "tls"))
            ctx = tlsutil.make_server_context(cert, key)
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()
        self.server = machine_server.Server(self.store, self.config, ctx, "127.0.0.1", 0, tick_interval=self.tick_interval,
                                            logger=self.logs.append, models=self.models, worker=self.worker, records=self.records)
        asyncio.run_coroutine_threadsafe(self.server.start(), self.loop).result(10)
        self.port = self.server.port
        return self
