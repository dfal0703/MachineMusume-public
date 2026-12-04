"""경기 워커 서비스. 로비 서버가 Unix 소켓으로 보내는 작업(업로드 검증, 경기 계산)을 받아 처리한다.

실행:  python3 -I -u worker_main.py --socket /run/machinemusume-worker/worker.sock --allow-user mmserver
요청과 응답은 wproto.py 의 메시지(JSON 헤더 + blob). 요청 종류:
    {"type": "validate_bundle", "id": ..., "sim": "race"(선택)}  + blob 1개(번들)
    {"type": "run_match", "id": ..., "spec": {seed, config, replay_hz, options}, "units": [{"user": 주인, "slot": 칸, "blob": 번호}, ...]}  + 번들 blob 들  (spec 은 jobs.run_match)
    {"type": "status"} / {"type": "ping"}
응답: {"type": "result", "id": ..., "ok": true|false, ...} (+ 리플레이 blob). 실패는 "error": {"code", "message"}.

이 프로세스는 **모델을 열지도 실행하지도 않는다.** 작업마다 자식 프로세스(job_child.py)를 새로 띄우고 감시만 한다:
  - 동시 실행 수(max_concurrent)와 대기열 길이(queue_max)를 제한한다. 넘치면 queue_full.
  - 벽시계 한도(+여유)를 넘기면 자식을 강제 종료한다. (자식도 스스로 한도를 확인한다. 이쪽은 마지막 방어선)
  - 자식의 메모리(RSS)를 0.25초마다 보고, 한도를 넘으면 강제 종료한다.
  - 요청한 쪽이 연결을 끊으면 진행 중인 자식을 종료한다.
  - 소켓에 접속한 쪽의 uid 를 확인한다 (--allow-user). 파일 권한과는 별개의 확인이다.
OS 수준 격리(전용 계정, 네트워크 없음, 시스템 호출 필터 등)는 systemd 서비스(server/deploy/machinemusume-worker.service)가 건다.
"""
import argparse
import asyncio
import os
import pwd
import signal
import socket
import struct
import sys
import time
from dataclasses import dataclass, field

_HERE = os.path.dirname(os.path.abspath(__file__))
_SERVER = os.path.dirname(_HERE)
for _p in (_SERVER,):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import wproto  # noqa: E402

MAX_BUNDLE_BYTES = 16 * 1024 * 1024  # sdk.bundle.MAX_BUNDLE_BYTES 와 같다 (이 프로세스는 sdk 를 불러오지 않는다)
MAX_UNITS = 32  # sim.race.run_race 의 상한과 같다
STDERR_KEEP = 8 * 1024


def log(text):
    print(time.strftime("%H:%M:%S"), text, flush=True)


@dataclass
class Config:
    socket_path: str
    max_concurrent: int = 2          # 동시에 돌리는 작업 수 (이 PC 는 물리 코어 2개)
    queue_max: int = 8               # 자리가 날 때까지 기다리는 작업 수의 상한
    match_wall: float = 60.0         # 경기 한 판의 벽시계 한도(초)
    validate_wall: float = 30.0      # 업로드 검증의 벽시계 한도(초)
    grace: float = 5.0               # 자식이 스스로 한도를 알리고 끝낼 여유. 벽시계 한도 + grace 에 강제 종료
    cpu_slack: float = 10.0          # 자식의 CPU 시간 한도 = 벽시계 한도 + cpu_slack
    rss_mb: int = 768                # 자식 하나의 메모리(RSS) 한도
    max_request_bytes: int = 64 * 1024 * 1024
    max_result_bytes: int = 64 * 1024 * 1024
    step_fuel: int = 5_000_000       # 제어 스텝당 연산량 한도 (sdk.runner.Limits)
    idle_timeout: float = 30.0       # 접속하고 요청을 안 보내는 상대를 끊는 시간
    allow_uids: tuple = None         # None 이면 확인하지 않는다
    python: str = field(default_factory=lambda: sys.executable)
    child_script: str = os.path.join(_HERE, "job_child.py")
    rss_poll: float = 0.25


def read_rss_mb(pid):
    """/proc/<pid>/status 의 VmRSS(MB). 프로세스가 없거나 읽을 수 없으면 None."""
    try:
        with open(f"/proc/{pid}/status", "r") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _result_error(code, message, job_id=None):
    head = {"type": "result", "ok": False, "error": {"code": code, "message": message}}
    if job_id is not None:
        head["id"] = job_id
    return head, []


