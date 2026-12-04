"""워커 서비스 시험: 실제로 worker_main.py 를 프로세스로 띄우고 Unix 소켓으로 접속한다.
정상 경로뿐 아니라 한도(시간, 메모리, CPU), 대기열, 접속 끊김, 허용되지 않은 계정, 종료 신호, 자식의 비정상 종료를 일으켜 본다.
의존성(numpy, mujoco, wasmtime)이 있는 환경에서 돈다:

    /opt/machinemusume/worker-venv/bin/python -I -m unittest discover -s server/worker

자식 프로세스를 가짜로 바꿔(--child-script) 느린 자식, 응답 없는 자식, 메모리를 먹는 자식, 죽는 자식을 만든다.
"""
import asyncio
import os
import pwd
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_SERVER = os.path.dirname(_HERE)
for _p in (_HERE, _SERVER, os.path.dirname(_SERVER)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import jobs
    import testbundles as tb
    from sim.replay import Replay
    HAVE_DEPS, WHY = True, ""
except ImportError as e:
    HAVE_DEPS, WHY = False, f"워커 의존성이 없다: {e}"

import wproto
from worker_client import WorkerClient, WorkerError, WorkerUnavailable

needs_deps = unittest.skipUnless(HAVE_DEPS and sys.platform.startswith("linux"), WHY or "워커 서비스는 리눅스 전용이다 (Unix 소켓, /proc)")
WORKER_MAIN = os.path.join(_HERE, "worker_main.py")
JOB_CHILD = os.path.join(_HERE, "job_child.py")
SPEC = {"seed": 3, "config": {"duration": 2.0}}

# 가짜 자식: 요청을 읽고 (PIDFILE 에 자기 pid 를 적고) 행동한다. 행동은 환경변수 FAKE 로 고른다.
FAKE_CHILD = textwrap.dedent('''
    import os, sys, time
    sys.path.insert(0, {server!r})
    import wproto
    msg = wproto.read_message_file(sys.stdin.buffer)
    pidfile = os.environ.get("FAKE_PIDFILE")
    if pidfile:
        open(pidfile, "w").write(str(os.getpid()))
    mode = os.environ.get("FAKE", "ok")
    if mode == "sleep_then_ok":
        time.sleep(float(os.environ.get("FAKE_SECONDS", "1")))
    elif mode == "hang":
        time.sleep(3600)
    elif mode == "eat_memory":
        chunks = []
        while True:
            chunks.append(bytearray(50 * 1024 * 1024))   # 터치된 메모리
            time.sleep(0.05)
    elif mode == "crash":
        sys.stderr.write("터지는 중\\n")
        os._exit(3)
    elif mode == "garbage":
        sys.stdout.buffer.write(b"this is not a message")
        sys.stdout.buffer.flush()
        sys.exit(0)
    wproto.write_message_file(sys.stdout.buffer, {{"type": "result", "ok": True, "kind": "fake"}})
''').format(server=_SERVER)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # 좀비는 죽은 것으로 본다
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def wait_until(cond, timeout=10.0, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


class RunningWorker:
    """worker_main.py 를 띄우고 소켓이 열릴 때까지 기다린다. with 문으로 쓴다."""

    def __init__(self, flags=(), env=None, fake=None):
        self.tmp = tempfile.TemporaryDirectory(prefix="mmw-")
        self.sock = os.path.join(self.tmp.name, "w.sock")
        self.pidfile = os.path.join(self.tmp.name, "child.pid")
        argv = [sys.executable, "-I", "-u", WORKER_MAIN, "--socket", self.sock, *flags]
        child_env = dict(os.environ, **(env or {}))
        if fake:
            script = os.path.join(self.tmp.name, "fake_child.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(FAKE_CHILD)
            argv += ["--child-script", script]
            child_env.update(FAKE=fake, FAKE_PIDFILE=self.pidfile)
        self.proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=child_env, text=True)
        self.client = WorkerClient(self.sock, connect_timeout=1.0)

    def __enter__(self):
        if not wait_until(lambda: os.path.exists(self.sock) or self.proc.poll() is not None, 15):
            self.stop()
            raise RuntimeError("워커 소켓이 열리지 않았다")
        if self.proc.poll() is not None:
            out = self.proc.stdout.read()
            self.tmp.cleanup()
            raise RuntimeError(f"워커가 시작하지 못했다: {out}")
        return self

    def child_pid(self, timeout=10.0):
        wait_until(lambda: os.path.exists(self.pidfile) and os.path.getsize(self.pidfile) > 0, timeout)
        with open(self.pidfile) as f:
            return int(f.read())

    def stop(self):
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.output = self.proc.stdout.read()
        self.proc.stdout.close()
        self.tmp.cleanup()

    def __exit__(self, *exc):
        self.stop()


def run(coro):
    return asyncio.run(coro)


def ping_ok(sock):
    """워커가 응답하면 True. 아직 뜨는 중이라 접속이 거절되면 False."""
    try:
        return run(WorkerClient(sock, connect_timeout=0.5).ping())
    except WorkerError:
        return False


def unit(user, blob):
    return {"user": user, "bundle": blob}


@needs_deps
class NormalPathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w = RunningWorker().__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.w.stop()

    def test_ping과_status(self):
        c = self.w.client
        self.assertTrue(run(c.ping()))
        s = run(c.status())
        self.assertEqual((s["type"], s["max_concurrent"], s["queue_max"], s["running"], s["waiting"]), ("status", 2, 8, 0, 0))

    def test_번들_검증(self):
        r = run(self.w.client.validate_bundle(tb.good_bundle(name="내모델"), sim="race", job_id="v1"))
        self.assertEqual((r["type"], r["id"], r["ok"], r["report"]["name"]), ("result", "v1", True, "내모델"))
        bad = run(self.w.client.validate_bundle(tb.spin_bundle()))
        self.assertEqual((bad["ok"], bad["error"]["source"]), (False, "runner"))
        self.assertIn("fuel", bad["error"]["code"])
        junk = run(self.w.client.validate_bundle(b"not a zip"))
        self.assertEqual((junk["ok"], junk["error"]["code"]), (False, "bad_bundle"))

    def test_경기_계산과_리플레이(self):
        res, rp = run(self.w.client.run_match(SPEC, [unit("alice", tb.good_bundle()), unit("bob", tb.mlp_bundle((16,))), unit("mallory", tb.spin_bundle())], job_id=77))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["id"], 77)
        self.assertEqual([(u["user"], bool(u["dq"])) for u in res["units"]], [("alice", False), ("bob", False), ("mallory", True)])
        self.assertEqual(res["replay_bytes"], len(rp))
        self.assertGreater(Replay.from_bytes(rp).n_frames, 1)  # sim 의 리플레이 형식으로 읽힌다

    def test_서비스를_거쳐도_결과는_직접_계산과_같다(self):
        units = [unit("a", tb.good_bundle()), unit("b", tb.mlp_bundle((16,), seed=5))]
        res, rp = run(self.w.client.run_match(SPEC, units))
        direct, blobs = jobs.run_match(SPEC, units)
        self.assertEqual(rp, blobs[0])
        self.assertEqual(res["units"], direct["units"])
        self.assertEqual(res["ranking"], direct["ranking"])

    def test_잘못된_요청은_이유와_함께_거절(self):
        c = self.w.client
        cases = {
            "알 수 없는 종류": ({"type": "nope"}, [], "unknown_type"),
            "blob 없는 검증": ({"type": "validate_bundle"}, [], "bad_request"),
            "blob 두 개짜리 검증": ({"type": "validate_bundle"}, [b"a", b"b"], "bad_request"),
            "spec 이 객체가 아님": ({"type": "run_match", "spec": 5, "units": [{"user": "a", "blob": 0}]}, [b"x"], "bad_request"),
            "units 가 비어 있음": ({"type": "run_match", "spec": SPEC, "units": []}, [], "empty_lineup"),  # 사람도 봇도 없는 경기는 방 규칙이 거절한다
            "blob 번호가 범위 밖": ({"type": "run_match", "spec": SPEC, "units": [{"user": "a", "blob": 3}]}, [b"x"], "bad_request"),
            "id 가 이상함": ({"type": "validate_bundle", "id": ["x"]}, [b"x"], "bad_request"),
            "번들이 16MiB 초과": ({"type": "validate_bundle"}, [b"\0" * (16 * 1024 * 1024 + 1)], "bad_request"),
            "모르는 경기 종류": ({"type": "run_match", "spec": {"sim": "nope"}, "units": [{"user": "a", "blob": 0}]}, [tb.good_bundle()], "unknown_sim"),
            "설정이 잘못됨": ({"type": "run_match", "spec": {"config": {"duration": "x"}}, "units": [{"user": "a", "blob": 0}]}, [tb.good_bundle()], "bad_request"),
        }
        for name, (header, blobs, code) in cases.items():
            with self.subTest(name):
                reply, _ = run(c.call(header, blobs))
                self.assertEqual((reply["ok"], reply["error"]["code"]), (False, code))

    def test_깨진_프레임은_오류로_답하고_연결을_닫는다(self):
        async def go():
            reader, writer = await asyncio.open_unix_connection(self.w.sock)
            writer.write(b"\x00\x00\x00\x07not json")
            await writer.drain()
            msg = await wproto.read_message(reader)
            tail = await reader.read()
            writer.close()
            return msg, tail
        (header, _), tail = run(go())
        self.assertEqual((header["ok"], header["error"]["code"]), (False, "bad_json"))
        self.assertEqual(tail, b"")  # 그 뒤 연결이 닫혔다
        self.assertTrue(run(self.w.client.ping()))  # 워커는 멀쩡하다

    def test_연결을_재사용해_요청을_이어서_보낼_수_있다(self):
        async def go():
            reader, writer = await asyncio.open_unix_connection(self.w.sock)
            out = []
            for i in range(3):
                writer.write(wproto.encode({"type": "ping", "id": i}))
                await writer.drain()
                out.append((await wproto.read_message(reader))[0])
            writer.close()
            return out
        self.assertEqual([m["id"] for m in run(go())], [0, 1, 2])


@needs_deps
class LimitTests(unittest.TestCase):
    def test_벽시계_한도를_넘으면_자식이_스스로_알리고_끝낸다(self):
        # 자식이 협력하는 경로: 경기 계산 중 시간을 확인해 match_timeout 으로 돌려준다.
        with RunningWorker(["--match-wall", "0.3"]) as w:
            long_spec = {"seed": 1, "config": {"duration": 120.0}}  # 정상이면 수십 초가 걸리는 경기
            res, rp = run(w.client.run_match(long_spec, [unit(f"u{i}", tb.mlp_bundle((64, 64), seed=i)) for i in range(4)]))  # 서로 다른 모델 넷
            self.assertEqual((res["ok"], res["error"]["code"]), (False, "match_timeout"))
            self.assertIsNone(rp)

    def test_자식이_응답하지_않으면_강제로_종료한다(self):
        with RunningWorker(["--match-wall", "0.5", "--grace", "0.5"], fake="hang") as w:
            t0 = time.monotonic()
            res, _ = run(w.client.run_match(SPEC, [unit("a", b"x")]))
            took = time.monotonic() - t0
            self.assertEqual((res["ok"], res["error"]["code"]), (False, "worker_timeout"))
            self.assertLess(took, 5)  # 한도(0.5) + 여유(0.5) 근처에서 끊는다. 3600초를 기다리지 않는다
            pid = w.child_pid()
            self.assertTrue(wait_until(lambda: not alive(pid), 5), "강제 종료한 자식이 남아 있다")

    def test_메모리_한도를_넘으면_강제로_종료한다(self):
        with RunningWorker(["--rss-mb", "150", "--match-wall", "30"], fake="eat_memory") as w:
            t0 = time.monotonic()
            res, _ = run(w.client.run_match(SPEC, [unit("a", b"x")]))
            self.assertEqual((res["ok"], res["error"]["code"]), (False, "memory_limit"))
            self.assertLess(time.monotonic() - t0, 10)
            pid = w.child_pid()
            self.assertTrue(wait_until(lambda: not alive(pid), 5), "메모리를 먹던 자식이 남아 있다")
            self.assertTrue(run(w.client.ping()))  # 워커 본체는 멀쩡하다

    def test_자식이_비정상_종료해도_워커는_산다(self):
        with RunningWorker(fake="crash") as w:
            res, _ = run(w.client.run_match(SPEC, [unit("a", b"x")]))
            self.assertEqual((res["ok"], res["error"]["code"]), (False, "worker_crashed"))
            self.assertTrue(run(w.client.ping()))

    def test_자식이_쓰레기를_내놓아도_워커는_산다(self):
        with RunningWorker(fake="garbage") as w:
            res, _ = run(w.client.run_match(SPEC, [unit("a", b"x")]))
            self.assertFalse(res["ok"])
            self.assertTrue(run(w.client.ping()))

    def test_자식의_표준출력에_아무거나_찍혀도_결과_메시지는_깨지지_않는다(self):
        # 네이티브 라이브러리가 파일 디스크립터 1번에 직접 쓰는 경우(파이썬의 print 로는 재현되지 않는다)를 흉내 낸다.
        code = (
            "import os, sys; sys.path[:0] = [%r, %r, %r]\n"
            "import job_child, jobs\n"
            "real = jobs.validate_bundle\n"
            "def noisy(*a, **k):\n"
            "    os.write(1, b'WARNING: native library chatter\\n' * 50)\n"
            "    return real(*a, **k)\n"
            "jobs.validate_bundle = noisy\n"
            "sys.exit(job_child.main())\n" % (_HERE, _SERVER, os.path.dirname(_SERVER)))
        req = wproto.encode({"kind": "validate_bundle", "sim": "race", "limits": {}}, [tb.good_bundle()])
        p = subprocess.run([sys.executable, "-I", "-c", code], input=req, capture_output=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-300:])
        import io
        header, _ = wproto.read_message_file(io.BytesIO(p.stdout))  # 잡음 없이 메시지 하나로 읽혀야 한다
        self.assertEqual((header["type"], header["ok"]), ("result", True))
        self.assertIn(b"native library chatter", p.stderr)  # 잡음은 표준 오류로 갔다

    def test_자식의_CPU_시간_한도(self):
        # job_child.py 를 직접 띄워 RLIMIT_CPU 가 실제로 걸리는지 본다: CPU 한도 1초, 벽시계 한도는 넉넉히 100초.
        units = [{"user": f"u{i}", "blob": i} for i in range(16)]
        req = wproto.encode({"kind": "run_match", "spec": {"seed": 1, "config": {"duration": 120.0}, "options": {"lanes": 16}}, "units": units,
                             "limits": {"cpu_seconds": 1, "wall_seconds": 100}}, [tb.mlp_bundle((64, 64), seed=i) for i in range(16)])
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, "-I", "-u", JOB_CHILD], input=req, capture_output=True, timeout=60)
        self.assertEqual(p.returncode, -signal.SIGXCPU, p.stderr[-300:])
        self.assertLess(time.monotonic() - t0, 20)


