"""머신무스메 서버 (TCP + TLS).

실행:  python3 server/machine_server.py [--host H] [--port P] [--data-dir D] [--open-register] [--no-tls] [--tls-next-dir D2 --sni-phase {off,A,B,C,R} [--tls-spare-dir D3]] [--min-tls {1.2,1.3}]

프로토콜의 기준 문서는 docs/PROTOCOL.md 이다. 요약:
    - TCP(기본 7979), 기본은 TLS. 프레임 = 4바이트 big-endian 길이 + UTF-8 JSON (wire.py)
    - 연결되면 서버가 hello 를 보낸다. 클라이언트는 login(아이디/비밀번호/버전)을 보낸다. 없는 아이디면 --open-register 로 열어 둔 동안에만 계정이 만들어진다.
    - 규칙(로그인, 시간 초과, 실패 제한, 중복 로그인)은 hub.py, 대표 모델/방/경기/리플레이는 lobby.py, 계정 저장은 accounts.py,
      대표 모델 저장은 models.py. 이 파일은 소켓과 느린 일(워커 호출, 디스크)의 실행만 다룬다.
    - 모델 검증과 경기 계산은 경기 워커(server/worker, 별도 서비스)가 한다. 이쪽은 Unix 소켓으로 부탁하고 결과를 Hub 에 알려 줄 뿐이다.

--no-tls 는 같은 PC 안에서 개발/시험할 때만 쓴다. 비밀번호가 평문으로 오가므로 127.0.0.1/::1/localhost 에만 열 수 있다.
"""
import argparse
import asyncio
import ipaddress
import os
import signal
import sys
import time
import traceback

