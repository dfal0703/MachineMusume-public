"""런처 코드 갱신(launcher/SELF_UPDATE.md 1단계)을 실제 서버(TCP)와 붙여서 본다: 처음 받기, 새 버전, 서버가 꺼졌을 때, 변조 복구, 되돌림 거절,
코드 채널을 모르는 옛 서버, 다른 키로 서명한 코드, TLS 지문. 설정 폴더를 보고 바꾸는 부분은 launcher/test_bootstrap.py.
갈아 끼우기는 새 프로세스에서 한다(launcher/test_codeenv.py). 실행: python3 -m unittest discover -s tests"""
import os
import shutil
import tempfile
import unittest

import support
from support import RunningServer
from hub import Config
import updates

from launcher import ed25519, manifest, updater  # noqa: E402  (support 가 저장소 루트를 import 경로에 넣어 준다)
from launcher.connection import UpdateConnection  # noqa: E402
from launcher.test_codeenv import CodeEnv  # noqa: E402

NEEDS_OPENSSL = unittest.skipUnless(shutil.which("openssl"), "인증서를 만들려면 openssl 이 필요함")


def roomy(**kw):
    return Config(**{"max_conns_per_addr": 64, "max_conns": 128, "max_errors": 1000, **kw})


def code_store(update_code_dir):
    """machine_server.py 가 하는 그대로 update-code 폴더에서 저장소를 읽는다."""
    return updates.UpdateStore.load(update_code_dir, os.path.join(update_code_dir, "files"), product=updates.CODE_PRODUCT)


class CodeUpdateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = CodeEnv(self.tmp.name)

    def release(self, version, **kw):
        return code_store(self.env.release(version, **kw))

    def serve(self, code=None, tls=False, updates_store=None, autostop=True):
        """autostop=False 면 시험이 srv.stop() 을 직접 부른다(서버를 중간에 끄는 시험. 두 번 멈추면 안 된다)."""
        srv = RunningServer(roomy(), tls=tls, updates=updates_store, code_updates=code).start()
        if autostop:
            self.addCleanup(srv.stop)
        return srv

    def swap(self, srv, store):
        """서버가 켜진 채로 코드 채널의 저장소를 바꾼다(새 릴리스를 배포한 것)."""
        srv.on_loop(lambda: setattr(srv.server.hub, "code_updates", store))

    def run_against(self, srv, *extra, commit=0, **kw):
        return self.env.run("--server", f"127.0.0.1:{srv.port}", "--no-tls", *extra, commit=commit, **kw)

    def note(self, result, text):
        self.assertTrue(any(text in n for n in result["notes"]), f"{text!r} 가 {result['notes']} 에 없다")

    def quiet(self, result):
        """아무 안내도 남기지 않았다(코드 채널을 모르는 서버는 조용히 건너뛴다)."""
        self.assertEqual(result["notes"], [])


