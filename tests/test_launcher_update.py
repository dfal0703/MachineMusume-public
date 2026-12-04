"""런처의 업데이트를 실제 서버(TCP, TLS)와 붙여서 본다: 처음 설치, 고쳐진 파일 복구, 새 버전, 지문 불일치, 서버가 거짓말을 할 때,
시간 제한과 연결 재접속. 단위 시험은 launcher/test_updater.py. 실행: python3 -m unittest discover -s tests"""
import os
import shutil
import sys
import tempfile
import time
import unittest

import support
from support import RunningServer
from hub import Config
import updates

from launcher import ed25519, manifest, updater  # noqa: E402  (support 가 저장소 루트를 import 경로에 넣어 준다)
from launcher.connection import IntegrityError, LauncherError, PinMismatch, ServerError, UpdateConnection  # noqa: E402

NEEDS_OPENSSL = unittest.skipUnless(shutil.which("openssl"), "인증서를 만들려면 openssl 이 필요함")
SECRET = bytes(range(32))
PUBLIC = ed25519.public_key(SECRET)
FILES = {"client/__main__.py": b"print('launcher test')\n", "client/app/Main.qml": "한글 화면\n".encode() * 50, "sim/race.py": os.urandom(100_000),
         "sdk/bundle.py": b"b", "common/wire.py": b"w" * 40000, "client/__init__.py": b""}


def make_store(files=FILES, version="v7.7.7", secret=SECRET):
    with tempfile.TemporaryDirectory() as tmp:
        for rel, data in files.items():
            full = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
        data, sig = manifest.sign(manifest.build(tmp, version, "abc"), secret)
    return updates.UpdateStore(data, sig, files)


def roomy(**kw):
    return Config(**{"max_conns_per_addr": 64, "max_conns": 128, "max_errors": 1000, **kw})


def connections(srv):
    return sum(1 for line in srv.logs if "[CONNECTED]" in line)


class LauncherCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "install")

    def serve(self, store=None, config=None, tls=False):
        srv = RunningServer(config or roomy(), tls=tls, updates=store if store is not None else make_store()).start()
        self.addCleanup(srv.stop)
        return srv

    def conn(self, srv, **kw):
        c = UpdateConnection("127.0.0.1", srv.port, srv.fingerprint, tls=srv.tls, **kw)
        self.addCleanup(c.close)
        return c

    def installed(self):
        out = {}
        for top in manifest.MANAGED_DIRS:
            for dirpath, _, names in os.walk(os.path.join(self.dir, top)):
                for n in names:
                    with open(os.path.join(dirpath, n), "rb") as f:
                        out[os.path.relpath(os.path.join(dirpath, n), self.dir).replace(os.sep, "/")] = f.read()
        return out


class SyncOverNetworkTests(LauncherCase):
    def test_처음_설치하고_고쳐진_파일을_복구하고_새_버전을_받는다(self):
        srv = self.serve()
        result = updater.sync(self.conn(srv), self.dir, PUBLIC)
        self.assertEqual((type(result).__name__, result.version), ("Updated", "v7.7.7"))
        self.assertEqual(self.installed(), FILES)
        self.assertEqual(updater.verify_installed(self.dir, PUBLIC)["version"], "v7.7.7")
        self.assertEqual(type(updater.sync(self.conn(srv), self.dir, PUBLIC)).__name__, "UpToDate")
        with open(os.path.join(self.dir, "sim", "race.py"), "r+b") as f:  # 한 바이트만 고쳐도 알아낸다
            f.write(b"\x00")
        with open(os.path.join(self.dir, "client", "extra.py"), "w") as f:
            f.write("낯선 파일")
        fixed = updater.sync(self.conn(srv), self.dir, PUBLIC)
        self.assertEqual((fixed.downloaded, fixed.removed), (["sim/race.py"], ["client/extra.py"]))
        self.assertEqual(self.installed(), FILES)
        new_files = {**FILES, "sim/race.py": b"new race", "client/added.py": b"a"}  # 새 버전을 배포한 서버(재시작)
        srv.on_loop(lambda: setattr(srv.server.hub, "updates", make_store(new_files, "v8.0.0")))
        upd = updater.sync(self.conn(srv), self.dir, PUBLIC)
        self.assertEqual((upd.version, upd.previous, sorted(upd.downloaded)), ("v8.0.0", "v7.7.7", ["client/added.py", "sim/race.py"]))
        self.assertEqual(self.installed(), new_files)

    def test_진행_상황과_여러_조각_파일(self):
        srv = self.serve()
        seen = []
        updater.sync(self.conn(srv), self.dir, PUBLIC, progress=lambda stage, done, total: seen.append((done, total)))
        total = sum(len(v) for v in FILES.values())
        self.assertEqual(seen[-1], (total, total))
        self.assertGreater(len(seen), 4)  # 100KB 파일은 32KiB 조각 4개

    def test_업데이트를_제공하지_않는_서버(self):
        srv = RunningServer(roomy(), tls=False).start()
        self.addCleanup(srv.stop)
        with self.assertRaisesRegex(LauncherError, "제공하지 않"):
            updater.sync(self.conn(srv), self.dir, PUBLIC)
        self.assertFalse(os.path.exists(self.dir) and os.listdir(self.dir))

    def test_접속자가_가득_차면_hello_대신_server_busy(self):
        srv = self.serve(config=roomy(max_conns=1))
        first = self.conn(srv)
        first.connect()
        with self.assertRaises(ServerError) as cm:
            self.conn(srv).connect()
        self.assertEqual(cm.exception.code, "server_busy")

    def test_서버에_닿지_못하면(self):
        srv = RunningServer(roomy(), tls=False, updates=make_store()).start()
        port = srv.port
        srv.stop()  # 직접 멈췄으니 정리 단계에 넣지 않는다
        with self.assertRaises(OSError):
            UpdateConnection("127.0.0.1", port, None, tls=False, timeout=1.0).connect()
        with self.assertRaisesRegex(LauncherError, "통신하지 못"):
            updater.sync(UpdateConnection("127.0.0.1", port, None, tls=False, timeout=1.0), self.dir, PUBLIC)