# python3 -I (격리 모드)로 실행해도 옆에 있는 모듈(accounts.py 등)과 저장소 루트의 common 패키지를 찾을 수 있게 넣어 둔다.
_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (_HERE, os.path.dirname(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import accounts  # noqa: E402
import hub as hubmod  # noqa: E402
import models as modelsmod  # noqa: E402
import records as recordsmod  # noqa: E402
import tlsutil  # noqa: E402
import updates as updatesmod  # noqa: E402
import worker_client  # noqa: E402
from common import wire  # noqa: E402

DEFAULT_PORT = 7979
DEFAULT_WORKER_SOCKET = "/run/machinemusume-worker/worker.sock"
WRITE_BUFFER_LIMIT = 256 * 1024  # 상대가 안 읽어 가서 보낼 것이 이만큼 쌓이면 연결을 닫는다
TLS_HANDSHAKE_TIMEOUT = 10.0


def log(text):
    print(time.strftime("%H:%M:%S"), text, flush=True)


class Server:
    def __init__(self, store, config=None, ssl_context=None, host="127.0.0.1", port=DEFAULT_PORT,
                 clock=time.monotonic, wall=time.time, tick_interval=1.0, logger=log, models=None, worker=None, updates=None, code_updates=None, records=None,
                 sni_gate=None, sni_log_interval=60.0):
        """store: 계정 저장소. models: 대표 모델 저장소(ModelStore) — 주면 로비 기능이 켜진다. worker: 경기 워커 클라이언트(WorkerClient)
        — 없으면 모델 검증과 경기가 worker_unavailable 로 실패한다. records: 훈련 랭킹 기록 저장소(RecordStore) — 없으면 랭킹 메시지는 unknown_type 이다.
        sni_gate: TLS 의 접속 이름 문(tlsutil.SniGate). 있으면 sni_log_interval 초마다 이름의 종류별 접속 수를 [SNI] 한 줄로 남긴다(센 것이 없으면 남기지 않는다)."""
        self.store = store
        self.models = models
        self.records = records
        self._sni_gate = sni_gate
        self._sni_log_interval = sni_log_interval
        self._sni_task = None
        self.worker = worker
        self.cfg = config or hubmod.Config()
        self.hub = hubmod.Hub(store, self.cfg, models, updates, code_updates, records=records)
        self._ssl = ssl_context
        self.host = host
        self.port = port
        self._clock = clock
        self._wall = wall
        self._tick_interval = tick_interval
        self._log = logger
        self._writers = {}      # conn_id -> StreamWriter
        self._addrs = {}        # conn_id -> 상대 IP (로그용)
        self._closing = set()   # 우리가 닫기로 한 conn_id
        self._tasks = set()      # 진행 중인 작업 (로그인, 모델 검증, 경기)
        self._handlers = set()   # 진행 중인 연결 처리 작업 (연결 하나당 하나)
        self._stopping = False
        self._next_conn_id = 1
        self._server = None
        self._ticker = None

    # ---- 시작/종료 ---------------------------------------------------------------

    async def start(self):
        # reuse_address 는 넘기지 않는다: 기본값이 POSIX 에서는 True, Windows 에서는 False 다.
        # Windows 의 SO_REUSEADDR 는 다른 프로세스가 같은 포트를 가로채게 허용하므로 켜면 안 된다.
        self._server = await asyncio.start_server(
            self._handle, self.host, self.port, ssl=self._ssl,
            ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT if self._ssl else None,
            ssl_shutdown_timeout=5.0 if self._ssl else None,
        )
        self.port = self._server.sockets[0].getsockname()[1]  # port=0 이면 운영체제가 정한 포트
        self._ticker = asyncio.create_task(self._tick_loop())
        if self._sni_gate is not None:
            self._sni_task = asyncio.create_task(self._sni_loop())

    async def stop(self):
        """새 접속을 막고, 열린 연결과 진행 중인 작업을 모두 닫은 뒤 **끝날 때까지 기다린다.**
        취소만 하고 기다리지 않으면 작업이 끝나기 전에 이벤트 루프가 닫혀 asyncio 가 경고를 남긴다.
        연결은 TLS 종료 인사를 기다리지 않고 바로 끊는다(abort). 종료 중이라 마지막 메시지가 잘려도 상관없고,
        접속자가 가만히 있어도 최대 5초(ssl_shutdown_timeout)를 기다리게 되는 것을 피한다."""
        self._stopping = True  # 이 뒤에 처리가 시작되는 연결은 _handle 이 곧바로 끊는다
        if self._server:
            await self._stop_accepting()
            self._server.close()
        for writer in list(self._writers.values()):
            writer.transport.abort()
        # 취소한 작업이 끝나는 동안 새로 시작된 작업이 있을 수 있어 더 남지 않을 때까지 되풀이한다.
        for _ in range(20):  # 상한을 둬서 취소를 무시하는 작업이 있어도 영원히 돌지 않게 한다
            pending = [t for t in [self._ticker, self._sni_task, *self._handlers, *self._tasks] if t is not None and not t.done()]
            if not pending:
                break
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await asyncio.sleep(0)  # 이미 접속은 받았지만 아직 시작하지 못한 핸들러가 시작할 기회를 준다
        if self._server:
            try:
                await asyncio.wait_for(self._server.wait_closed(), 10.0)
            except asyncio.TimeoutError:
                self._log("[WARNING] 종료 대기 시간 초과 (일부 연결이 아직 닫히지 않음)")

    async def _stop_accepting(self):
        """Server.close() 에 앞서 새 접속 수락을 멈추고, 이미 받은 연결이 transport 를 만들 시간을 준다.

        asyncio 는 접속을 받으면(accept) transport 를 만드는 작업(_accept_connection2)을 예약한다. 그 작업이 돌기 전에
        Server.close() 가 먼저 실행되면 transport 를 서버에 붙이는 단계(_attach)의 단언문이 실패하고, 그 연결의 소켓과
        반쯤 만든 transport 가 닫히지 않은 채 남는다. (서버를 멈출 때 간헐적으로 'unclosed transport' 경고와
        'NoneType' object is not iterable 이 나던 원인. tracemalloc 으로 확인했다.)
        그래서 수락을 먼저 멈춘 뒤, 예약된 작업들이 한 바퀴씩 돌도록 양보하고 나서 닫는다.
        """
        loop = asyncio.get_running_loop()
        for sock in self._server.sockets:
            try:
                loop.remove_reader(sock.fileno())  # 리스닝 소켓의 수락 콜백을 뺀다
            except (NotImplementedError, ValueError, OSError):
                pass  # Windows(Proactor)는 수락 방식이 달라 지원하지 않는다. 그 경우엔 아래 양보만 한다.
        for _ in range(3):
            await asyncio.sleep(0)

    # ---- 연결 하나 -----------------------------------------------------------------

    async def _handle(self, reader, writer):
        if self._stopping:  # stop() 이 시작된 뒤에 처리가 시작된 연결: 받지 않고 바로 끊는다
            writer.transport.abort()
            return
        conn_id = self._next_conn_id
        self._next_conn_id += 1
        peer = writer.get_extra_info("peername")
        addr = peer[0] if peer else "?"
        self._writers[conn_id] = writer
        self._addrs[conn_id] = addr
        task = asyncio.current_task()
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)
        self._log(f"[CONNECTED] #{conn_id} {addr}")
        try:
            self._perform(self.hub.connect(conn_id, addr, self._clock()))
            while conn_id not in self._closing:
                header = await reader.readexactly(wire.HEADER_SIZE)
                try:
                    length = wire.parse_header(header, self.cfg.max_frame)
                    body = await reader.readexactly(length)
                    msg = wire.decode_body(body)
                except wire.FrameError as e:
                    self._perform(self.hub.protocol_error(conn_id, e.code))
                    break
                self._perform(self.hub.on_message(conn_id, msg, self._clock()))
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass  # 상대가 끊었거나 우리가 닫았다
        except asyncio.CancelledError:
            raise
        except Exception:
            self._log(f"[INTERNAL ERROR] #{conn_id} {addr}\n{traceback.format_exc()}")
        finally:
            self._perform(self.hub.disconnect(conn_id))  # 방에 있었다면 남은 사람에게 알린다
            self._writers.pop(conn_id, None)
            self._closing.discard(conn_id)
            self._log(f"[DISCONNECTED] #{conn_id} {self._addrs.pop(conn_id, '?')}")
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass  # 이미 끊어진 연결을 닫다가 나는 오류는 무시한다 (CancelledError 는 Exception 이 아니라서 그대로 전파된다)

    # ---- Hub 가 돌려준 일을 실제로 한다 ---------------------------------------------------

    def _perform(self, actions):
        for action in actions:
            if isinstance(action, hubmod.Send):
                self._send(action.conn_id, action.msg)
            elif isinstance(action, hubmod.Close):
                self._close(action.conn_id)
            elif isinstance(action, hubmod.LoginJob):
                self._spawn(self._run_login(action))
            elif isinstance(action, hubmod.UploadJob):
                self._spawn(self._run_upload(action))
            elif isinstance(action, hubmod.DeleteModelJob):
                self._spawn(self._run_delete(action))
            elif isinstance(action, hubmod.ReadModelJob):
                self._spawn(self._run_read_model(action))
            elif isinstance(action, hubmod.RecordJob):
                self._spawn(self._run_record(action))
            elif isinstance(action, hubmod.MatchJob):
                self._spawn(self._run_match(action))

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _send(self, conn_id, msg):
        writer = self._writers.get(conn_id)
        if writer is None or conn_id in self._closing:
            return
        if msg.get("type") in ("error", "kicked"):
            self._log(f"[{msg['type'].upper()}] #{conn_id} {self._addrs.get(conn_id, '?')} {msg.get('code') or msg.get('reason')}")
        try:
            writer.write(wire.encode(msg, self.cfg.max_frame))
            if writer.transport.get_write_buffer_size() > WRITE_BUFFER_LIMIT:
                self._log(f"[CLOSE] #{conn_id} 보낼 데이터가 너무 쌓임(상대가 읽지 않음)")
                self._close(conn_id)
        except (OSError, RuntimeError):
            self._close(conn_id)

    def _close(self, conn_id):
        self._closing.add(conn_id)
        writer = self._writers.get(conn_id)
        if writer is not None:
            try:
                writer.close()  # 이미 쓴 데이터를 내보낸 뒤 닫는다
            except OSError:
                pass

    async def _run_login(self, job):
        try:
            result = await asyncio.to_thread(
                self.store.login_or_register, job.user_id, job.password, self._wall(), job.allow_create)
        except Exception:
            self._log(f"[INTERNAL ERROR] 로그인 처리 중 예외\n{traceback.format_exc()}")
            result = accounts.AuthResult(False, False, None, "internal_error")
        if result.ok:
            self._log(f"[LOGIN] {job.user_id}{' (새 계정)' if result.created else ''} {job.addr}")
        else:
            self._log(f"[LOGIN FAILED] {job.user_id} {job.addr} {result.code}")  # 비밀번호는 로그에 남기지 않는다
        self._perform(self.hub.finish_login(job, result, self._clock()))

    # ---- 대표 모델과 경기 (워커 호출, 디스크) ---------------------------------------------------
    # 어떤 일이 터져도 Hub 에는 반드시 결과를 알려 준다. 안 그러면 업로드 자리/진행 중 경기가 영영 남는다.

    async def _run_upload(self, job):
        try:
            outcome = await self._upload_outcome(job)
        except Exception:
            self._log(f"[INTERNAL ERROR] 모델 업로드 처리 중 예외\n{traceback.format_exc()}")
            outcome = {"kind": "failed", "code": "internal_error", "message": "서버 내부 오류"}
        what = outcome["kind"] + (f" {outcome['error']['source']}/{outcome['error']['code']}" if outcome["kind"] == "rejected" else "") \
            + (f" {outcome['code']}" if outcome["kind"] == "failed" else "")
        self._log(f"[UPLOAD] {job.user} 칸{job.slot} {len(job.blob):,}바이트 -> {what}")
        self._perform(self.hub.finish_upload(job, outcome, self._clock()))

    async def _upload_outcome(self, job):
        if self.worker is None:
            return {"kind": "unavailable", "message": "경기 워커가 설정되지 않았습니다."}
        try:
            reply = await self.worker.validate_bundle(job.blob, sim="race")
        except worker_client.WorkerUnavailable as e:
            return {"kind": "unavailable", "message": e.message or "경기 워커에 연결할 수 없습니다."}
        except worker_client.WorkerError as e:
            return {"kind": "failed", "code": e.code, "message": e.message}
        if not reply.get("ok"):
            err = reply.get("error") or {}
            if err.get("source") in ("bundle", "runner"):  # 번들이 규칙에 어긋남 (사용자가 고칠 수 있다)
                return {"kind": "rejected", "error": {"source": err["source"], "code": str(err.get("code")), "message": str(err.get("message", ""))}}
            return {"kind": "failed", "code": str(err.get("code", "worker_failed")), "message": str(err.get("message", ""))}  # 워커의 사정(밀림, 시간 초과 등)
        report = reply["report"]
        replaced = await asyncio.to_thread(self.models.put, job.user, job.slot, job.blob, report, self._wall())
        return {"kind": "stored", "info": self.models.info(job.user, job.slot), "replaced": replaced}

    async def _run_delete(self, job):
        try:
            existed = await asyncio.to_thread(self.models.delete, job.user, job.slot)
            self._log(f"[MODEL DELETED] {job.user} 칸{job.slot} existed={existed}")
        except Exception:
            self._log(f"[INTERNAL ERROR] 모델 삭제 중 예외\n{traceback.format_exc()}")
            existed = None
        self._perform(self.hub.finish_delete(job, existed, self._clock()))

    async def _run_read_model(self, job):
        try:
            result = await asyncio.to_thread(self.models.read_chunk, job.user, job.slot, job.offset, job.length)
            if job.offset == 0 and result:
                self._log(f"[MODEL GET] {job.user} 칸{job.slot} {result[0]:,}바이트")  # 처음 구간만 적는다(구간마다 적으면 로그가 넘친다)
        except Exception:
            self._log(f"[INTERNAL ERROR] 모델 읽기 중 예외\n{traceback.format_exc()}")
            result = False
        self._perform(self.hub.finish_model_read(job, result, self._clock()))

    async def _run_record(self, job):
        try:
            result = await asyncio.to_thread(self.records.submit, job.user, job.record, self._wall())
            rec = job.record
            what = f"완주 {rec['time']:g}초" if rec["finished"] else f"미완주 {rec['distance']:g}m"
            self._log(f"[RECORD] {job.user} {rec['weather']} {what} -> {'새 기록' if result['improved'] else '그대로'} {result['rank']}위/{result['total']}명")
        except Exception:
            self._log(f"[INTERNAL ERROR] 기록 저장 중 예외\n{traceback.format_exc()}")
            result = False
        self._perform(self.hub.finish_record(job, result, self._clock()))

    async def _run_match(self, job):
        try:
            outcome = await self._match_outcome(job)
        except Exception:
            self._log(f"[INTERNAL ERROR] 경기 처리 중 예외\n{traceback.format_exc()}")
            outcome = {"ok": False, "code": "internal_error", "message": "서버 내부 오류"}
        if outcome["ok"]:
            try:  # 로그를 만들다 예외가 나서 Hub 에 결과를 못 알리는 일이 없도록
                names = [u["name"] for u in outcome["summary"]["units"]]
                detail = f"유닛 {len(names)}개 -> 순위 {[names[lane] for lane in outcome['summary']['ranking']]}"
            except (KeyError, TypeError, IndexError):
                detail = "(결과 요약의 모양이 예상과 다름)"
            self._log(f"[MATCH] {job.match_id} 방 {job.room} {detail} 리플레이 {len(outcome['replay']):,}바이트")
        else:
            self._log(f"[MATCH FAILED] {job.match_id} 방 {job.room} {outcome['code']}: {outcome['message']}")
        self._perform(self.hub.finish_match(job, outcome, self._clock()))

    async def _match_outcome(self, job):
        def fail(code, message):
            return {"ok": False, "code": code, "message": message}

        if self.worker is None:
            return fail("worker_unavailable", "경기 워커가 설정되지 않았습니다.")
        units, total = [], 0
        for user, slot in job.entries:  # 순서가 라인 번호다
            blob = await asyncio.to_thread(self.models.get_blob, user, slot)
            if blob is None:
                return fail("model_missing", f"{user} 님의 {slot}번 칸 대표 모델이 없습니다.")
            total += len(blob)
            if total > self.cfg.max_match_bundle_bytes:  # 방 시작 뒤에 누가 더 큰 모델을 올린 경우
                return fail("models_too_large", "출전 모델의 크기 합이 한도를 넘었습니다.")
            units.append({"user": user, "slot": slot, "bundle": blob})
        try:
            reply, replay = await self.worker.run_match(job.spec, units)
        except worker_client.WorkerUnavailable as e:
            return fail("worker_unavailable", e.message or "경기 워커에 연결할 수 없습니다.")
        except worker_client.WorkerError as e:
            return fail("worker_failed", f"{e.code}: {e.message}")
        finally:
            del units  # 모델 바이트를 오래 들고 있지 않는다 (경기 하나에 최대 32MiB)
        if not reply.get("ok"):
            err = reply.get("error") or {}
            return fail(str(err.get("code", "worker_failed")), str(err.get("message", "")))
        if replay is None:
            return fail("worker_failed", "워커가 리플레이를 보내지 않았습니다.")
        return {"ok": True, "summary": reply, "replay": replay, "wall": self._wall()}

    async def _tick_loop(self):
        while True:
            await asyncio.sleep(self._tick_interval)
            self._perform(self.hub.tick(self._clock()))

    async def _sni_loop(self):
        """접속 이름(SNI)의 종류별 접속 수를 분당 한 줄로 남긴다. 인증서 교체 단계를 올릴지 정할 근거다(docs/PROTOCOL.md "접속 이름").
        연결마다 남기지 않는다: 인터넷 스캔이 많아도 로그가 불어나지 않는다. 주소는 적지 않는다."""
        while True:
            await asyncio.sleep(self._sni_log_interval)
            self.log_sni()

    def log_sni(self):
        counts = self._sni_gate.take_counts()
        if any(counts.values()):
            spare = f", 예비 이름 {counts['spare']}" if self._sni_gate.has_spare else ""    # 예비 인증서가 있을 때만(없으면 줄 모양이 그대로다)
            self._log(f"[SNI] 이름 없음 {counts['none']}, 옛 이름 {counts['old']}, 새 이름 {counts['new']}{spare}, 모르는 이름 {counts['unknown']} (단계 {self._sni_gate.phase})")


# ---- 실행 ---------------------------------------------------------------------------

def resolve_host(host, no_tls):
    """--host 기본값을 정하고, TLS 없이 바깥에 열려는 시도를 막는다. 문제가 있으면 ValueError."""
    if host is None:
        return "127.0.0.1" if no_tls else "0.0.0.0"
    if no_tls:
        try:
            loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError(f"--no-tls 는 같은 PC 안에서 시험할 때만 쓸 수 있어서 127.0.0.1, ::1, localhost 에만 열 수 있습니다. (받은 값: {host})")
    return host


def _sni_phase(text):
    """--sni-phase 의 값. off 는 소문자, A/B/C/R 은 대소문자를 가리지 않는다."""
    value = text if text == "off" else text.upper()
    if value not in tlsutil.SNI_PHASES:
        raise argparse.ArgumentTypeError(f"{', '.join(tlsutil.SNI_PHASES)} 중 하나여야 합니다. (받은 값: {text})")
    return value


def parse_args(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    p = argparse.ArgumentParser(description="머신무스메 서버 (TCP + TLS). 프로토콜은 docs/PROTOCOL.md")
    p.add_argument("--host", default=None, help="듣는 주소 (기본 0.0.0.0, --no-tls 이면 127.0.0.1)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"TCP 포트 (기본 {DEFAULT_PORT})")
    p.add_argument("--data-dir", default=os.path.join(here, "data"), help="계정 DB, 대표 모델 DB, TLS 인증서를 두는 곳 (기본 server/data)")
    p.add_argument("--update-dir", default=None,
                   help="클라이언트 업데이트 묶음이 있는 릴리스 폴더(<폴더>/update/manifest.json 과 manifest.sig, 목록의 파일들). 없으면 업데이트를 제공하지 않는다")
    p.add_argument("--worker-socket", default=DEFAULT_WORKER_SOCKET,
                   help=f"경기 워커의 Unix 소켓 (기본 {DEFAULT_WORKER_SOCKET}). 없으면 모델 검증과 경기가 worker_unavailable 로 실패한다")
    p.add_argument("--open-register", action="store_true",
                   help="새 계정 가입을 연다. 기본은 닫힘(이미 있는 계정만 로그인): 주소를 아는 아무나 계정을 만들고 모델을 올리지 못하게. 가입을 받을 때만 켠다")
    p.add_argument("--no-tls", action="store_true", help="TLS 없이 실행. 같은 PC 안에서 개발/시험할 때만 (비밀번호가 평문으로 오감)")
    p.add_argument("--tls-next-dir", default=None,
                   help="새 인증서를 두는 폴더(옛 인증서와 함께 들고 접속 이름으로 골라 준다). 없으면 새 인증서를 만든다. 지문은 로그에 적지 않고 이 폴더의 fingerprint.txt 에만 둔다")
    p.add_argument("--sni-phase", type=_sni_phase, default="off", metavar="{off,A,B,C,R}",
                   help="접속 이름(SNI) 단계. off: 지금과 같음(기본, 이름을 세기만 한다), A: 새 이름에는 새 인증서, B: 이름 없는 접속을 닫음, C: 옛 이름도 닫음, "
                        "R: 회전(새 이름과 예비 이름 둘 다에 예비 인증서). A~C 는 --tls-next-dir, R 은 --tls-next-dir 과 --tls-spare-dir 이 있어야 한다")
    p.add_argument("--tls-spare-dir", default=None,
                   help="예비 인증서(cert 와 key)가 있는 폴더. 서버는 이것을 만들지 않는다(사용자 PC 에서 만들어 갈아야 할 때 올린다). --tls-next-dir 과 함께 쓴다. 지문은 로그에 적지 않는다")
    p.add_argument("--min-tls", choices=sorted(tlsutil.MIN_TLS), default=tlsutil.DEFAULT_MIN_TLS,
                   help="최소 TLS 버전(기본 1.3: 1.2 로 내리는 공격을 막는다. 클라이언트와 런처는 1.3 만 쓴다). 옛 프로그램 때문에 필요할 때만 1.2")
    args = p.parse_args(argv)
    if args.no_tls and (args.tls_next_dir or args.tls_spare_dir or args.sni_phase != "off" or args.min_tls != tlsutil.DEFAULT_MIN_TLS):
        p.error("--tls-next-dir, --tls-spare-dir, --sni-phase, --min-tls 는 TLS 를 쓸 때만 의미가 있습니다 (--no-tls 와 함께 쓸 수 없습니다).")
    if args.sni_phase != "off" and not args.tls_next_dir:
        p.error(f"--sni-phase {args.sni_phase} 는 새 인증서 폴더(--tls-next-dir)가 있어야 합니다.")
    if args.sni_phase == "R" and not args.tls_spare_dir:
        p.error("--sni-phase R 은 예비 인증서 폴더(--tls-spare-dir)가 있어야 합니다.")
    if args.tls_spare_dir and not args.tls_next_dir:
        p.error("--tls-spare-dir 은 --tls-next-dir 과 함께 써야 합니다.")
    return args


def install_stop_handlers(loop, stop):
    """SIGINT(Ctrl+C)와 SIGTERM 을 받으면 stop 을 세워 서버가 깨끗이 끝나게 한다.

    Windows 의 asyncio 는 loop.add_signal_handler 를 지원하지 않아(NotImplementedError) signal.signal 로 대신한다.
    그 핸들러는 이벤트 루프 밖에서 불릴 수 있으므로 call_soon_threadsafe 로 stop 을 세운다."""
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            signal.signal(sig, lambda signum, frame: loop.call_soon_threadsafe(stop.set))


async def run(args, host):
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    # 시작 로그를 찍기 전에 준비한다. 그 뒤에 오는 종료 신호(예: 서비스 관리자의 즉시 중지)를 놓치면 기본 동작으로 죽어 버린다.
    install_stop_handlers(loop, stop)

    existed = os.path.isdir(args.data_dir)
    os.makedirs(args.data_dir, mode=0o700, exist_ok=True)
    if not existed:
        os.chmod(args.data_dir, 0o700)  # 우리가 만든 폴더만 권한을 조인다. 이미 있던 폴더의 권한은 건드리지 않는다.
    elif os.name != "nt" and os.stat(args.data_dir).st_mode & 0o077:  # Windows 는 POSIX 권한 비트가 의미 없다
        log(f"[WARNING] {args.data_dir} 를 다른 사용자도 읽을 수 있습니다. 계정 DB와 TLS 개인키가 들어가므로 chmod 700 을 권합니다.")
    store = accounts.AccountStore(os.path.join(args.data_dir, "accounts.sqlite3"))
    models = modelsmod.ModelStore(os.path.join(args.data_dir, "models.sqlite3"))
    records = recordsmod.RecordStore(os.path.join(args.data_dir, "records.sqlite3"))
    worker = worker_client.WorkerClient(args.worker_socket)
    ssl_ctx = sni_gate = None
    if args.no_tls:
        log("[WARNING] TLS 없이 실행합니다. 비밀번호가 평문으로 오갑니다. 같은 PC 안에서 시험할 때만 쓰세요.")
    else:
        ssl_ctx, sni_gate, fingerprint, next_fingerprint, next_created = tlsutil.build_server_tls(
            os.path.join(args.data_dir, "tls"), args.tls_next_dir, args.sni_phase, args.tls_spare_dir, args.min_tls)
        log(f"[TLS] 인증서 지문(SHA-256): {fingerprint}")
        log(f"[TLS] 클라이언트에 이 지문을 알려 주세요. (파일: {os.path.join(args.data_dir, 'tls', tlsutil.FINGERPRINT_NAME)})")
        if next_fingerprint is not None:  # 새 지문은 로그에 적지 않는다: 저장소 밖에서 사용자에게만 직접 전달한다
            log(f"[TLS] 새 인증서{'를 만들었습니다' if next_created else '를 읽었습니다'}. 지문은 로그에 적지 않습니다. (파일: {os.path.join(args.tls_next_dir, tlsutil.FINGERPRINT_NAME)})")
        if sni_gate.has_spare:    # 예비 지문도 로그에 적지 않는다
            log(f"[TLS] 예비 인증서를 읽었습니다. 지문은 로그에 적지 않습니다. (폴더: {args.tls_spare_dir})")
        log(f"[TLS] 최소 버전 TLS {args.min_tls}" + (" (1.2 로 내리는 접속은 거절합니다)" if args.min_tls == "1.3" else " (경고: 1.2 접속도 받습니다. 기본은 1.3)"))
        sys.unraisablehook = sni_gate.filter_unraisable(sys.unraisablehook)   # ASCII 가 아닌 접속 이름이 로그를 어지럽히지 않게
        log(f"[TLS] 접속 이름(SNI) 단계 {args.sni_phase}: " + {"off": "문 없음, 이름을 세기만 합니다", "A": "새 이름에는 새 인증서, 나머지는 옛 인증서 (이름 없는 접속도 받음)",
                                                         "B": "이름 없는 접속을 닫습니다", "C": "옛 이름도 닫습니다 (새 이름만 받음)",
                                                         "R": "회전: 새 이름과 예비 이름 둘 다에 예비 인증서를 냅니다"}[args.sni_phase])
    update_store = code_store = None
    if args.update_dir:
        try:
            update_store = updatesmod.UpdateStore.load(os.path.join(args.update_dir, "update"), args.update_dir)
        except updatesmod.UpdateError as e:  # 업데이트 묶음이 깨졌어도 서버는 뜬다 (업데이트 제공만 끈다)
            log(f"[WARNING] 업데이트 파일을 읽지 못해 제공하지 않습니다: {e}")
        if update_store is None:
            log(f"[UPDATE] 제공하지 않음 ({args.update_dir}/update 에 서명된 매니페스트가 없다)")
        else:
            info = update_store.info()
            log(f"[UPDATE] 제공: {info['version']} ({info['files']}개 파일, {info['total_size']:,}바이트)")
        code_dir = os.path.join(args.update_dir, "update-code")  # 런처 자신의 코드(채널 code). 파일은 이 폴더의 files/ 아래에 있다
        try:
            code_store = updatesmod.UpdateStore.load(code_dir, os.path.join(code_dir, "files"), product=updatesmod.CODE_PRODUCT)
        except updatesmod.UpdateError as e:
            log(f"[WARNING] 런처 코드 업데이트 파일을 읽지 못해 제공하지 않습니다: {e}")
        if code_store is not None:
            info = code_store.info()
            log(f"[UPDATE] 런처 코드 제공: {info['version']} ({info['files']}개 파일, {info['total_size']:,}바이트)")
    log("[REGISTER] 새 계정 가입: " + ("열림 (--open-register)" if args.open_register else "닫힘 (이미 있는 계정만 로그인합니다. 열려면 --open-register)"))
    server = Server(store, hubmod.Config(allow_register=args.open_register), ssl_context=ssl_ctx, host=host, port=args.port, models=models, worker=worker, updates=update_store, code_updates=code_store, records=records, sni_gate=sni_gate)
    try:
        await server.start()
        log(f"[SERVER STARTED] tcp {server.host}:{server.port} tls={'off' if args.no_tls else 'on'} 계정 {store.count()}개 대표 모델 {models.count()}개 훈련 기록 {records.count()}개")
        try:  # 워커가 없어도 서버는 뜬다 (그동안 모델 검증과 경기만 실패한다). 시작할 때 한 번 확인해서 로그에 남긴다.
            await worker.ping(timeout=3.0)
            log(f"[WORKER] 연결 확인: {args.worker_socket}")
        except Exception as e:
            log(f"[WARNING] 경기 워커에 닿지 못했습니다 ({args.worker_socket}): {e}. 워커가 켜질 때까지 모델 업로드와 경기가 실패합니다.")
        await stop.wait()
        log("[SERVER STOPPING]")
    finally:
        # 어떤 이유로 끝나든(종료 신호, 시작 실패, 취소) 같은 순서로 정리한다.
        await server.stop()
        await loop.shutdown_default_executor()  # 진행 중이던 로그인 해시 계산, 모델 저장이 끝난 뒤에 DB 를 닫는다
        store.close()
        models.close()
        records.close()


def _describe(e):
    """시작 실패 메시지. 메시지가 빈 예외(NotImplementedError 등)도 원인을 알 수 있게 예외 이름을 붙인다."""
    text = str(e)
    if type(e) in (ValueError, RuntimeError) and text:  # 우리가 직접 쓴 설정/환경 오류 메시지는 그대로
        return text
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        host = resolve_host(args.host, args.no_tls)
        asyncio.run(run(args, host))
    except KeyboardInterrupt:
        pass  # Ctrl+C: run() 의 finally 가 이미 깨끗이 정리하고 나온 것이다
    except (ValueError, RuntimeError, OSError) as e:
        print(f"시작할 수 없습니다: {_describe(e)}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