class FirstRunAndUpdateTests(CodeUpdateCase):
    def test_처음_실행에서_받아서_바로_쓴다(self):
        srv = self.serve(self.release("v1"))
        r = self.run_against(srv)
        self.assertEqual((r["source"], r["version"], r["main"], r["code"]), ("disk", "v1", "v1", "v1"))
        self.note(r, "런처 코드를 받았습니다: (처음) -> v1")
        self.assertTrue(os.path.realpath(r["launcher_file"]).startswith(os.path.realpath(self.env.code_dir)))
        self.assertEqual(updater.verify_installed(self.env.code_dir, self.env.public, manifest.CODE_PRODUCT)["version"], "v1")

    def test_같은_버전이면_받지_않고_그대로_쓴다(self):
        srv = self.serve(self.release("v1"))
        self.run_against(srv)
        r = self.run_against(srv)
        self.assertEqual((r["source"], r["main"]), ("disk", "v1"))
        self.assertFalse(any("받았습니다" in n for n in r["notes"]))

    def test_새_버전이_나오면_받아서_바꾼다(self):
        srv = self.serve(self.release("v1"))
        self.run_against(srv)
        self.swap(srv, self.release("v2"))
        r = self.run_against(srv)
        self.assertEqual((r["source"], r["main"], r["code"]), ("disk", "v2", "v2"))
        self.note(r, "v1 -> v2")
        self.assertEqual(updater.installed_version(self.env.code_dir, self.env.public, manifest.CODE_PRODUCT), "v2")

    def test_서버가_꺼져_있어도_받아_둔_코드를_쓴다(self):
        srv = self.serve(self.release("v1"), autostop=False)
        self.run_against(srv)
        port = srv.port
        srv.stop()
        r = self.env.run("--server", f"127.0.0.1:{port}", "--no-tls", commit=0, timeout=1.0)
        self.assertEqual((r["source"], r["main"]), ("disk", "v1"))
        self.note(r, "확인하지 못했습니다")

    def test_바뀐_파일은_서버에서_복구한_뒤에_쓴다(self):
        srv = self.serve(self.release("v1"))
        self.run_against(srv)
        target = os.path.join(self.env.code_dir, "launcher_gui", "app.py")
        with open(target, "a") as f:
            f.write("\nevil = 1\n")
        with open(os.path.join(self.env.code_dir, "launcher", "evil.py"), "w") as f:
            f.write("x = 1\n")
        r = self.run_against(srv)
        self.assertEqual((r["source"], r["main"]), ("disk", "v1"))              # 변조된 채로는 쓰지 않고, 복구된 것을 쓴다
        self.assertFalse(os.path.exists(os.path.join(self.env.code_dir, "launcher", "evil.py")))
        with open(target, encoding="utf-8") as f:
            self.assertNotIn("evil", f.read())

    def test_서버가_바뀐_파일을_복구하지_못하는_상태면_baseline(self):
        """서버가 꺼진 채로 변조되면 복구할 수 없다: 믿을 수 없는 코드는 쓰지 않는다."""
        srv = self.serve(self.release("v1"), autostop=False)
        self.run_against(srv)
        port = srv.port
        srv.stop()
        with open(os.path.join(self.env.code_dir, "launcher_gui", "app.py"), "a") as f:
            f.write("\nevil = 1\n")
        r = self.env.run("--server", f"127.0.0.1:{port}", "--no-tls", timeout=1.0)
        self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))


