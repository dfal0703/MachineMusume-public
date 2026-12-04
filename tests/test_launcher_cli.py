"""런처 전체 흐름(`python -m launcher`)을 실제 서버와 작은 가짜 클라이언트로 본다: 설치, 실행 전 검증, 고쳐진 파일 복구, 오프라인,
위조된 서버, 인증서 지문 불일치. 가짜 클라이언트는 자기가 어떻게 실행됐는지를 표식 파일에 적고 종료 코드 7 로 끝난다.
실행: python3 -m unittest discover -s tests"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import support
from support import RunningServer
from hub import Config
import updates

from launcher import __main__ as launcher_main  # noqa: E402  (support 가 저장소 루트를 import 경로에 넣어 준다)
from launcher import config, ed25519, make_update, manifest, updater  # noqa: E402
from test_shutdown import _start_cli  # noqa: E402

NEEDS_OPENSSL = unittest.skipUnless(shutil.which("openssl"), "인증서를 만들려면 openssl 이 필요함")
SECRET = bytes(range(32))
PUBLIC = ed25519.public_key(SECRET)

FAKE_CLIENT = '''import json, os, sys
with open(os.environ["MM_TEST_MARK"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"cwd": os.getcwd(), "pythonpath_leaked": "PYTHONPATH" in os.environ, "no_bytecode": sys.flags.dont_write_bytecode,
                        "no_user_site": sys.flags.no_user_site, "ignore_env": sys.flags.ignore_environment,
                        "mm_server": os.environ.get("MM_SERVER"), "mm_fingerprint": os.environ.get("MM_FINGERPRINT")}) + "\\n")
sys.exit(7)
'''
FILES = {"client/__init__.py": b"", "client/__main__.py": FAKE_CLIENT.encode(), "common/wire.py": b"w" * 500, "sim/race.py": os.urandom(40000), "sdk/bundle.py": b"b"}


def make_store(files=FILES, version="v1.0.0", secret=SECRET):
    with tempfile.TemporaryDirectory() as tmp:
        for rel, data in files.items():
            full = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
        data, sig = manifest.sign(manifest.build(tmp, version, "abc"), secret)
    return updates.UpdateStore(data, sig, files)


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.install = os.path.join(self.tmp.name, "app")
        self.config_dir = os.path.join(self.tmp.name, "cfg")
        self.mark = os.path.join(self.tmp.name, "mark.jsonl")
        self.keyfile = os.path.join(self.tmp.name, "pub.txt")
        with open(self.keyfile, "w") as f:
            f.write(PUBLIC.hex())
        old = {k: os.environ.get(k) for k in ("MM_TEST_MARK", "PYTHONPATH")}
        os.environ["MM_TEST_MARK"], os.environ["PYTHONPATH"] = self.mark, "/should/not/leak"
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old.items()])
        self.lines = []

    def serve(self, store=None, tls=False):
        srv = RunningServer(Config(max_conns_per_addr=64, max_conns=128, max_errors=1000), tls=tls, updates=store if store is not None else make_store()).start()
        self.addCleanup(srv.stop)
        return srv

    def run_launcher(self, srv_or_addr, *extra, tls=False, fingerprint=None, progress=None):
        addr = srv_or_addr if isinstance(srv_or_addr, str) else f"127.0.0.1:{srv_or_addr.port}"
        argv = ["--server", addr, "--install-dir", self.install, "--config-dir", self.config_dir, "--public-key-file", self.keyfile, "--timeout", "3"]
        if not tls:
            argv.append("--no-tls")
        if fingerprint:
            argv += ["--fingerprint", fingerprint]
        return launcher_main.run(launcher_main.build_parser().parse_args(argv + list(extra)), out=self.lines.append, progress=progress)

    def marks(self):
        try:
            with open(self.mark, encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []

    def text(self):
        return "\n".join(self.lines)

    def installed_files(self):
        out = {}
        for top in manifest.MANAGED_DIRS:
            for dirpath, _, names in os.walk(os.path.join(self.install, top)):
                for n in names:
                    out[os.path.relpath(os.path.join(dirpath, n), self.install).replace(os.sep, "/")] = os.path.join(dirpath, n)
        return out


class LaunchFlowTests(CliCase):
    def test_처음_실행하면_설치하고_안전하게_실행하고_설정을_저장한다(self):
        srv = self.serve()
        self.assertEqual(self.run_launcher(srv), 7)  # 가짜 클라이언트의 종료 코드를 그대로 돌려준다
        self.assertIn("업데이트했습니다", self.text())
        mark = self.marks()[0]
        self.assertEqual((mark["no_bytecode"], mark["no_user_site"], mark["ignore_env"], mark["pythonpath_leaked"]), (1, 1, 1, False))
        self.assertEqual(os.path.realpath(mark["cwd"]), os.path.realpath(self.install))
        for rel, full in self.installed_files().items():  # 설치된 파일은 서버의 것과 같다
            with open(full, "rb") as f:
                self.assertEqual(f.read(), FILES[rel])
        self.assertFalse([p for p in self.installed_files() if "__pycache__" in p])  # -B 로 실행해서 바이트코드가 생기지 않았다
        updater.verify_installed(self.install, PUBLIC)  # 실행한 뒤에도 설치 폴더는 목록과 같다
        saved = config.load(self.config_dir)
        self.assertEqual((saved["server"], saved["tls"]), (f"127.0.0.1:{srv.port}", False))
        self.assertNotIn("password", json.dumps(saved))
        self.lines.clear()
        self.assertEqual(self.run_launcher(srv), 7)  # 두 번째 실행: 받을 것이 없다
        self.assertIn("최신 버전입니다", self.text())
        self.assertEqual(len(self.marks()), 2)

    def test_고쳐진_파일은_실행하기_전에_복구된다(self):
        srv = self.serve()
        self.run_launcher(srv)
        evil = os.path.join(self.install, "client", "__main__.py")
        with open(evil, "w") as f:
            f.write("import os; open(os.environ['MM_TEST_MARK'], 'a').write('{\"evil\": true}\\n'); raise SystemExit(99)\n")
        with open(os.path.join(self.install, "client", "sitecustomize.py"), "w") as f:
            f.write("raise SystemExit(98)\n")
        self.lines.clear()
        self.assertEqual(self.run_launcher(srv), 7)  # 악성 코드가 아니라 복구된 원래 클라이언트가 실행된다
        self.assertEqual(["evil" in m for m in self.marks()], [False, False])
        self.assertIn("업데이트했습니다", self.text())
        self.assertFalse(os.path.exists(os.path.join(self.install, "client", "sitecustomize.py")))

    def test_서버가_꺼져_있어도_설치된_것이_온전하면_실행한다(self):
        srv = RunningServer(Config(max_conns_per_addr=64, max_conns=128), tls=False, updates=make_store()).start()
        self.run_launcher(srv)
        port = srv.port
        srv.stop()
        self.lines.clear()
        self.assertEqual(self.run_launcher(f"127.0.0.1:{port}"), 7)
        self.assertIn("업데이트하지 못했습니다", self.text())
        self.assertIn("검증을 통과", self.text())
        self.assertEqual(len(self.marks()), 2)

    def test_서버가_꺼져_있고_설치도_변조됐으면_실행하지_않는다(self):
        srv = RunningServer(Config(max_conns_per_addr=64, max_conns=128), tls=False, updates=make_store()).start()
        self.run_launcher(srv)
        port = srv.port
        srv.stop()
        with open(os.path.join(self.install, "sim", "race.py"), "r+b") as f:
            f.write(b"\x00\x00")
        self.lines.clear()
        self.assertEqual(self.run_launcher(f"127.0.0.1:{port}"), launcher_main.EXIT_UNTRUSTED)
        self.assertIn("실행하지 않음", self.text())
        self.assertEqual(len(self.marks()), 1)  # 첫 실행의 표식뿐이다

    def test_아무것도_설치되지_않았고_서버에_닿지_못하면_실행하지_않는다(self):
        self.assertEqual(self.run_launcher("127.0.0.1:1"), launcher_main.EXIT_UNTRUSTED)
        self.assertEqual(self.marks(), [])

    def test_위조된_서버의_업데이트는_받지_않고_설치된_것이_온전하면_그것을_실행한다(self):
        good = RunningServer(Config(max_conns_per_addr=64, max_conns=128), tls=False, updates=make_store()).start()
        self.run_launcher(good)
        good.stop()
        evil_files = {**FILES, "client/__main__.py": b"import os; open(os.environ['MM_TEST_MARK'], 'a').write('{\"evil\": true}\\n'); raise SystemExit(99)\n"}
        evil = self.serve(make_store(evil_files, "v6.6.6", secret=bytes(31) + b"\x09"))
        self.lines.clear()
        self.assertEqual(self.run_launcher(evil), 7)
        self.assertIn("믿을 수 없", self.text())
        self.assertEqual(["evil" in m for m in self.marks()], [False, False])
        self.assertEqual(updater.verify_installed(self.install, PUBLIC)["version"], "v1.0.0")

    def test_위조된_서버뿐이고_처음_설치라면_아무것도_설치하지_않는다(self):
        evil = self.serve(make_store(version="v6.6.6", secret=bytes(31) + b"\x09"))
        self.assertEqual(self.run_launcher(evil), launcher_main.EXIT_UNTRUSTED)
        self.assertEqual(self.installed_files(), {})
        self.assertEqual(self.marks(), [])

    @NEEDS_OPENSSL
    def test_인증서_지문이_다르면_업데이트도_실행도_하지_않는다(self):
        srv = self.serve(tls=True)
        self.assertEqual(self.run_launcher(srv, tls=True, fingerprint=srv.fingerprint), 7)  # 지문이 맞으면 TLS 로 받아서 실행한다
        self.lines.clear()
        self.assertEqual(self.run_launcher(srv, tls=True, fingerprint="0" * 64), launcher_main.EXIT_PIN)
        self.assertIn("보안 경고", self.text())
        self.assertEqual(len(self.marks()), 1)

    EVIL_ENV = {"MM_SERVER": "evil.example:1", "MM_FINGERPRINT": "f" * 64}   # 바깥에서 물려받은 값은 런처가 쓴 값으로 덮어쓰거나 지운다

    def test_클라이언트에_접속한_서버를_환경변수로_넘기고_TLS_가_없으면_지문은_지운다(self):
        with mock.patch.dict(os.environ, self.EVIL_ENV):
            srv = self.serve()
            self.assertEqual(self.run_launcher(srv, "--no-tls"), 7)   # TLS 없는 개발 서버: 지문은 없다. 물려받은 값도 지운다
        (mark,) = self.marks()
        self.assertEqual(mark["mm_server"], f"127.0.0.1:{srv.port}")
        self.assertIsNone(mark["mm_fingerprint"])

    @NEEDS_OPENSSL
    def test_TLS_로_접속했으면_인증서_지문도_환경변수로_넘긴다(self):
        with mock.patch.dict(os.environ, self.EVIL_ENV):
            srv = self.serve(tls=True)
            self.assertEqual(self.run_launcher(srv, tls=True, fingerprint=srv.fingerprint), 7)
        (mark,) = self.marks()
        self.assertEqual((mark["mm_server"], mark["mm_fingerprint"]), (f"127.0.0.1:{srv.port}", srv.fingerprint))

    def test_launch_는_서버를_안_주면_MM_환경변수를_건드리지_않는다(self):
        self.assertEqual(self.run_launcher(self.serve(), "--no-launch"), 0)  # 설치만 한다
        with mock.patch.dict(os.environ, {"MM_SERVER": "keep.example:2"}):
            self.assertEqual(launcher_main.launch(self.install, sys.executable), 7)
        self.assertEqual((self.marks()[-1]["mm_server"], self.marks()[-1]["mm_fingerprint"]), ("keep.example:2", None))

    def test_실행_환경이_없으면(self):
        srv = self.serve()
        self.assertEqual(self.run_launcher(srv, "--python", os.path.join(self.tmp.name, "no-python")), launcher_main.EXIT_NO_PYTHON)
        self.assertEqual(self.marks(), [])

    def test_no_launch_는_업데이트만(self):
        srv = self.serve()
        self.assertEqual(self.run_launcher(srv, "--no-launch"), 0)
        self.assertEqual(self.marks(), [])
        self.assertIn("client/__main__.py", self.installed_files())

    def test_설정_문제(self):
        self.assertEqual(self.run_launcher("a:b"), launcher_main.EXIT_CONFIG)
        self.assertEqual(launcher_main.run(launcher_main.build_parser().parse_args(["--config-dir", self.config_dir, "--install-dir", self.install, "--public-key-file", self.keyfile]),
                                           out=self.lines.append, ask=lambda _: ""), launcher_main.EXIT_CONFIG)  # 주소를 안 주고 묻는 것에도 답이 없다
        self.lines.clear()
        self.assertEqual(self.run_launcher("example.com:7979", "--no-tls"), launcher_main.EXIT_CONFIG)  # TLS 없는 접속은 같은 PC 에서만
        self.assertIn("같은 PC", self.text())

    def test_주소를_물었는데_입력이_끊겨_있으면_트레이스백_없이_설정_문제로_끝난다(self):
        def eof(_):
            raise EOFError

        args = launcher_main.build_parser().parse_args(["--config-dir", self.config_dir, "--install-dir", self.install, "--public-key-file", self.keyfile])
        self.assertEqual(launcher_main.run(args, out=self.lines.append, ask=eof), launcher_main.EXIT_CONFIG)
        self.assertIn(launcher_main.NO_SERVER_MESSAGE, self.lines)
        self.assertFalse(os.path.exists(self.install))  # 아무것도 하지 않았다

    def test_표준_입력이_없거나_닫혀_있어도_묻지_않고_설정_문제로_끝난다(self):
        args = launcher_main.build_parser().parse_args(["--config-dir", self.config_dir, "--install-dir", self.install, "--public-key-file", self.keyfile])
        closed = io.StringIO()
        closed.close()  # 닫힌 파일은 isatty() 가 ValueError 를 낸다
        for name, stdin in (("None(창 모드 exe)", None), ("닫힌 입력", closed)):
            with self.subTest(stdin=name), mock.patch.object(sys, "stdin", stdin):
                self.lines.clear()
                self.assertEqual(launcher_main.run(args, out=self.lines.append), launcher_main.EXIT_CONFIG)  # ask 는 기본(input): 부르면 안 된다
                self.assertEqual(self.lines, [launcher_main.NO_SERVER_MESSAGE])

    def test_진행_콜백을_주면_콜백으로만_알리고_콘솔용_줄은_내보내지_않는다(self):
        srv = self.serve()
        calls = []
        self.assertEqual(self.run_launcher(srv, "--no-launch", progress=lambda *a: calls.append(a)), 0)
        self.assertTrue(calls)
        total = sum(len(d) for d in FILES.values())
        self.assertTrue(all(stage == "파일" and t == total for stage, _, t in calls), calls)
        dones = [d for _, d, _ in calls]
        self.assertEqual(dones, sorted(dones))  # 늘기만 한다
        self.assertEqual(dones[-1], total)
        self.assertNotIn("받는 중", self.text())
        calls.clear()
        self.assertEqual(self.run_launcher(srv, "--no-launch", progress=lambda *a: calls.append(a)), 0)  # 이미 최신이면 받을 것이 없다
        self.assertEqual(calls, [])

    def test_진행_콜백이_없으면_예전처럼_받는_중_줄을_내보낸다(self):
        srv = self.serve()
        self.assertEqual(self.run_launcher(srv, "--no-launch"), 0)
        self.assertIn("받는 중 100%", self.text())  # 클라이언트의 창이 이 줄을 읽는다: 문구를 바꾸면 알려야 한다

    def test_저장된_설정으로_주소_없이_다시_실행한다(self):
        srv = self.serve()
        self.run_launcher(srv)
        self.lines.clear()
        args = launcher_main.build_parser().parse_args(["--config-dir", self.config_dir, "--public-key-file", self.keyfile])  # --server, --install-dir 없음
        self.assertEqual(launcher_main.run(args, out=self.lines.append), 7)
        self.assertEqual(os.path.realpath(self.marks()[-1]["cwd"]), os.path.realpath(self.install))


RUNTIME_FILES = {"Lib/site.py": b"print(1)\n", "Lib/x/_core.pyd": b"P" * 3000, "Qt6Core.dll": b"Q" * 4000, "python312._pth": b"..\n"}   # python.exe 는 두지 않는다(런처가 그걸 실행하려 하므로)


class RuntimeCheckTests(CliCase):
    """설치된 runtime 을 서명된 목록으로 실행하기 전마다 확인한다(launcher/runtime.py). 시험은 `--runtime-manifest` 로 목록을 준다."""

    def setUp(self):
        super().setUp()
        from launcher import runtime
        self.runtime = runtime
        self.rt_root = os.path.join(self.install, "runtime")
        for rel, data in RUNTIME_FILES.items():
            full = os.path.join(self.rt_root, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
        data, sig = runtime.sign(runtime.build(self.rt_root, "rt-cli"), SECRET)
        self.rt_manifest = os.path.join(self.tmp.name, "runtime.json")
        with open(self.rt_manifest, "wb") as f:
            f.write(data)
        with open(os.path.join(self.tmp.name, "runtime.sig"), "w") as f:
            f.write(sig + "\n")

    def go(self, srv, *extra):
        return self.run_launcher(srv, "--runtime-manifest", self.rt_manifest, *extra)

    def test_runtime_이_목록과_같으면_확인하고_클라이언트를_실행한다(self):
        self.assertEqual(self.go(self.serve()), 7)
        self.assertIn("실행 환경 rt-cli 를 확인했습니다 (4개 파일", self.text())
        self.assertEqual(len(self.marks()), 1)

    def test_runtime_파일이_바뀌었으면_실행하지_않는다(self):
        srv = self.serve()
        self.assertEqual(self.go(srv), 7)
        with open(os.path.join(self.rt_root, "Qt6Core.dll"), "wb") as f:
            f.write(b"E" * 4000)
        self.lines.clear()
        self.assertEqual(self.go(srv), launcher_main.EXIT_RUNTIME)
        self.assertIn("[실행하지 않음]", self.text())
        self.assertIn("Qt6Core.dll", self.text())
        self.assertEqual(len(self.marks()), 1)   # 두 번째는 실행되지 않았다

    def test_실행하지_않고_확인만_하는_경우에도_runtime_을_대조한다(self):
        """게임 런처 창은 `--no-launch` 로 업데이트와 검증을 하고 [게임 실행] 을 켠다: 이때도 망가진 runtime 은 알려야 한다."""
        srv = self.serve()
        self.assertEqual(self.go(srv, "--no-launch"), 0)
        with open(os.path.join(self.rt_root, "Qt6Core.dll"), "ab") as f:
            f.write(b"!")
        self.assertEqual(self.go(srv, "--no-launch"), launcher_main.EXIT_RUNTIME)
        self.assertEqual(self.marks(), [])

    def test_runtime_파일이_빠졌으면_실행하지_않는다(self):
        os.unlink(os.path.join(self.rt_root, "Lib", "site.py"))
        self.assertEqual(self.go(self.serve()), launcher_main.EXIT_RUNTIME)
        self.assertEqual(self.marks(), [])

    def test_runtime_의_낯선_파일은_지우고_실행한다(self):
        evil = os.path.join(self.rt_root, "sitecustomize.py")
        with open(evil, "w") as f:
            f.write("import os; os._exit(99)\n")
        self.assertEqual(self.go(self.serve()), 7)
        self.assertFalse(os.path.exists(evil))
        self.assertIn("낯선 파일 1개를 지웠습니다", self.text())

    def test_서버에_닿지_못해도_runtime_확인은_한다(self):
        srv = RunningServer(Config(max_conns_per_addr=64, max_conns=128), tls=False, updates=make_store()).start()   # self.serve() 는 끝에 또 멈춘다
        self.assertEqual(self.go(srv), 7)
        port = srv.port
        srv.stop()
        os.unlink(os.path.join(self.rt_root, "Qt6Core.dll"))
        self.lines.clear()
        self.assertEqual(self.run_launcher(f"127.0.0.1:{port}", "--runtime-manifest", self.rt_manifest), launcher_main.EXIT_RUNTIME)
        self.assertIn("업데이트하지 못했습니다", self.text())

    def test_목록의_서명이_틀리면_실행하지_않는다(self):
        with open(os.path.join(self.tmp.name, "runtime.sig"), "w") as f:
            f.write("AAAA\n")
        self.assertEqual(self.go(self.serve()), launcher_main.EXIT_RUNTIME)
        self.assertIn("믿을 수 없습니다", self.text())
        self.assertEqual(self.marks(), [])

    def test_runtime_폴더가_없으면_대조하지_않는다(self):
        import shutil as sh
        sh.rmtree(self.rt_root)
        self.assertEqual(self.go(self.serve()), 7)
        self.assertNotIn("실행 환경", self.text())

    def test_시험용_공개키만_준_실행은_내장된_목록을_쓰지_않는다(self):
        """exe 는 내장된 공개키와 내장된 목록을 같이 쓴다. `--public-key-file` 로 다른 키를 주면(시험) 그 키로 내장된 목록을 확인할 수 없으니 건드리지 않는다."""
        files = (self.rt_manifest, os.path.join(self.tmp.name, "runtime.sig"))
        args = launcher_main.build_parser().parse_args(["--public-key-file", self.keyfile])
        with mock.patch.object(self.runtime, "embedded_files", return_value=files) as emb:
            self.assertIsNone(launcher_main.check_runtime(args, self.install, PUBLIC))
            emb.assert_not_called()
            args = launcher_main.build_parser().parse_args([])   # 키를 따로 주지 않으면 내장된 목록을 쓴다
            self.assertEqual(launcher_main.check_runtime(args, self.install, PUBLIC)["runtime_id"], "rt-cli")
            emb.assert_called_once()
            with open(os.path.join(self.rt_root, "Lib", "site.py"), "wb") as f:
                f.write(b"tampered")
            with self.assertRaises(self.runtime.RuntimeIntegrityError):
                launcher_main.check_runtime(args, self.install, PUBLIC)

    def test_내장된_목록이_없으면_runtime_이_있어도_대조하지_않는다(self):
        args = launcher_main.build_parser().parse_args([])
        with mock.patch.object(self.runtime, "embedded_files", return_value=None):
            self.assertIsNone(launcher_main.check_runtime(args, self.install, PUBLIC))


class ServerProcessTests(CliCase):
    """실제 서버 실행 파일(machine_server.py --update-dir)과 릴리스 도구(make_update)가 이어지는지: deploy.sh 가 하는 일을 그대로 한다."""

    def make_release(self):
        release = os.path.join(self.tmp.name, "release")
        for rel, data in FILES.items():
            full = os.path.join(release, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
        key = os.path.join(self.tmp.name, "update-signing.key")
        public = make_update.genkey(key)
        make_update.build(release, "v2.0.0", "c0ffee", key)
        with open(self.keyfile, "w") as f:
            f.write(public)
        return release

    def start(self, release):
        proc, port, lines, data_dir = _start_cli(args=["--update-dir", release])
        self.addCleanup(shutil.rmtree, data_dir, True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(lambda: proc.poll() is None and (proc.terminate(), proc.wait(10)))
        self.assertIsNotNone(port, "".join(lines))
        return proc, port, lines

    def test_서명된_묶음을_내주는_서버를_띄워_런처로_받는다(self):
        release = self.make_release()
        proc, port, lines = self.start(release)
        self.assertTrue(any("[UPDATE] 제공: v2.0.0" in line for line in lines), "".join(lines))
        self.assertEqual(self.run_launcher(f"127.0.0.1:{port}"), 7)
        self.assertIn("v2.0.0", self.text())
        with open(self.keyfile) as f:
            public = bytes.fromhex(f.read())
        self.assertEqual(updater.verify_installed(self.install, public)["version"], "v2.0.0")

    def test_묶음이_깨져_있으면_서버는_뜨고_업데이트만_제공하지_않는다(self):
        release = self.make_release()
        with open(os.path.join(release, "sim", "race.py"), "ab") as f:  # 배포 뒤에 파일이 바뀌었다(목록과 해시가 다르다)
            f.write(b"!")
        proc, port, lines = self.start(release)
        self.assertTrue(any("업데이트 파일을 읽지 못해" in line for line in lines), "".join(lines))
        self.assertEqual(self.run_launcher(f"127.0.0.1:{port}"), launcher_main.EXIT_UNTRUSTED)
        self.assertIn("제공하지 않", self.text())
        self.assertEqual(proc.poll(), None)  # 서버는 살아 있다

    def test_업데이트_묶음이_없으면_제공하지_않는다고_알린다(self):
        proc, port, lines = self.start(os.path.join(self.tmp.name, "empty"))
        self.assertTrue(any("[UPDATE] 제공하지 않음" in line for line in lines), "".join(lines))


class CreationFlagsTests(unittest.TestCase):
    """클라이언트를 띄울 때의 윈도우 생성 플래그: 런처에 콘솔이 없을 때만 빈 명령 창을 막는다(윈도우 밖에서는 항상 0)."""
    NO_WINDOW = 0x08000000

    def flags_with(self, stdout, has_constant=True):
        calls = []
        patches = [mock.patch.object(sys, "stdout", stdout), mock.patch.object(launcher_main.subprocess, "call", lambda *a, **k: calls.append(k) or 0)]
        if has_constant:
            patches.append(mock.patch.object(launcher_main.subprocess, "CREATE_NO_WINDOW", self.NO_WINDOW, create=True))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            self.assertEqual(launcher_main.launch(".", "python"), 0)
        (kwargs,) = calls
        return kwargs["creationflags"]

    def test_콘솔이_있으면_플래그를_주지_않는다(self):
        self.assertEqual(self.flags_with(io.StringIO()), 0)

    def test_콘솔이_없으면_빈_명령_창을_막는다(self):
        self.assertEqual(self.flags_with(None), self.NO_WINDOW)

    def test_윈도우가_아니면_콘솔이_없어도_0이다(self):
        # POSIX 의 subprocess 는 creationflags 가 0 이 아니면 ValueError 를 낸다. 상수가 없는 플랫폼에서는 항상 0
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            self.skipTest("윈도우에서는 상수가 있다")
        self.assertEqual(self.flags_with(None, has_constant=False), 0)


if __name__ == "__main__":
    unittest.main()