class TlsPinTests(LauncherCase):
    @NEEDS_OPENSSL
    def test_지문이_맞아야_접속하고_다르면_아무것도_보내지_않고_끊는다(self):
        srv = self.serve(tls=True)
        self.assertEqual(type(updater.sync(self.conn(srv), self.dir, PUBLIC)).__name__, "Updated")
        self.assertEqual(self.installed(), FILES)
        wrong = UpdateConnection("127.0.0.1", srv.port, "0" * 64, tls=True)
        self.addCleanup(wrong.close)
        before = [line for line in srv.logs if "[ERROR]" in line or "[LOGIN" in line]
        with self.assertRaises(PinMismatch):
            wrong.connect()
        with self.assertRaises(PinMismatch):
            updater.sync(wrong, os.path.join(self.tmp.name, "other"), PUBLIC)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "other")))
        time.sleep(0.2)
        self.assertEqual([line for line in srv.logs if "[ERROR]" in line or "[LOGIN" in line], before)  # 서버는 메시지를 하나도 받지 못했다


class TlsPinListTests(LauncherCase):
    """지문 목록(C-49 E): 하나라도 같으면 통과, 접속 이름(SNI)은 첫 번째(주) 지문에서 만든다. 런처는 TLS 1.3 만 맺는다(C-49 A)."""

    @NEEDS_OPENSSL
    def test_목록_중_하나라도_맞으면_접속하고_모두_다르면_끊는다(self):
        srv = self.serve(tls=True)
        for text in (f"{srv.fingerprint},{'1' * 64}", f"{'1' * 64},{srv.fingerprint}", f"{'1' * 64},{'2' * 64},{srv.fingerprint}"):
            with self.subTest(list=text[:8]):
                c = UpdateConnection("127.0.0.1", srv.port, text, tls=True)
                self.addCleanup(c.close)
                self.assertEqual(c.connect().sock is not None, True)                  # off 단계라 이름은 상관없다
        wrong = UpdateConnection("127.0.0.1", srv.port, f"{'1' * 64},{'2' * 64}", tls=True)
        self.addCleanup(wrong.close)
        with self.assertRaises(PinMismatch):
            wrong.connect()
        garbage = UpdateConnection("127.0.0.1", srv.port, "zz,yy", tls=True)
        self.addCleanup(garbage.close)
        with self.assertRaises(PinMismatch):
            garbage.connect()

    @NEEDS_OPENSSL
    def test_접속_이름은_첫_번째_지문에서_만든다(self):
        """단계 C 의 서버는 새 지문의 이름만 받는다. 새 지문이 첫째일 때만 접속되고, 둘째이면 이름이 맞지 않아 닫힌다."""
        srv = RunningServer(roomy(), tls=True, updates=make_store(), sni_phase="C", next_tls=True).start()
        self.addCleanup(srv.stop)
        first = UpdateConnection("127.0.0.1", srv.port, f"{srv.next_fingerprint},{'1' * 64}", tls=True)
        self.addCleanup(first.close)
        self.assertIsNotNone(first.connect().sock)
        second = UpdateConnection("127.0.0.1", srv.port, f"{'1' * 64},{srv.next_fingerprint}", tls=True)
        self.addCleanup(second.close)
        with self.assertRaises(Exception) as cm:
            second.connect()
        self.assertNotIsInstance(cm.exception, PinMismatch)                            # 지문 비교까지 가지 못하고 서버가 이름 때문에 닫았다

    @NEEDS_OPENSSL
    def test_TLS_1_2_만_받는_서버에는_접속하지_않는다(self):
        import socket
        import ssl
        import threading
        sys.path.insert(0, support.SERVER_DIR)
        import tlsutil
        cert, key, fp = tlsutil.ensure_cert(os.path.join(self.tmp.name, "tls12"))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2                                    # 1.2 이하만
        ctx.load_cert_chain(cert, key)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        seen = {}

        def serve():
            try:
                raw, _ = listener.accept()
                with ctx.wrap_socket(raw, server_side=True) as s:
                    seen["version"] = s.version()
            except Exception as e:
                seen["error"] = type(e).__name__

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        c = UpdateConnection("127.0.0.1", listener.getsockname()[1], fp, tls=True, timeout=3.0)
        self.addCleanup(c.close)
        with self.assertRaises((ssl.SSLError, LauncherError)):
            c.connect()
        t.join(3)
        self.assertNotIn("version", seen, "1.2 로 맺어지면 안 된다")