class TrustTests(CodeUpdateCase):
    def test_낮은_버전은_받지_않고_설치된_것을_쓴다(self):
        srv = self.serve(self.release("v2"))
        self.run_against(srv)
        self.swap(srv, self.release("v1"))                                      # 서버를 되돌렸거나 옛 서명 묶음을 다시 내주는 공격
        r = self.run_against(srv)
        self.assertEqual((r["source"], r["main"]), ("disk", "v2"))
        self.note(r, "낮은 버전")
        self.assertEqual(updater.installed_version(self.env.code_dir, self.env.public, manifest.CODE_PRODUCT), "v2")

    def test_다른_키로_서명한_코드는_받지_않는다(self):
        other = CodeEnv(os.path.join(self.tmp.name, "attacker"))                # 다른 서명 키를 가진 쪽
        os.makedirs(other.tmp, exist_ok=True)
        srv = self.serve(code_store(other.release("v9", main="evil")))
        r = self.run_against(srv)
        self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))
        self.note(r, "믿을 수 없습니다")
        self.assertFalse(os.path.exists(os.path.join(self.env.code_dir, "launcher")))

    def test_서명이_다른_코드가_와도_이미_받은_코드는_그대로_쓴다(self):
        srv = self.serve(self.release("v1"))
        self.run_against(srv)
        other = CodeEnv(os.path.join(self.tmp.name, "attacker"))
        os.makedirs(other.tmp, exist_ok=True)
        self.swap(srv, code_store(other.release("v9", main="evil")))
        r = self.run_against(srv)
        self.assertEqual((r["source"], r["main"]), ("disk", "v1"))
        self.note(r, "믿을 수 없습니다")

    def test_코드_채널에_클라이언트_목록을_내주는_서버는_받지_않는다(self):
        """channel 을 모르는 옛 서버가 아니어도, 서버가 코드 자리에 서명이 맞는 클라이언트 목록을 내주는 경우: product 가 달라 거절한다."""
        files = {"client/__main__.py": b"x"}
        with tempfile.TemporaryDirectory() as root:
            for rel, data in files.items():
                os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
                with open(os.path.join(root, rel), "wb") as f:
                    f.write(data)
            data, sig = manifest.sign(manifest.build(root, "v1", "c"), self.env.secret)
        srv = self.serve()
        client_store = updates.UpdateStore(data, sig, files)
        srv.on_loop(lambda: setattr(srv.server.hub, "code_updates", client_store))
        r = self.run_against(srv)
        self.assertEqual(r["source"], "baseline")
        self.note(r, "믿을 수 없습니다")

    def test_exe_가_낮으면_받지_않는다(self):
        srv = self.serve(self.release("v1", min_exe=5))
        self.env.set_bundle(exe_build=2)
        r = self.run_against(srv)
        self.assertEqual(r["source"], "baseline")
        self.note(r, "더 새로운 exe")
        self.assertFalse(os.path.exists(os.path.join(self.env.code_dir, "launcher")))       # 파일은 받지도 않았다
        self.env.set_bundle(exe_build=5)
        self.assertEqual(self.run_against(srv)["main"], "v1")

    def test_exe_에_든_코드보다_낮은_서버_버전은_받지_않는다(self):
        srv = self.serve(self.release("v1.0.0"))
        self.env.set_bundle(version="v2.0.0")
        r = self.run_against(srv)
        self.assertEqual(r["source"], "baseline")
        self.note(r, "exe 에 든 코드보다 낮습니다")
        self.assertFalse(os.path.exists(os.path.join(self.env.code_dir, "launcher")))


class OldServerTests(CodeUpdateCase):
    def test_코드_채널이_없는_새_서버는_조용히_건너뛴다(self):
        srv = self.serve()
        r = self.run_against(srv)
        self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))
        self.quiet(r)
        self.assertFalse(os.path.exists(self.env.code_dir))

    def test_channel_을_무시하는_옛_서버는_조용히_건너뛴다(self):
        """옛 서버는 channel 을 모르고 클라이언트 목록 정보를 내준다. 런처는 응답에 channel 이 되돌아오지 않은 것으로 알아챈다."""
        files = {"client/__main__.py": b"x"}
        with tempfile.TemporaryDirectory() as root:
            for rel, data in files.items():
                os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
                with open(os.path.join(root, rel), "wb") as f:
                    f.write(data)
            data, sig = manifest.sign(manifest.build(root, "v1", "c"), self.env.secret)
        srv = self.serve(updates_store=updates.UpdateStore(data, sig, files))
        original = srv.server.hub._on_update

        def old_server(conn, mtype, msg, rid, now):
            return original(conn, mtype, {k: v for k, v in msg.items() if k != "channel"}, rid, now)

        srv.on_loop(lambda: setattr(srv.server.hub, "_on_update", old_server))
        r = self.run_against(srv)
        self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))
        self.quiet(r)
        self.assertFalse(os.path.exists(os.path.join(self.env.code_dir, "launcher")))

    def test_옛_서버여도_이미_받은_코드는_쓴다(self):
        srv = self.serve(self.release("v1"))
        self.run_against(srv)
        self.swap(srv, None)
        self.assertEqual(self.run_against(srv)["main"], "v1")

    def test_옛_런처의_클라이언트_업데이트는_코드_채널이_있어도_그대로(self):
        """channel 을 모르는 런처(이미 나간 exe)는 코드 파일을 보지 못하고 클라이언트 목록만 받는다."""
        client = {"client/__main__.py": b"print('client')\n", "sim/race.py": b"s", "sdk/b.py": b"b", "common/wire.py": b"w"}
        with tempfile.TemporaryDirectory() as root:
            for rel, data in client.items():
                os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
                with open(os.path.join(root, rel), "wb") as f:
                    f.write(data)
            data, sig = manifest.sign(manifest.build(root, "v5", "c"), self.env.secret)
        srv = self.serve(self.release("v1"), updates_store=updates.UpdateStore(data, sig, client))
        install = os.path.join(self.tmp.name, "install")
        conn = UpdateConnection("127.0.0.1", srv.port, "", tls=False)            # channel 을 안 보내는 기본 연결 = 옛 런처
        self.addCleanup(conn.close)
        result = updater.sync(conn, install, self.env.public)
        self.assertEqual(result.version, "v5")
        self.assertEqual(sorted(os.listdir(install)), ["client", "common", "manifest.json", "manifest.sig", "sdk", "sim"])   # launcher/ 는 없다