@needs_deps
class QueueTests(unittest.TestCase):
    def test_동시_실행_수와_대기열_한도(self):
        with RunningWorker(["--max-concurrent", "1", "--queue-max", "1"], fake="sleep_then_ok", env={"FAKE_SECONDS": "1.5"}) as w:
            async def go():
                async def submit(tag):
                    r, _ = await w.client.run_match(SPEC, [unit(tag, b"x")], timeout=30)
                    return r
                first = asyncio.create_task(submit("first"))
                await asyncio.sleep(0.5)
                second = asyncio.create_task(submit("second"))
                await asyncio.sleep(0.3)
                status = await w.client.status()
                third = await submit("third")  # 자리도 대기열도 없다
                return status, third, await first, await second
            status, third, first, second = run(go())
            self.assertEqual((status["running"], status["waiting"]), (1, 1))
            self.assertEqual((third["ok"], third["error"]["code"]), (False, "queue_full"))
            self.assertTrue(first["ok"] and second["ok"])  # 앞의 둘은 순서대로 처리됐다
            after = run(w.client.status())
            self.assertEqual((after["running"], after["waiting"], after["done"], after["failed"]), (0, 0, 2, 1))

    def test_동시에_두_판은_같이_돈다(self):
        with RunningWorker(["--max-concurrent", "2"], fake="sleep_then_ok", env={"FAKE_SECONDS": "1.0"}) as w:
            async def go():
                t0 = time.monotonic()
                await asyncio.gather(*[w.client.run_match(SPEC, [unit("a", b"x")], timeout=30) for _ in range(2)])
                return time.monotonic() - t0
            took = run(go())
            self.assertLess(took, 1.9)  # 순서대로면 2초 이상

    def test_요청한_쪽이_연결을_끊으면_진행_중인_자식을_종료한다(self):
        with RunningWorker(fake="hang") as w:
            async def go():
                reader, writer = await asyncio.open_unix_connection(w.sock)
                writer.write(wproto.encode({"type": "run_match", "spec": SPEC, "units": [{"user": "a", "blob": 0}]}, [b"x"]))
                await writer.drain()
                pid = await asyncio.get_running_loop().run_in_executor(None, w.child_pid)
                writer.close()
                await writer.wait_closed()
                return pid
            pid = run(go())
            self.assertTrue(wait_until(lambda: not alive(pid), 5), "연결이 끊겼는데 자식이 계속 돈다")
            self.assertTrue(wait_until(lambda: run(w.client.status())["running"] == 0, 5))