class MaliciousServerTests(LauncherCase):
    def test_다른_키로_서명한_업데이트는_거절하고_설치_폴더를_건드리지_않는다(self):
        srv = self.serve()
        updater.sync(self.conn(srv), self.dir, PUBLIC)
        before = self.installed()
        evil = make_store({**FILES, "client/__main__.py": b"import os; os.system('evil')\n"}, "v6.6.6", secret=bytes(31) + b"\x05")
        srv.on_loop(lambda: setattr(srv.server.hub, "updates", evil))
        with self.assertRaisesRegex(IntegrityError, "믿을 수 없"):
            updater.sync(self.conn(srv), self.dir, PUBLIC)
        self.assertEqual(self.installed(), before)
        self.assertEqual(updater.verify_installed(self.dir, PUBLIC)["version"], "v7.7.7")

    def test_서버가_파일_내용을_바꿔서_주면_해시가_달라_거절(self):
        store = make_store()
        store._files["sim/race.py"] = b"X" * len(FILES["sim/race.py"])  # 서버가 뚫려서 파일만 바꿔치기 당한 경우(서명된 목록은 그대로)
        srv = self.serve(store)
        with self.assertRaisesRegex(IntegrityError, "SHA-256"):
            updater.sync(self.conn(srv), self.dir, PUBLIC)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "sim")))  # 아무것도 설치되지 않았다
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".u")))


class ConnectionLimitTests(LauncherCase):
    def test_연결당_받는_양_한도를_넘으면_다시_접속해서_이어_받는다(self):
        srv = self.serve(config=roomy(update_bytes_per_conn=60_000))
        updater.sync(self.conn(srv), self.dir, PUBLIC)
        self.assertEqual(self.installed(), FILES)  # 합계 약 200KB 를 연결 한 번에 60KB 씩만 받을 수 있어도 끝까지 받는다
        self.assertGreaterEqual(connections(srv), 3)

    def test_받는_동안은_로그인_제한_시간이_늘고_120초_창이_끝나면_다시_접속한다(self):
        srv = self.serve(config=roomy(login_timeout=1.0, update_session=2.0))
        conn = self.conn(srv)
        real = conn._request_once

        def slow(msg):
            time.sleep(0.45)  # 요청마다 0.45초가 걸린다: 로그인 제한(1초) 안에 다음 요청이 가므로 서버가 끊지 않는다
            return real(msg)
        conn._request_once = slow
        data = conn.fetch("sim/race.py", len(FILES["sim/race.py"]))  # 조각 4개, 약 2초: 창(2초)이 끝나는 지점에서 서버가 끊는다
        self.assertEqual(data, FILES["sim/race.py"])
        self.assertGreaterEqual(connections(srv), 1)

    def test_업데이트_메시지_없이_가만히_있으면_평소대로_끊긴다(self):
        srv = self.serve(config=roomy(login_timeout=0.6))
        c = self.conn(srv).connect()
        time.sleep(1.2)
        self.assertTrue(any("login_timeout" in line for line in srv.logs))
        c.close()


if __name__ == "__main__":
    unittest.main()