class TlsTests(CodeUpdateCase):
    @NEEDS_OPENSSL
    def test_지문이_맞으면_받고_틀리면_받지_않는다(self):
        srv = self.serve(self.release("v1"), tls=True)
        bad = self.env.run("--server", f"127.0.0.1:{srv.port}", "--fingerprint", "0" * 64, commit=0)
        self.assertEqual(bad["source"], "baseline")
        self.note(bad, "[보안 경고]")
        self.assertFalse(os.path.exists(os.path.join(self.env.code_dir, "launcher")))
        good = self.env.run("--server", f"127.0.0.1:{srv.port}", "--fingerprint", srv.fingerprint, commit=0)
        self.assertEqual((good["source"], good["main"]), ("disk", "v1"))


class ClientLaunchFlowTests(CodeUpdateCase):
    """받아 둔 코드로 실제 `launcher.__main__` 이 도는지: 디스크의 launcher 가 클라이언트 프로그램 파일 업데이트까지 한다."""

    def child_env(self):
        """받아 둔 코드(code/)와 저장소 루트(common)만 import 경로에 주는 최소 환경. 윈도우의 자식 프로세스는 SYSTEMROOT 가 없으면 소켓을 못 쓴다(WinError 10106)."""
        env = {"PATH": os.environ.get("PATH", ""),
               "PYTHONPATH": os.pathsep.join([self.env.code_dir, os.path.dirname(os.path.dirname(os.path.abspath(support.__file__)))])}
        if os.environ.get("SYSTEMROOT"):
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        return env

    def test_디스크의_launcher_로_클라이언트_업데이트가_된다(self):
        import subprocess
        import sys
        client = {"client/__main__.py": b"print('client')\n", "sim/race.py": b"s", "sdk/b.py": b"b", "common/wire.py": b"w"}
        with tempfile.TemporaryDirectory() as root:
            for rel, data in client.items():
                os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
                with open(os.path.join(root, rel), "wb") as f:
                    f.write(data)
            data, sig = manifest.sign(manifest.build(root, "v5", "c"), self.env.secret)
        srv = self.serve(self.release("v1"), updates_store=updates.UpdateStore(data, sig, client))
        self.run_against(srv)                                                   # 코드 받기
        key = os.path.join(self.tmp.name, "pub.txt")
        with open(key, "w", encoding="ascii") as f:
            f.write(self.env.public.hex() + "\n")
        install = os.path.join(self.tmp.name, "app")
        # 디스크의 launcher 패키지를 -m 으로 실행한다(받은 코드가 실제로 도는지). cwd 와 PYTHONPATH 는 디스크의 code 폴더만 준다.
        r = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "launcher", "--server", f"127.0.0.1:{srv.port}", "--no-tls", "--install-dir", install,
                            "--config-dir", os.path.join(self.tmp.name, "cfg2"), "--public-key-file", key, "--no-launch"],
                           capture_output=True, env=self.child_env(), cwd=self.env.code_dir, timeout=120)
        out = r.stdout.decode("utf-8", "replace")
        self.assertEqual(r.returncode, 0, out + r.stderr.decode("utf-8", "replace"))
        self.assertIn("업데이트했습니다", out)
        where = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", "import launcher; print(launcher.__file__, launcher.CODE)"], capture_output=True,
                               env=self.child_env(), cwd=self.env.code_dir, timeout=60).stdout.decode().split()
        self.assertTrue(os.path.realpath(where[0]).startswith(os.path.realpath(self.env.code_dir)) and where[1] == "v1", where)   # 위 실행이 쓴 launcher 는 받아 둔 코드다
        self.assertTrue(os.path.exists(os.path.join(install, "client", "__main__.py")))


