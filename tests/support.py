"""통합 테스트 도구: 실제 TCP(+TLS)로 서버를 띄우는 RunningServer 와, 프로토콜을 그대로 구현한 참고용 클라이언트 RefClient.

RefClient 는 docs/PROTOCOL.md 를 코드로 옮긴 것이다. 클라이언트를 구현할 때 참고해도 된다.
(표준 라이브러리만 쓴다: socket, ssl, struct, json, hashlib, base64)
"""
import asyncio
import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import sys
import tempfile
import threading

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트 (common 패키지)
SERVER_DIR = os.path.join(ROOT_DIR, "server")
for _p in (SERVER_DIR, ROOT_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import accounts  # noqa: E402
import hub as hubmod  # noqa: E402
import machine_server  # noqa: E402
import models as modelsmod  # noqa: E402
import records as recordsmod  # noqa: E402
import tlsutil  # noqa: E402
import worker_client  # noqa: E402
import wproto  # noqa: E402
from common import wire  # noqa: E402


class PinMismatch(Exception):
    """서버가 내민 인증서의 지문이 알고 있던 지문과 다르다. 중간자 공격이거나 서버 인증서가 바뀐 것이다."""


class RefClient:
    """프로토콜 참고 구현. TLS 이면 접속 직후 서버 인증서의 SHA-256 지문을 확인한다(지문 고정)."""

    def __init__(self, port, fingerprint=None, tls=True, host="127.0.0.1", timeout=5.0):
        self.host, self.port, self.fingerprint, self.tls, self.timeout = host, port, fingerprint, tls, timeout
        self.sock = None

    def connect(self):
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if not self.tls:
            self.sock = raw
            return self
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = False       # 주소로 확인하지 않는다. 대신 아래에서 지문을 확인한다.
        ctx.verify_mode = ssl.CERT_NONE  # 자체 서명 인증서라 CA 검증은 불가능하다.
        try:
            sock = ctx.wrap_socket(raw)
        except Exception:
            raw.close()
            raise
        der = sock.getpeercert(binary_form=True)
        if hashlib.sha256(der).hexdigest() != (self.fingerprint or "").lower():
            sock.close()
            raise PinMismatch("서버 인증서 지문이 다릅니다")
        self.sock = sock
        return self

    # ---- 보내기 ----
    def send(self, msg):
        self.sock.sendall(wire.encode(msg))

    def send_raw(self, data):
        self.sock.sendall(data)

    # ---- 받기 ----
    def _read_exact(self, n):
        buf = b""
        while len(buf) < n:
            try:
                chunk = self.sock.recv(n - len(buf))
            except (ConnectionResetError, ssl.SSLEOFError, ssl.SSLZeroReturnError):
                chunk = b""
            if not chunk:
                raise EOFError("연결이 닫힘")
            buf += chunk
        return buf

    def recv(self, timeout=None):
        """메시지 하나. 연결이 닫혔으면 EOFError, 시간이 지나면 socket.timeout."""
        self.sock.settimeout(self.timeout if timeout is None else timeout)
        length = struct.unpack(">I", self._read_exact(4))[0]
        return json.loads(self._read_exact(length).decode("utf-8"))

    def recv_all_until_eof(self, timeout=None):
        """연결이 닫힐 때까지 온 메시지를 모두 모은다."""
        out = []
        while True:
            try:
                out.append(self.recv(timeout))
            except EOFError:
                return out

    def is_closed(self, timeout=1.0):
        """상대가 연결을 닫았는가 (남은 메시지는 버린다)."""
        try:
            while True:
                self.recv(timeout)
        except EOFError:
            return True
        except socket.timeout:
            return False

    def login(self, user, password, **extra):
        msg = {"type": "login", "v": wire.PROTOCOL_VERSION, "id": user, "password": password}
        msg.update(extra)
        self.send(msg)
        return self.recv()

    # ---- 요청/응답 맞추기 (rid) 와 서버가 먼저 보낸 알림 ----
    # 응답에는 요청의 rid 가 붙고, 서버가 먼저 보내는 알림(room_state 밀어주기, match_started, match_result...)에는 rid 가 없다.
    # request() 는 같은 rid 의 응답이 올 때까지 읽으면서 그 사이에 온 다른 메시지를 self.inbox 에 쌓아 둔다.

    @property
    def inbox(self):
        if not hasattr(self, "_inbox"):
            self._inbox, self._rid = [], 0
        return self._inbox

    def request(self, msg, timeout=None):
        _ = self.inbox
        self._rid += 1
        rid = self._rid
        self.send({**msg, "rid": rid})
        while True:
            reply = self.recv(timeout)
            if reply.get("rid") == rid:
                return reply
            self._inbox.append(reply)

    def wait_for(self, mtype, timeout=10.0):
        """mtype 인 메시지를 기다린다(이미 받아 둔 것이 있으면 그것). 그 전에 온 다른 메시지는 inbox 에 남는다."""
        for i, m in enumerate(self.inbox):
            if m.get("type") == mtype:
                return self._inbox.pop(i)
        while True:
            m = self.recv(timeout)
            if m.get("type") == mtype:
                return m
            self._inbox.append(m)

    def upload_model(self, blob, slot=1, chunk_size=None, corrupt_hash=False):
        """대표 모델 업로드(docs/PROTOCOL.md "대표 모델"). slot 은 칸 1~3. 마지막 응답(model_stored / model_rejected / error)을 돌려준다."""
        digest = hashlib.sha256(blob).hexdigest()
        if corrupt_hash:
            digest = ("0" if digest[0] != "0" else "1") + digest[1:]
        ready = self.request({"type": "model_upload_begin", "slot": slot, "size": len(blob), "sha256": digest})
        if ready["type"] != "model_upload_ready":
            return ready
        step = chunk_size or ready["chunk_size"]
        for seq, off in enumerate(range(0, len(blob), step)):
            self.send({"type": "model_upload_chunk", "seq": seq, "data": base64.b64encode(blob[off:off + step]).decode("ascii")})
        return self.request({"type": "model_upload_end"}, timeout=60.0)

    def download_replay(self, match_id):
        """리플레이를 구간으로 받아 이어 붙이고 SHA-256 을 확인한다. 실패하면 서버의 에러 메시지(dict)를 돌려준다."""
        data, offset, digest = b"", 0, None
        while True:
            m = self.request({"type": "replay_get", "match_id": match_id, "offset": offset})
            if m["type"] != "replay_chunk":
                return m
            if offset == 0:
                digest = m["sha256"]
            chunk = base64.b64decode(m["data"], validate=True)
            data += chunk
            offset += len(chunk)
            if m["eof"]:
                break
        assert len(data) == m["total"], "받은 길이가 total 과 다름"
        assert hashlib.sha256(data).hexdigest() == digest, "리플레이의 SHA-256 이 다름"
        return data

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass


class RunningServer:
    """machine_server.Server 를 별도 스레드의 이벤트 루프에서 실제 소켓으로 띄운다. 포트는 운영체제가 정한다."""

    def __init__(self, config=None, tls=True, tick_interval=0.05, data_dir=None, lobby=False, worker_socket=None, updates=None, code_updates=None,
                 sni_phase="off", next_tls=False, sni_log_interval=60.0, spare_tls=False, min_tls="1.2"):
        """lobby=True 면 대표 모델 저장소를 붙여 로비 기능(업로드, 방, 경기)을 켠다. worker_socket 은 경기 워커의 Unix 소켓(없으면
        모델 검증과 경기는 worker_unavailable 로 실패한다). TLS 는 운영과 같게 접속 이름 문(tlsutil.SniGate)을 단다: sni_phase 는 off/A/B/C/R,
        next_tls=True 면 새 인증서를 <data_dir>/tls-next 에 만들어 옛것과 함께 든다(A~C 는 next_tls 가 필요하다). spare_tls=True 면 예비 인증서를 <data_dir>/tls-spare 에 **시험이 만들어 두고**
        서버가 읽게 한다(운영에서는 서버가 만들지 않고 사용자 PC 에서 올린다. R 은 next_tls 와 spare_tls 가 필요하다). min_tls 는 서버의 최소 TLS 버전("1.2", "1.3")."""
        self.config = config or hubmod.Config()
        self.tls = tls
        self.tick_interval = tick_interval
        self._given_dir = data_dir
        self.lobby = lobby or worker_socket is not None
        self.worker_socket = worker_socket
        self.updates = updates   # updates.UpdateStore (클라이언트 업데이트 제공)
        self.code_updates = code_updates   # updates.UpdateStore (런처 코드 업데이트 제공, 채널 code)
        self.models = None
        self.records = None   # 훈련 랭킹 기록 저장소 (lobby=True 일 때)
        self.logs = []
        self.fingerprint = None
        self.sni_phase, self.next_tls, self.sni_log_interval = sni_phase, next_tls, sni_log_interval
        self.spare_tls, self.min_tls = spare_tls, min_tls
        self.gate = None
        self.next_fingerprint = None   # 새 인증서의 지문 (next_tls 일 때)
        self.spare_fingerprint = None  # 예비 인증서의 지문 (spare_tls 일 때)

    def start(self):
        self._tmp = None
        if self._given_dir is None:
            self._tmp = tempfile.TemporaryDirectory()
            self.data_dir = self._tmp.name
        else:
            self.data_dir = self._given_dir
        self.store = accounts.AccountStore(os.path.join(self.data_dir, "accounts.sqlite3"))
        if self.lobby:
            self.models = modelsmod.ModelStore(os.path.join(self.data_dir, "models.sqlite3"))
            self.records = recordsmod.RecordStore(os.path.join(self.data_dir, "records.sqlite3"))
        worker = worker_client.WorkerClient(self.worker_socket, connect_timeout=1.0) if self.worker_socket else None
        ctx = None
        if self.tls:
            next_dir = os.path.join(self.data_dir, "tls-next") if self.next_tls else None
            spare_dir = os.path.join(self.data_dir, "tls-spare") if self.spare_tls else None
            if spare_dir:
                self.spare_fingerprint = tlsutil.ensure_cert(spare_dir)[2]     # 시험이 예비 인증서를 만들어 둔다(서버는 만들지 않는다)
            ctx, self.gate, self.fingerprint, self.next_fingerprint, _ = tlsutil.build_server_tls(os.path.join(self.data_dir, "tls"), next_dir, self.sni_phase, spare_dir, self.min_tls)
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()
        self.server = machine_server.Server(self.store, self.config, ctx, "127.0.0.1", 0,
                                            tick_interval=self.tick_interval, logger=self.logs.append, models=self.models, worker=worker, updates=self.updates, code_updates=self.code_updates, records=self.records,
                                            sni_gate=self.gate, sni_log_interval=self.sni_log_interval)
        asyncio.run_coroutine_threadsafe(self.server.start(), self.loop).result(10)
        self.port = self.server.port
        return self

    def on_loop(self, fn):
        """이벤트 루프 스레드에서 fn() 을 실행하고 결과를 돌려준다. (Hub 는 루프 스레드에서만 만져야 해서)"""
        async def call():
            return fn()
        return asyncio.run_coroutine_threadsafe(call(), self.loop).result(10)

    def client(self, **kw):
        return RefClient(self.port, fingerprint=self.fingerprint, tls=self.tls, **kw).connect()

    def stop(self):
        async def shutdown():
            await self.server.stop()
            # asyncio.run() 이 끝날 때 하는 정리와 같다: 남은 작업을 취소하고 끝날 때까지 기다린다.
            # (그냥 loop.stop() 하면 끝나지 않은 작업이 남아 'Task was destroyed but it is pending!' 경고가 난다)
            me = asyncio.current_task()
            rest = [t for t in asyncio.all_tasks() if t is not me]
            for t in rest:
                t.cancel()
            await asyncio.gather(*rest, return_exceptions=True)
            await self.loop.shutdown_asyncgens()
            await self.loop.shutdown_default_executor()  # 진행 중인 해시 계산 스레드가 끝난 뒤에 DB 를 닫는다

        asyncio.run_coroutine_threadsafe(shutdown(), self.loop).result(30)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(10)
        self.loop.close()
        self.store.close()
        if self.models is not None:
            self.models.close()
        if self.records is not None:
            self.records.close()
        if self._tmp is not None:
            self._tmp.cleanup()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


class FakeRaceWorker:
    """진짜 워커 대신 쓰는 가짜(Unix 소켓, 별도 스레드의 이벤트 루프). 빠르고 mujoco 가 필요 없다.
    워커와 같은 통신(server/wproto.py)으로 답하고, **번들의 첫 4바이트**로 행동을 고른다:

        GOOD...  정상 (이름은 첫 4바이트 뒤 널 문자까지)     BAD!  번들 규칙 위반(source=bundle)   RUNR  실행 검사에서 걸림(source=runner)
        GEN7...  정상이고 세대 표시가 7 (GEN 뒤의 숫자)       HEVY  연산량이 등록 기준을 넘음(runner/too_heavy)
        같은 모델인지(지문)는 **첫 널 문자 뒤의 본문**으로 가른다: 이름이 달라도 본문이 같으면 같은 모델이다(진짜 sim.rules.model_fingerprint 처럼).
        BUSY     워커가 밀려 있음(queue_full)                  DROP  답하지 않고 연결을 끊음        SLOW  slow_seconds 만큼 늦게 정상 응답
        BOOM     (경기에서) match_timeout                       BADR  (경기에서) bad_request

    경기 결과는 항상 같은 모양이다: 마지막 라인이 1등, 리플레이는 replay_size 바이트(결정적). 라인은 사람의 모델(요청 순서)이 먼저, 방 옵션의 봇이
    그 뒤다. 라인 이름은 진짜 sim.rules 와 같다: 사람은 아이디(한 사람이 둘 이상 내면 아이디#칸), 봇은 봇 id.
    requests 에 (헤더, blob 목록) 을 쌓는다.
    """

    def __init__(self, replay_size=100_000, slow_seconds=30.0):
        self.replay_size = replay_size
        self.slow_seconds = slow_seconds
        self.requests = []
        self._tmp = tempfile.TemporaryDirectory(prefix="mmfake-")
        self.path = os.path.join(self._tmp.name, "w.sock")
        self._handlers = set()

    def start(self):
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()

        async def listen():
            self._server = await asyncio.start_unix_server(self._serve, path=self.path)
        asyncio.run_coroutine_threadsafe(listen(), self.loop).result(10)
        return self

    def stop(self):
        async def shutdown():
            self._server.close()
            for task in list(self._handlers):
                task.cancel()
            await asyncio.gather(*self._handlers, return_exceptions=True)
            await self._server.wait_closed()
        asyncio.run_coroutine_threadsafe(shutdown(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(10)
        self.loop.close()
        self._tmp.cleanup()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def replay_for(self, seed):
        return b"MMRP" + seed.to_bytes(4, "big") + bytes(i % 251 for i in range(self.replay_size - 8))

    async def _serve(self, reader, writer):
        task = asyncio.current_task()
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)
        try:
            msg = await wproto.read_message(reader)
            if msg is None:
                return
            self.requests.append(msg)
            reply = await self._answer(*msg)
            if reply is not None:
                writer.write(wproto.encode(*reply))
                await writer.drain()
        except (wproto.ProtocolError, ConnectionError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    @staticmethod
    def _error(code, message="가짜 워커의 오류", **extra):
        return {"type": "result", "ok": False, "error": {"code": code, "message": message, **extra}}, []

    async def _answer(self, header, blobs):
        kind = header.get("type")
        if kind == "ping":
            return {"type": "pong"}, []
        if kind == "validate_bundle":
            blob = blobs[0]
            tag = blob[:4]
            if tag == b"DROP":
                return None
            if tag == b"BUSY":
                return self._error("queue_full", "작업이 너무 밀려 있다")
            if tag == b"HEVY":
                return {"type": "result", "ok": False, "kind": "validate_bundle",
                        "error": {"source": "runner", "code": "too_heavy", "message": "스텝당 연산량 1,500,000 이 대표 모델 등록 기준 1,000,000 을 넘는다"}}, []
            if tag in (b"BAD!", b"RUNR"):
                source = "bundle" if tag == b"BAD!" else "runner"
                return {"type": "result", "ok": False, "kind": "validate_bundle",
                        "error": {"source": source, "code": "not_a_bundle" if tag == b"BAD!" else "dim_mismatch", "message": "가짜 거절"}}, []
            if tag == b"SLOW":
                await asyncio.sleep(self.slow_seconds)
            name = blob[4:].split(b"\0")[0].decode("utf-8", "replace") or "model"
            body = blob[4:].split(b"\0", 1)[1] if b"\0" in blob[4:] else blob
            generation = int(tag[3:4]) if tag[:3] == b"GEN" and tag[3:4].isdigit() else 0
            return {"type": "result", "ok": True, "kind": "validate_bundle",
                    "report": {"name": name, "obs_dim": 38, "act_dim": 10, "steps": 200, "max_fuel_per_step": 123, "violations": 0,
                               "bundle_bytes": len(blob), "fingerprint": hashlib.sha256(body).hexdigest(), "generation": generation}}, []
        if kind == "run_match":
            spec, units = header["spec"], header["units"]
            bundles = [blobs[u["blob"]] for u in units]
            if any(b[:4] == b"BADR" for b in bundles):
                return self._error("bad_request", "가짜 워커가 거절한 설정")
            if any(b[:4] == b"DROP" for b in bundles):
                return None
            if any(b[:4] == b"BOOM" for b in bundles):
                return self._error("match_timeout", "경기 계산이 60초 안에 끝나지 않았다")
            if any(b[:4] == b"SLOW" for b in bundles):
                await asyncio.sleep(self.slow_seconds)
            options = {"kind": "private", "models_per_player": 1, "lanes": 8, "bots": [], "open": False, **spec.get("options", {})}
            per_user = {}
            for u in units:
                per_user[u["user"]] = per_user.get(u["user"], 0) + 1
            rows = [(u["user"], u.get("slot", 1), "", u["user"] if per_user[u["user"]] == 1 else f"{u['user']}#{u.get('slot', 1)}") for u in units]
            rows += [("", 0, bot, bot) for bot in options["bots"]]
            n = len(rows)
            result_units = [{"lane": i, "name": name, "distance": 10.0 * (i + 1), "finished": i == n - 1, "finish_time": 12.5 if i == n - 1 else -1.0,
                             "dq": "", "dq_message": "", "dq_time": -1.0, "violations": 0, "max_fuel": 100 + i, "user": user, "slot": slot, "bot_id": bot}
                            for i, (user, slot, bot, name) in enumerate(rows)]
            seed = spec.get("seed", 0)
            config = {"track_length": 100.0, "duration": 30.0, "weather": "clear", **spec.get("config", {})}
            return {"type": "result", "ok": True, "kind": "match", "sim": "race", "seed": seed, "config": config, "options": options,
                    "units": result_units, "ranking": list(reversed(range(n))), "time_used": 12.5, "replay_bytes": self.replay_size,
                    "wall_seconds": 0.01}, [self.replay_for(seed)]
        return self._error("unknown_type", f"가짜 워커가 모르는 요청: {kind}")