@needs_deps
class ProcessTests(unittest.TestCase):
    def test_허용되지_않은_계정은_거절(self):
        me = pwd.getpwuid(os.getuid()).pw_name
        other = "root" if me != "root" else "nobody"
        with RunningWorker(["--allow-user", other]) as w:
            reply, _ = run(w.client.call({"type": "ping"}))
            self.assertEqual((reply["ok"], reply["error"]["code"]), (False, "forbidden"))
        with RunningWorker(["--allow-user", me]) as w:
            self.assertTrue(run(w.client.ping()))

    def test_종료_신호를_받으면_진행_중인_자식도_정리하고_소켓을_지운다(self):
        with RunningWorker(fake="hang") as w:
            async def go():
                loop = asyncio.get_running_loop()
                reader, writer = await asyncio.open_unix_connection(w.sock)
                try:
                    writer.write(wproto.encode({"type": "run_match", "spec": SPEC, "units": [{"user": "a", "blob": 0}]}, [b"x"]))
                    await writer.drain()
                    pid = await loop.run_in_executor(None, w.child_pid)  # 자식이 일하는 중이다
                    w.proc.send_signal(signal.SIGTERM)                   # 이때 연결은 아직 열려 있다
                    rc = await loop.run_in_executor(None, w.proc.wait, 10)
                    return pid, rc
                finally:
                    writer.close()
            pid, rc = run(go())
            self.assertEqual(rc, 0)
            self.assertTrue(wait_until(lambda: not alive(pid), 5), "워커가 종료했는데 자식이 남아 있다")
            self.assertFalse(os.path.exists(w.sock))

    def test_죽은_워커가_남긴_소켓_파일은_치우고_시작한다(self):
        with RunningWorker() as first:
            sock_dir = os.path.dirname(first.sock)
            first.proc.kill()  # 정리하지 못하고 죽는다
            first.proc.wait()
            self.assertTrue(os.path.exists(first.sock))
            second = subprocess.Popen([sys.executable, "-I", "-u", WORKER_MAIN, "--socket", first.sock], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                self.assertTrue(wait_until(lambda: ping_ok(first.sock), 10))
            finally:
                second.send_signal(signal.SIGTERM)
                second.wait(10)
                second.stdout.close()
            self.assertTrue(os.path.isdir(sock_dir))

    def test_같은_소켓에서_이미_워커가_돌고_있으면_시작하지_않는다(self):
        with RunningWorker() as first:
            p = subprocess.run([sys.executable, "-I", "-u", WORKER_MAIN, "--socket", first.sock], capture_output=True, text=True, timeout=20)
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn("이미 다른 워커", p.stderr)
            self.assertTrue(run(first.client.ping()))  # 먼저 돌던 워커는 멀쩡하다

    def test_소켓이_없으면_클라이언트가_알려_준다(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(WorkerUnavailable):
                run(WorkerClient(os.path.join(d, "none.sock"), connect_timeout=0.5).ping())

    def test_권한(self):
        with RunningWorker() as w:
            self.assertEqual(os.stat(w.sock).st_mode & 0o777, 0o660)


if __name__ == "__main__":
    unittest.main()