class MachineServerReleaseLayoutTests(CodeUpdateCase):
    """deploy.sh 가 만드는 릴리스 폴더(`update/` 와 `update-code/`)를 실제 `machine_server.py --update-dir` 가 읽어서 두 채널을 내주는지."""

    def make_release(self, version="v1"):
        from launcher import make_update
        update_code = self.env.release(version)
        root = os.path.dirname(update_code)                                      # CodeEnv.release 가 만든 릴리스 폴더(launcher/, tools/launcher_gui/, update-code/)
        for rel, data in {"client/__main__.py": b"print('c')\n", "sim/race.py": b"s", "sdk/b.py": b"b", "common/wire.py": b"w"}.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "wb") as f:
                f.write(data)
        make_update.build(root, version, "c-" + version, self.env.key)
        shutil.rmtree(os.path.join(root, "tools"))                              # deploy.sh 는 묶음을 만든 뒤 tools/ 를 지운다: 서버는 update-code/files 만 읽는다
        return root

    def start(self, root):
        from test_shutdown import _start_cli
        proc, port, lines, data_dir = _start_cli(args=["--update-dir", root, "--worker-socket", os.path.join(self.tmp.name, "no-worker.sock")])
        self.addCleanup(shutil.rmtree, data_dir, True)
        self.addCleanup(proc.stdout.close)

        def stop():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(10)
                except Exception:
                    proc.kill()
        self.addCleanup(stop)
        self.assertIsNotNone(port, "".join(lines))
        return port, "".join(lines)

    def test_두_채널을_모두_내준다(self):
        port, log = self.start(self.make_release())
        self.assertRegex(log, r"\[UPDATE\] 제공: v1 \(\d+개 파일")
        self.assertRegex(log, r"\[UPDATE\] 런처 코드 제공: v1 \(\d+개 파일")
        r = self.env.run("--server", f"127.0.0.1:{port}", "--no-tls", commit=0)
        self.assertEqual((r["source"], r["main"]), ("disk", "v1"))
        self.note(r, "(처음) -> v1")

    def test_코드_묶음이_깨져도_서버와_클라이언트_업데이트는_계속_뜬다(self):
        root = self.make_release()
        os.remove(os.path.join(root, "update-code", "files", "launcher", "updater.py"))
        port, log = self.start(root)
        self.assertIn("[WARNING] 런처 코드 업데이트 파일을 읽지 못해 제공하지 않습니다", log)
        self.assertRegex(log, r"\[UPDATE\] 제공: v1")
        self.assertNotIn("런처 코드 제공", log)
        r = self.env.run("--server", f"127.0.0.1:{port}", "--no-tls")
        self.assertEqual(r["source"], "baseline")
        self.quiet(r)

    def test_코드_묶음이_없는_릴리스는_코드_채널만_끈다(self):
        """옛 태그로 되돌린 경우(launcher/bootstrap.py 가 없던 때의 릴리스)."""
        root = self.make_release()
        shutil.rmtree(os.path.join(root, "update-code"))
        port, log = self.start(root)
        self.assertRegex(log, r"\[UPDATE\] 제공: v1")
        self.assertNotIn("런처 코드", log)
        self.quiet(self.env.run("--server", f"127.0.0.1:{port}", "--no-tls"))


if __name__ == "__main__":
    unittest.main()