class Worker:
    def __init__(self, cfg, logger=log):
        self.cfg = cfg
        self._log = logger
        self._slots = asyncio.Semaphore(cfg.max_concurrent)
        self.running = 0
        self.waiting = 0
        self.done = 0
        self.failed = 0
        self._server = None
        self._owns_socket = False
        self._handlers = set()
        self._children = set()

    # ---- 시작/종료 ----------------------------------------------------------------

    async def start(self):
        # 메모리 한도 감시는 /proc/<pid>/status 를 읽어야 한다. 못 읽으면(예: /proc 접근이 막힘) 한도가 조용히 꺼지므로
        # 안전장치가 없는 채로 남의 모델을 돌리지 않도록 시작을 거부한다.
        if read_rss_mb(os.getpid()) is None:
            raise RuntimeError("프로세스의 메모리 사용량을 읽을 수 없어 메모리 한도를 지킬 수 없다 (/proc/<pid>/status 접근 필요)")
        path = self.cfg.socket_path
        if os.path.exists(path):
            try:
                _, w = await asyncio.open_unix_connection(path)
                w.close()
                raise RuntimeError(f"이미 다른 워커가 {path} 에서 돌고 있다")
            except (ConnectionRefusedError, FileNotFoundError):
                os.unlink(path)  # 죽은 워커가 남긴 소켓 파일
        self._server = await asyncio.start_unix_server(self._handle, path=path)
        self._owns_socket = True  # 이 워커가 만든 소켓 파일만 종료할 때 지운다
        os.chmod(path, 0o660)
        self._log(f"[WORKER STARTED] socket={path} slots={self.cfg.max_concurrent} queue={self.cfg.queue_max} "
                  f"match_wall={self.cfg.match_wall:g}s rss={self.cfg.rss_mb}MB")

    async def stop(self):
        if self._server:
            self._server.close()
        for proc in list(self._children):
            self._kill(proc)
        for task in list(self._handlers):
            task.cancel()
        if self._handlers:
            await asyncio.gather(*self._handlers, return_exceptions=True)
        if self._server:
            try:
                await asyncio.wait_for(self._server.wait_closed(), 5.0)
            except asyncio.TimeoutError:
                pass
        if self._owns_socket:
            # 시작하지 못한 워커(예: 이미 다른 워커가 돌고 있다)가 먼저 돌던 워커의 소켓 파일을 지우면 안 된다.
            try:
                os.unlink(self.cfg.socket_path)
            except OSError:
                pass

    # ---- 연결 -----------------------------------------------------------------------

    def _peer_allowed(self, writer):
        if self.cfg.allow_uids is None:
            return True
        sock = writer.get_extra_info("socket")
        try:
            _pid, uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        except (OSError, AttributeError, struct.error):
            return False
        return uid in self.cfg.allow_uids

    async def _send(self, writer, header, blobs=()):
        writer.write(wproto.encode(header, blobs))
        await writer.drain()

    async def _handle(self, reader, writer):
        task = asyncio.current_task()
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)
        try:
            if not self._peer_allowed(writer):
                self._log("[REJECTED] 허용되지 않은 계정의 접속")
                await self._send(writer, *_result_error("forbidden", "이 소켓을 쓸 수 없는 계정이다"))
                return
            while True:
                try:
                    msg = await asyncio.wait_for(wproto.read_message(reader, self.cfg.max_request_bytes), self.cfg.idle_timeout)
                except asyncio.TimeoutError:
                    return
                except wproto.ProtocolError as e:
                    await self._send(writer, *_result_error(e.code, e.message or "통신 규칙 위반"))
                    return
                if msg is None:
                    return
                reply = await self._dispatch_until_disconnect(reader, *msg)
                if reply is None:
                    return  # 요청한 쪽이 먼저 끊었다
                await self._send(writer, *reply)
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            try:
                writer.close()
            except OSError:
                pass

    async def _dispatch_until_disconnect(self, reader, header, blobs):
        """요청을 처리하는 동안 상대가 연결을 끊으면(또는 규칙을 어기고 보내면) 작업을 취소한다."""
        job = asyncio.create_task(self._dispatch(header, blobs))
        gone = asyncio.create_task(reader.read(1))
        try:
            await asyncio.wait({job, gone}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            job.cancel()
            gone.cancel()
            raise
        if job.done():
            gone.cancel()
            # 취소가 끝날 때까지 기다린다. 안 그러면 이 읽기가 reader 를 쥔 채 남아 다음 요청 읽기와 겹친다.
            await asyncio.gather(gone, return_exceptions=True)
            return job.result()
        job.cancel()  # 끊겼다: 진행 중인 자식은 _run_child 의 finally 가 죽인다
        await asyncio.gather(job, return_exceptions=True)
        return None

    # ---- 요청 -----------------------------------------------------------------------

    async def _dispatch(self, header, blobs):
        job_id = header.get("id")
        if not (job_id is None or (type(job_id) in (int, str) and len(str(job_id)) <= 64)):
            return _result_error("bad_request", "id 는 64자 이하의 문자열이나 정수여야 한다")
        kind = header.get("type")
        if kind == "ping":
            return {"type": "pong", **({"id": job_id} if job_id is not None else {})}, []
        if kind == "status":
            return {"type": "status", "running": self.running, "waiting": self.waiting, "max_concurrent": self.cfg.max_concurrent,
                    "queue_max": self.cfg.queue_max, "done": self.done, "failed": self.failed}, []
        if kind not in ("validate_bundle", "run_match"):
            return _result_error("unknown_type", f"알 수 없는 요청: {kind!r}", job_id)
        try:
            child_header = self._build_child_request(kind, header, blobs)
        except ValueError as e:
            return _result_error("bad_request", str(e), job_id)
        t0 = time.monotonic()
        reply, out_blobs = await self._submit(kind, child_header, blobs)
        reply.pop("type", None)
        reply = {"type": "result", **({"id": job_id} if job_id is not None else {}), **reply}
        if reply.get("ok"):
            self.done += 1
        else:
            self.failed += 1
        extra = "" if reply.get("ok") else f" code={reply.get('error', {}).get('code')}"
        self._log(f"[JOB] {kind} id={job_id} blobs={len(blobs)} -> {'ok' if reply.get('ok') else 'FAILED'}{extra} ({time.monotonic() - t0:.2f}s)")
        return reply, out_blobs

    def _build_child_request(self, kind, header, blobs):
        """구조만 확인하고 자식에게 줄 요청을 만든다. (내용 검증은 자식이 한다)"""
        if any(len(b) > MAX_BUNDLE_BYTES for b in blobs):
            raise ValueError(f"번들은 {MAX_BUNDLE_BYTES:,}바이트를 넘을 수 없다")
        wall = self.cfg.match_wall if kind == "run_match" else self.cfg.validate_wall
        limits = {"wall_seconds": wall, "cpu_seconds": wall + self.cfg.cpu_slack, "step_fuel": self.cfg.step_fuel}
        if kind == "validate_bundle":
            if len(blobs) != 1:
                raise ValueError("번들 blob 이 정확히 하나여야 한다")
            sim = header.get("sim")
            if sim is not None and not isinstance(sim, str):
                raise ValueError("sim 은 문자열이어야 한다")
            return {"kind": kind, "sim": sim, "limits": limits}
        spec, units = header.get("spec"), header.get("units")
        if not isinstance(spec, dict):
            raise ValueError("spec 은 객체여야 한다")
        if not isinstance(units, list) or len(units) > MAX_UNITS:  # 봇만 있는 방도 있어서 0개도 받는다 (규칙은 자식이 검사한다)
            raise ValueError(f"units 는 {MAX_UNITS}개 이하의 목록이어야 한다")
        decl = []
        for u in units:
            if not isinstance(u, dict) or not isinstance(u.get("user"), str) or type(u.get("blob")) is not int \
                    or not (0 <= u["blob"] < len(blobs)) or (u.get("slot") is not None and type(u["slot"]) is not int):
                raise ValueError("units 의 각 항목은 {user: 문자열, slot: 정수(선택), blob: 번호} 여야 한다")
            decl.append({"user": u["user"], "slot": u.get("slot"), "blob": u["blob"]})
        return {"kind": kind, "spec": spec, "units": decl, "limits": limits}

    # ---- 작업 실행 -------------------------------------------------------------------

    async def _submit(self, kind, child_header, blobs):
        if self.running >= self.cfg.max_concurrent and self.waiting >= self.cfg.queue_max:
            return _result_error("queue_full", "작업이 너무 밀려 있다. 잠시 뒤에 다시 시도한다")
        self.waiting += 1
        try:
            await self._slots.acquire()
        finally:
            self.waiting -= 1
        self.running += 1
        try:
            return await self._run_child(kind, child_header, blobs)
        finally:
            self.running -= 1
            self._slots.release()

    @staticmethod
    def _kill(proc):
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # 자식은 새 세션의 리더라서 프로세스 그룹 번호가 자기 pid 다
        except (ProcessLookupError, PermissionError):
            pass

    async def _run_child(self, kind, child_header, blobs):
        cfg = self.cfg
        wall = child_header["limits"]["wall_seconds"]
        proc = await asyncio.create_subprocess_exec(
            cfg.python, "-I", "-u", cfg.child_script,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)
        self._children.add(proc)
        reason = []  # 우리가 죽인 이유

        async def feed():
            try:
                proc.stdin.write(wproto.encode(child_header, blobs))
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass  # 자식이 이미 끝났다. 결과/종료 코드로 판단한다
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        async def read_stderr():
            kept = b""
            while True:
                chunk = await proc.stderr.read(4096)
                if not chunk:
                    return kept
                if len(kept) < STDERR_KEEP:
                    kept += chunk[:STDERR_KEEP - len(kept)]

        async def watch_memory():
            while True:
                await asyncio.sleep(cfg.rss_poll)
                rss = read_rss_mb(proc.pid)
                if rss is not None and rss > cfg.rss_mb:
                    reason.append(("memory_limit", f"작업이 메모리 한도({cfg.rss_mb}MB)를 넘었다"))
                    self._kill(proc)
                    return

        feeder = asyncio.create_task(feed())
        err_task = asyncio.create_task(read_stderr())
        monitor = asyncio.create_task(watch_memory())
        msg = None
        try:
            try:
                msg = await asyncio.wait_for(wproto.read_message(proc.stdout, cfg.max_result_bytes), wall + cfg.grace)
            except asyncio.TimeoutError:
                reason.append(("worker_timeout", f"작업이 {wall + cfg.grace:g}초 안에 끝나지 않아 강제로 종료했다"))
            except wproto.ProtocolError as e:
                if e.code == "too_large":
                    reason.append(("result_too_large", "결과가 한도를 넘었다"))
        finally:
            monitor.cancel()
            feeder.cancel()
            self._kill(proc)  # 정상 종료했어도 남은 것이 없도록 그룹 전체를 정리한다
            try:
                await asyncio.wait_for(proc.wait(), 5.0)
            except asyncio.TimeoutError:
                pass
            self._children.discard(proc)
            try:
                stderr_tail = await asyncio.wait_for(err_task, 2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                stderr_tail = b""
            await asyncio.gather(monitor, feeder, return_exceptions=True)

        if msg is not None and msg[0].get("type") == "result":
            header, out_blobs = msg
            return header, out_blobs
        return self._explain_failure(proc.returncode, reason, stderr_tail)

    def _explain_failure(self, returncode, reason, stderr_tail):
        if reason:
            code, message = reason[0]
            return _result_error(code, message)
        if returncode == -signal.SIGXCPU:
            return _result_error("cpu_limit", "작업이 CPU 시간 한도를 넘었다")
        if returncode == -signal.SIGKILL:
            return _result_error("worker_killed", "작업이 강제로 종료됐다 (메모리 부족일 수 있다)")
        tail = stderr_tail.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        self._log(f"[CHILD CRASHED] returncode={returncode} stderr={tail[0][:200]!r}")
        return _result_error("worker_crashed", f"작업 프로세스가 비정상 종료했다 (코드 {returncode})")


# ---- 실행 ---------------------------------------------------------------------------

def parse_args(argv):
    p = argparse.ArgumentParser(description="머신무스메 경기 워커")
    p.add_argument("--socket", required=True, help="Unix 소켓 경로")
    p.add_argument("--allow-user", action="append", default=[], help="소켓에 접속할 수 있는 계정 (여러 번 줄 수 있다. 안 주면 확인하지 않는다)")
    p.add_argument("--max-concurrent", type=int, default=2)
    p.add_argument("--queue-max", type=int, default=8)
    p.add_argument("--match-wall", type=float, default=60.0, help="경기 한 판의 벽시계 한도(초)")
    p.add_argument("--validate-wall", type=float, default=30.0, help="업로드 검증의 벽시계 한도(초)")
    p.add_argument("--rss-mb", type=int, default=768, help="자식 하나의 메모리 한도(MB)")
    p.add_argument("--grace", type=float, default=5.0, help="벽시계 한도 뒤 자식이 스스로 끝낼 여유(초). 이 뒤에 강제 종료한다")
    p.add_argument("--child-script", default=None, help="(시험용) 작업을 맡길 자식 스크립트. 기본은 job_child.py")
    return p.parse_args(argv)


async def run(args):
    uids = tuple(pwd.getpwnam(name).pw_uid for name in args.allow_user) if args.allow_user else None
    cfg = Config(socket_path=args.socket, allow_uids=uids, max_concurrent=args.max_concurrent, queue_max=args.queue_max,
                 match_wall=args.match_wall, validate_wall=args.validate_wall, rss_mb=args.rss_mb, grace=args.grace)
    if args.child_script:
        cfg.child_script = args.child_script
    worker = Worker(cfg)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)  # 시작 로그보다 먼저: 그 사이에 온 종료 신호를 놓치지 않는다
    try:
        await worker.start()
        await stop.wait()
        log("[WORKER STOPPING]")
    finally:
        await worker.stop()


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass
    except (RuntimeError, OSError, KeyError) as e:
        print(f"시작할 수 없습니다: {e or type(e).__name__}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
