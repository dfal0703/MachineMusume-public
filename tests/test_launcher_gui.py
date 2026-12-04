"""게임 런처(tools/launcher_gui)의 일하는 쪽(Backend)을 실제 서버 코드와 붙여서 본다: 실행 환경 풀기, 업데이트, 오프라인, 변조, 실행 전 검증, 게임 실행.
창(tkinter)은 따로 짧게 본다(없으면 건너뛴다). 실행: python3 -m unittest discover -s tests -p "test_launcher_gui.py" """
import json
import os
import sys
import tempfile
import unittest
import zipfile

import support
from support import RunningServer
from hub import Config

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "tools"))

from launcher import __main__ as launcher_main  # noqa: E402
from launcher import ed25519, make_runtime, runtime  # noqa: E402
from launcher_gui import app as gui  # noqa: E402
from launcher_gui import core  # noqa: E402
from test_launcher_cli import FAKE_CLIENT, FILES, PUBLIC, make_store  # noqa: E402

# 가짜 클라이언트가 MM_SERVER, MM_FINGERPRINT 도 표식 파일에 적게 한다
GUI_FILES = dict(FILES, **{"client/__main__.py": FAKE_CLIENT.replace('"pythonpath_leaked"', '"mm_server": os.environ.get("MM_SERVER"), "mm_fp": os.environ.get("MM_FINGERPRINT"), "pythonpath_leaked"').encode()})


class GuiBackendCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        self.app_dir, self.cfg_dir = os.path.join(t, "app"), os.path.join(t, "cfg")
        self.mark = os.path.join(t, "mark.jsonl")
        self.keyfile = os.path.join(t, "pub.txt")
        with open(self.keyfile, "w") as f:
            f.write(PUBLIC.hex())
        self.runtime_zip = os.path.join(t, "runtime.zip")
        with zipfile.ZipFile(self.runtime_zip, "w") as z:
            z.writestr("python.exe", b"MZ")
            z.writestr("Lib/x.py", b"1")
        old = os.environ.get("MM_TEST_MARK")
        os.environ["MM_TEST_MARK"] = self.mark
        self.addCleanup(lambda: os.environ.pop("MM_TEST_MARK", None) if old is None else os.environ.__setitem__("MM_TEST_MARK", old))

    def serve(self, store=None):
        srv = RunningServer(Config(max_conns_per_addr=64, max_conns=128, max_errors=1000), tls=False, updates=store or make_store(GUI_FILES)).start()
        self.addCleanup(srv.stop)
        return srv

    def options(self, addr, *extra, keyfile=None, with_runtime=True):
        argv = ["--no-tls", "--install-dir", self.app_dir, "--config-dir", self.cfg_dir, "--public-key-file", keyfile or self.keyfile, "--timeout", "3", *extra]
        if addr:
            argv += ["--server", addr]
        opts = gui.Options(argv)
        if with_runtime:
            opts.runtime_zip, opts.runtime_id = self.runtime_zip, core.file_id(self.runtime_zip)
        return opts

    def backend(self, srv=None, *extra, keyfile=None, with_runtime=True, server=None):
        events = []
        addr = server if server is not None else (f"127.0.0.1:{srv.port}" if srv else "")
        return gui.Backend(self.options(addr, *extra, keyfile=keyfile, with_runtime=with_runtime), lambda *e: events.append(e)), events

    @staticmethod
    def kinds(events):
        return [e[0] for e in events]


class PrepareTests(GuiBackendCase):
    def test_처음_실행하면_실행_환경을_풀고_업데이트하고_준비된다(self):
        b, ev = self.backend(self.serve())
        b.prepare()
        self.assertEqual(ev[-1], ("ready", "v1.0.0"), ev[-3:])
        self.assertTrue(os.path.isfile(os.path.join(self.app_dir, "runtime", "python.exe")))
        for rel in GUI_FILES:
            self.assertTrue(os.path.isfile(os.path.join(self.app_dir, *rel.split("/"))), rel)
        progress = [e[1] for e in ev if e[0] == "progress"]
        self.assertIn(None, progress, "확인하는 동안은 막대가 흐른다")
        self.assertEqual(progress[-1], 1.0)
        self.assertTrue(any(e[0] == "status" and "실행 환경" in e[1] for e in ev))
        with open(os.path.join(self.cfg_dir, "launcher.json")) as f:
            self.assertEqual(json.load(f)["install_dir"], os.path.abspath(self.app_dir), "글자 런처와 같은 설정 파일에 저장된다")

    def test_두_번째는_실행_환경을_다시_풀지_않는다(self):
        srv = self.serve()
        self.backend(srv)[0].prepare()
        b, ev = self.backend(srv)
        marker = os.path.join(self.app_dir, "runtime", "python.exe")
        before = os.stat(marker).st_mtime_ns
        b.prepare()
        self.assertEqual(ev[-1][0], "ready")
        self.assertEqual(os.stat(marker).st_mtime_ns, before)
        self.assertFalse(any(e[0] == "status" and "실행 환경" in e[1] for e in ev))
        self.assertTrue(any(e[0] == "log" and "최신 버전입니다" in e[1] for e in ev))

    def test_exe_의_runtime_이_바뀌면_다시_푼다(self):
        srv = self.serve()
        self.backend(srv)[0].prepare()
        with zipfile.ZipFile(self.runtime_zip, "w") as z:
            z.writestr("python.exe", b"MZ2")
        b, ev = self.backend(srv)
        b.prepare()
        self.assertEqual(ev[-1][0], "ready")
        with open(os.path.join(self.app_dir, "runtime", "python.exe"), "rb") as f:
            self.assertEqual(f.read(), b"MZ2")

    def test_서버_주소가_없으면_입력을_요청한다(self):
        b, ev = self.backend(None)
        b.prepare()
        self.assertEqual(self.kinds(ev), ["need_server"])
        self.assertFalse(os.path.exists(self.app_dir))

    def test_묶음에_든_기본_서버를_쓴다(self):
        srv = self.serve()
        b, ev = self.backend(None)
        b.opts.defaults = {"server": f"127.0.0.1:{srv.port}"}
        b.server = b.opts.server()
        b.prepare()
        self.assertEqual(ev[-1][0], "ready")

    def test_서버_주소가_틀리면_실패한다(self):
        b, ev = self.backend(server="not a server")
        b.prepare()
        self.assertEqual(ev[-1][0], "failed")
        self.assertIn("설정", ev[-1][1])

    def test_서명이_맞지_않는_서버는_믿지_않고_설치하지_않는다(self):
        other = os.path.join(self.tmp.name, "other.txt")
        with open(other, "w") as f:
            f.write(ed25519.public_key(bytes(range(7, 39))).hex())
        b, ev = self.backend(self.serve(), keyfile=other)
        b.prepare()
        self.assertEqual(ev[-1][0], "failed")
        self.assertIn("믿을 수 없", ev[-1][1])
        self.assertNotIn("ready", self.kinds(ev))
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, "client")))

    def test_서버가_꺼져_있어도_설치된_것이_온전하면_준비된다(self):
        srv = self.serve()
        self.backend(srv)[0].prepare()
        b, ev = self.backend(server="127.0.0.1:1")                      # 닿지 않는 서버
        b.prepare()
        self.assertEqual(ev[-1], ("ready", "v1.0.0"))
        self.assertTrue(any(e[0] == "log" and "업데이트하지 못했습니다" in e[1] for e in ev))

    def test_서버가_꺼져_있고_설치가_변조됐으면_실패한다(self):
        srv = self.serve()
        self.backend(srv)[0].prepare()
        with open(os.path.join(self.app_dir, "sim", "race.py"), "ab") as f:
            f.write(b"evil")
        b, ev = self.backend(server="127.0.0.1:1")
        b.prepare()
        self.assertEqual(ev[-1][0], "failed")
        self.assertNotIn("ready", self.kinds(ev))

    def test_고쳐진_파일은_복구된다(self):
        srv = self.serve()
        self.backend(srv)[0].prepare()
        path = os.path.join(self.app_dir, "sim", "race.py")
        with open(path, "ab") as f:
            f.write(b"evil")
        b, ev = self.backend(srv)
        b.prepare()
        self.assertEqual(ev[-1][0], "ready")
        self.assertEqual(os.path.getsize(path), 40000)

    def test_내장된_runtime_이_없으면_런처에_맡긴다(self):
        """개발 환경(exe 가 아님): 내장된 runtime 이 없어도 업데이트는 된다."""
        b, ev = self.backend(self.serve(), with_runtime=False)
        b.prepare()
        self.assertEqual(ev[-1][0], "ready")
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, "runtime")))

    def test_깨진_runtime_zip_은_실패로_알린다(self):
        with open(self.runtime_zip, "wb") as f:
            f.write(b"broken")
        b, ev = self.backend(self.serve())
        b.prepare()
        self.assertEqual(ev[-1][0], "failed")
        self.assertIn("실행 환경", ev[-1][1])


class ServerAddressHidingTests(GuiBackendCase):
    """서버 주소는 화면, 로그, 파일, 프로세스 환경에 그대로 드러내지 않는다."""

    HOST = "203.0.113.5:7979"

    def test_exe_에_든_기본_주소는_가려서_들어_있고_읽을_수_있다(self):
        from launcher_gui import addrcode
        opts = self.options("")
        opts.defaults = {"server_enc": addrcode.encode(self.HOST)}
        self.assertEqual(opts.default_server(), self.HOST)
        self.assertEqual(opts.server(), self.HOST)

    def test_옛_exe_의_평문_기본_주소도_읽는다(self):
        opts = self.options("")
        opts.defaults = {"server": self.HOST}
        self.assertEqual(opts.server(), self.HOST)

    def test_깨진_기본_주소는_빈_글이다(self):
        opts = self.options("")
        opts.defaults = {"server_enc": "mm1.%%%", "server": self.HOST}
        self.assertEqual(opts.default_server(), "", "가린 값이 깨졌다고 평문으로 되돌아가지 않는다")

    def test_주소의_우선순위는_명령행_저장한_것_기본값_순이다(self):
        from launcher_gui import addrcode
        opts = self.options("")
        opts.defaults = {"server_enc": addrcode.encode("198.51.100.1:1")}
        self.assertEqual(opts.server(), "198.51.100.1:1")
        core.save_server(self.cfg_dir, "198.51.100.2:2")
        self.assertEqual(opts.server(), "198.51.100.2:2")
        self.assertEqual(self.options("198.51.100.3:3").server(), "198.51.100.3:3")

    def test_launcher_json_의_평문_주소는_더_읽지_않는다(self):
        os.makedirs(self.cfg_dir, exist_ok=True)
        with open(os.path.join(self.cfg_dir, "launcher.json"), "w", encoding="utf-8") as f:
            json.dump({"server": self.HOST}, f)
        self.assertEqual(self.options("").server(), "", "옛 평문 주소는 Backend 가 지우고 가려서 옮긴다")

    def test_옛_평문_주소는_Backend_를_만들면_가려서_옮기고_지운다(self):
        domain = "server.example.test:7979"                      # IP 모양이 아닌 주소만 옮긴다(IP 모양은 아래 시험대로 청소가 지운다)
        os.makedirs(self.cfg_dir, exist_ok=True)
        with open(os.path.join(self.cfg_dir, "launcher.json"), "w", encoding="utf-8") as f:
            json.dump({"server": domain, "tls": True}, f)
        b, _ = self.backend(None)
        self.assertEqual(b.server, domain, "사람이 저장해 둔 주소는 잃지 않는다")
        with open(os.path.join(self.cfg_dir, "launcher.json"), encoding="utf-8") as f:
            self.assertNotIn("example.test", f.read())

    def test_옛_IP_는_Backend_를_만들_때_먼저_지워서_이번_실행부터_쓰지_않는다(self):
        """청소가 hide_saved_server 보다 먼저 돌지 않으면 옛 IP 가 server.mm 으로 옮겨져 그 한 번의 실행이 그 IP 로 접속한다(S-36)."""
        os.makedirs(self.cfg_dir, exist_ok=True)
        with open(os.path.join(self.cfg_dir, "launcher.json"), "w", encoding="utf-8") as f:
            json.dump({"server": self.HOST, "tls": True}, f)
        b, ev = self.backend(None)
        self.assertEqual(b.server, "", "옛 IP 는 이번 실행에 쓰이지 않는다")
        self.assertEqual(core.load_saved_server(self.cfg_dir), "", "server.mm 으로 옮겨지지 않았다")
        self.assertFalse(os.path.exists(os.path.join(self.cfg_dir, core.SERVER_FILE)))
        with open(os.path.join(self.cfg_dir, "launcher.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertNotIn("server", saved)
        self.assertEqual(saved.get("tls"), True, "다른 설정은 그대로다")
        notes = [e[1] for e in ev if e[0] == "log" and "옛 서버 IP 흔적을 지웠습니다" in e[1]]
        self.assertEqual(len(notes), 1, ev)
        self.assertIn("launcher.json", notes[0])
        self.assertNotIn("203.0.113.5", " ".join(str(x) for e in ev for x in e), "알림에도 주소는 없다")

    def test_옛_IP_가_가려서_저장돼_있어도_Backend_를_만들면_지운다(self):
        core.save_server(self.cfg_dir, self.HOST)
        self.assertEqual(core.load_saved_server(self.cfg_dir), self.HOST)
        b, ev = self.backend(None)
        self.assertEqual(b.server, "")
        self.assertFalse(os.path.exists(os.path.join(self.cfg_dir, core.SERVER_FILE)))
        self.assertTrue(any(e[0] == "log" and "server.mm" in e[1] for e in ev), ev)

    def test_지울_것이_없으면_청소_알림도_없다(self):
        b, ev = self.backend(None)
        self.assertFalse(any("옛 서버 IP" in str(e) for e in ev), ev)

    def test_업데이트가_끝나도_launcher_json_에_주소가_남지_않는다(self):
        srv = self.serve()
        b, ev = self.backend(srv)
        b.prepare()
        self.assertEqual(ev[-1][0], "ready")
        with open(os.path.join(self.cfg_dir, "launcher.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertNotIn("server", saved, "run() 이 적은 주소를 지운다")
        self.assertIn("install_dir", saved)

    def test_화면과_로그에_보내는_글은_서버_주소를_가린다(self):
        b, ev = self.backend(None, server=self.HOST)
        b.log("서버 203.0.113.5:7979 에서 최신 버전을 확인합니다.")
        b.emit("status", "서버 203.0.113.5 에 연결할 수 없습니다")
        b.emit("failed", "업데이트하지 못했습니다: [Errno 10060] 203.0.113.5:7979")
        b.emit("game_ended", None, "[실행하지 않음] 203.0.113.5 로 확인")
        b.emit("progress", 0.5)
        b.emit("ready", "v1.0.0")
        text = repr(ev)
        self.assertNotIn("203.0.113.5", text)
        self.assertEqual([e[0] for e in ev], ["log", "status", "failed", "game_ended", "progress", "ready"])
        self.assertEqual((ev[-2], ev[-1]), (("progress", 0.5), ("ready", "v1.0.0")), "글이 아닌 값은 그대로")
        self.assertIn("최신 버전을 확인합니다", ev[0][1], "주소만 가린다")

    def test_주소를_모르는_IPv4도_로그에서_가린다(self):
        b, ev = self.backend(None, server="example.com:7979")
        b.log("연결 198.51.100.9:7979 실패")
        self.assertNotIn("198.51.100.9", repr(ev))

    def test_포트를_모르는_주소를_가려도_런처가_붙인_포트가_남지_않는다(self):
        """exe 를 `-Server 도메인` 으로 만들면(포트 없이) 런처가 기본 포트를 붙인 `도메인:포트` 에서 주소만 가려져 `(서버 주소):포트` 가 화면에 남았다."""
        b, ev = self.backend(None, server="game.example.test")
        line = "서버 game.example.test:7979 에서 최신 버전을 확인합니다."
        b.log(line)
        b.emit("status", line)
        b.emit("failed", "실패: game.example.test:7979 에 연결하지 못했습니다")
        text = " ".join(str(x) for e in ev for x in e)
        self.assertNotIn("7979", text)
        self.assertNotIn("game.example.test", text)
        self.assertIn("서버 (서버 주소) 에서 최신 버전을 확인합니다.", text)

    def test_같은_PC의_개발용_서버는_가리지_않는다(self):
        srv = self.serve()
        b, ev = self.backend(srv)
        b.prepare()
        self.assertTrue(any("127.0.0.1" in e[1] for e in ev if e[0] == "log"))

    def test_클라이언트에는_가린_주소를_넘긴다(self):
        from unittest import mock
        from launcher_gui import addrcode
        captured = {}

        def fake_call(argv, cwd=None, env=None, creationflags=0):
            captured.update(env=env, argv=argv)
            return 0
        with mock.patch.dict(os.environ, {"MM_SERVER": "stale.example.com", "MM_SERVER_ENC": "mm1.stale", "MM_FINGERPRINT": "e" * 64, "MM_FINGERPRINT_ENC": "mm1.stale"}), \
                mock.patch.object(gui.subprocess, "call", fake_call):
            gui.launch_client(self.app_dir, "python", server=self.HOST, fingerprint="f" * 64)
        env = captured["env"]
        self.assertNotIn("MM_SERVER", env, "프로세스 환경에 평문 주소를 두지 않는다")
        self.assertNotIn("203.0.113.5", repr(env))
        self.assertEqual(addrcode.decode(env["MM_SERVER_ENC"]), self.HOST)
        self.assertNotIn("MM_FINGERPRINT", env, "프로세스 환경에 평문 지문을 두지 않는다 (옛 값도 지운다)")
        self.assertNotIn("f" * 64, repr(env))
        self.assertEqual(addrcode.decode(env["MM_FINGERPRINT_ENC"]), "f" * 64)

    def test_같은_PC의_개발용_서버만_평문으로_넘긴다(self):
        from unittest import mock
        captured = {}
        with mock.patch.object(gui.subprocess, "call", lambda argv, cwd=None, env=None, creationflags=0: captured.update(env=env) or 0):
            gui.launch_client(self.app_dir, "python", server="127.0.0.1:7979")
        self.assertEqual(captured["env"]["MM_SERVER"], "127.0.0.1:7979")
        self.assertNotIn("MM_SERVER_ENC", captured["env"])

    def test_같은_PC의_개발용_서버의_지문도_평문으로_넘긴다(self):
        from unittest import mock
        captured = {}
        with mock.patch.object(gui.subprocess, "call", lambda argv, cwd=None, env=None, creationflags=0: captured.update(env=env) or 0):
            gui.launch_client(self.app_dir, "python", server="127.0.0.1:7979", fingerprint="f" * 64)
        self.assertEqual(captured["env"]["MM_FINGERPRINT"], "f" * 64)
        self.assertNotIn("MM_FINGERPRINT_ENC", captured["env"])

    def test_서버가_없으면_주소_환경변수를_지운다(self):
        from unittest import mock
        captured = {}
        with mock.patch.dict(os.environ, {"MM_SERVER": "stale.example.com", "MM_SERVER_ENC": "mm1.stale"}), \
                mock.patch.object(gui.subprocess, "call", lambda argv, cwd=None, env=None, creationflags=0: captured.update(env=env) or 0):
            gui.launch_client(self.app_dir, "python")
        self.assertNotIn("MM_SERVER", captured["env"])
        self.assertNotIn("MM_SERVER_ENC", captured["env"])
        self.assertNotIn("MM_FINGERPRINT_ENC", captured["env"])


class FingerprintHidingTests(GuiBackendCase):
    """서버 인증서 지문도 주소처럼 화면, 로그, 파일, 프로세스 환경에 그대로 드러내지 않는다 (지문으로 인터넷 스캔 기록에서 서버를 찾을 수 있다)."""

    FP = "ab" * 32
    EXE_FP = "cd" * 32

    def write_launcher_json(self, **data):
        os.makedirs(self.cfg_dir, exist_ok=True)
        with open(os.path.join(self.cfg_dir, "launcher.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def read_launcher_json(self):
        with open(os.path.join(self.cfg_dir, "launcher.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_exe_에_가려서_든_기본_지문을_읽는다(self):
        from launcher_gui import addrcode
        opts = self.options("")
        opts.defaults = {"fingerprint_enc": addrcode.encode(self.EXE_FP.upper())}
        self.assertEqual(opts.default_fingerprint(), self.EXE_FP, "소문자로 읽는다")

    def test_옛_exe_의_평문_기본_지문도_읽는다(self):
        opts = self.options("")
        opts.defaults = {"fingerprint": self.EXE_FP}
        self.assertEqual(opts.default_fingerprint(), self.EXE_FP)

    def test_깨진_기본_지문은_빈_글이다(self):
        opts = self.options("")
        opts.defaults = {"fingerprint_enc": "mm1.%%%", "fingerprint": self.EXE_FP}
        self.assertEqual(opts.default_fingerprint(), "", "가린 값이 깨졌다고 평문으로 되돌아가지 않는다")
        opts.defaults = {"fingerprint_enc": 5}
        self.assertEqual(opts.default_fingerprint(), "")

    def test_지문의_우선순위는_명령행_exe_기본값_저장한_것_순이다(self):
        from launcher_gui import addrcode
        core.save_fingerprint(self.cfg_dir, self.FP)
        opts = self.options("")
        self.assertEqual(opts.fingerprint(), self.FP, "exe 에 든 것이 없으면 가려서 저장한 것")
        opts.defaults = {"fingerprint_enc": addrcode.encode(self.EXE_FP)}
        self.assertEqual(opts.fingerprint(), self.EXE_FP)
        self.assertEqual(self.options("", "--fingerprint", "ef" * 32).fingerprint(), "ef" * 32)

    def test_launcher_json_의_평문_지문은_더_읽지_않는다(self):
        self.write_launcher_json(fingerprint=self.FP)
        self.assertEqual(self.options("").fingerprint(), "", "옛 평문 지문은 Backend 가 지우고 가려서 옮긴다")

    def test_런처에_넘기는_인자에_저장한_지문이_들어_간다(self):
        core.save_fingerprint(self.cfg_dir, self.FP)
        argv = self.options("").run_argv("127.0.0.1:1", self.app_dir)
        self.assertEqual(argv[argv.index("--fingerprint") + 1], self.FP, "launcher.json 에 평문이 없어도 같은 지문으로 접속한다")

    def test_옛_평문_지문은_Backend_를_만들면_가려서_옮기고_지운다(self):
        self.write_launcher_json(fingerprint=self.FP, tls=True)
        b, _ = self.backend(None)
        self.assertEqual(core.load_saved_fingerprint(self.cfg_dir), self.FP, "사람이 정해 둔 지문은 잃지 않는다")
        saved = self.read_launcher_json()
        self.assertNotIn("fingerprint", saved)
        self.assertEqual(saved.get("tls"), True, "다른 설정은 그대로다")
        with open(os.path.join(self.cfg_dir, "launcher.json"), encoding="utf-8") as f:
            self.assertNotIn(self.FP, f.read())

    def test_업데이트가_끝나도_launcher_json_에_지문이_남지_않는다(self):
        srv = self.serve()
        b, ev = self.backend(srv)
        b.prepare()
        self.assertEqual(ev[-1][0], "ready")
        self.assertNotIn("fingerprint", self.read_launcher_json(), "run() 이 적은 평문 지문을 창이 지웠다")

    def test_화면과_로그에_보내는_글은_지문을_가린다(self):
        b, ev = self.backend(None)
        b.log(f"지문이 다릅니다: {self.FP}")
        b.emit("status", self.FP.upper())
        b.emit("failed", f"실패 ({self.FP})")
        self.assertNotIn(self.FP, " ".join(str(x) for e in ev for x in e).lower())
        self.assertTrue(any("(지문)" in str(e) for e in ev))

    def test_실행할_때_클라이언트에는_run_이_쓴_지문을_넘긴다(self):
        """launcher.json 에 지문이 없어도(창이 지웠다) 가려서 저장한 지문으로 접속했으면 그 지문을, 아무것도 없으면 런처의 기본 지문을 클라이언트에 넘긴다."""
        from unittest import mock
        srv = self.serve()
        core.save_fingerprint(self.cfg_dir, self.FP)
        b, ev = self.backend(srv)
        b.prepare()
        self.assertEqual(ev[-1][0], "ready", ev[-3:])
        saved = self.read_launcher_json()
        self.assertNotIn("fingerprint", saved)
        self.write_launcher_json(**dict(saved, tls=True))                      # TLS 서버에 접속한 것처럼 (이 시험 서버는 TLS 가 없다)
        orig = launcher_main.find_python
        launcher_main.find_python = lambda install_dir, explicit=None: sys.executable
        self.addCleanup(lambda: setattr(launcher_main, "find_python", orig))
        captured = {}

        def fake_launch(install_dir, python, server=None, fingerprint=None):
            captured["fingerprint"] = fingerprint
            return 0
        with mock.patch.object(gui, "launch_client", fake_launch):
            b.play()
            self.assertEqual(captured["fingerprint"], self.FP)
            os.remove(core.fingerprint_file(self.cfg_dir))                     # 저장한 지문도 없으면 런처의 기본 지문(run() 이 쓴 것)
            b.play()
            self.assertEqual(captured["fingerprint"], launcher_main.config.DEFAULT_FINGERPRINT)
        self.assertEqual(ev[-1][0], "game_ended", ev)


class PlayTests(GuiBackendCase):
    def prepared(self):
        srv = self.serve()
        b, ev = self.backend(srv)
        b.prepare()
        self.assertEqual(ev[-1][0], "ready")
        ev.clear()
        orig = launcher_main.find_python
        launcher_main.find_python = lambda install_dir, explicit=None: sys.executable        # 실제 runtime 은 크다: 시험은 지금 파이썬으로 가짜 클라이언트를 돌린다
        self.addCleanup(lambda: setattr(launcher_main, "find_python", orig))
        return b, ev, srv

    def test_게임_실행(self):
        b, ev, srv = self.prepared()
        b.play()
        self.assertEqual(self.kinds(ev), ["log", "game_started", "game_ended"])
        self.assertEqual(ev[-1], ("game_ended", 7, ""), "가짜 클라이언트의 종료 코드")
        with open(self.mark) as f:
            run = json.loads(f.readline())
        self.assertEqual((run["cwd"], run["no_bytecode"], run["no_user_site"], run["ignore_env"]), (os.path.abspath(self.app_dir), 1, 1, 1))
        self.assertEqual((run["mm_server"], run["mm_fp"]), (f"127.0.0.1:{srv.port}", None), "클라이언트 로그인 화면의 서버 주소(TLS 가 없으면 지문은 넘기지 않는다)")

    def test_실행_직전에_변조를_다시_검사한다(self):
        """준비된 뒤에 파일이 바뀌면(창을 열어 둔 사이) 실행하지 않는다."""
        b, ev, _ = self.prepared()
        with open(os.path.join(self.app_dir, "common", "wire.py"), "ab") as f:
            f.write(b"x")
        b.play()
        self.assertEqual(self.kinds(ev), ["game_ended"])
        self.assertIsNone(ev[-1][1])
        self.assertIn("실행하지 않음", ev[-1][2])
        self.assertFalse(os.path.exists(self.mark), "클라이언트는 실행되지 않았다")

    def test_실행_환경이_없으면_알린다(self):
        b, ev, _ = self.prepared()
        launcher_main.find_python = lambda install_dir, explicit=None: None
        b.play()
        self.assertEqual(ev[-1][0], "game_ended")
        self.assertIsNone(ev[-1][1])
        self.assertIn("실행 환경", ev[-1][2])


class RuntimeVerifyTests(GuiBackendCase):
    """서버 PC 의 실행 환경 검증(S-14)과 창의 맞물림: 종료 코드 6 -> zip 에서 다시 풀고 한 번 더, 실행 직전에도 확인."""

    def setUp(self):
        super().setUp()
        import io
        from unittest import mock
        key = os.path.join(self.tmp.name, "rt.key")
        from test_launcher_cli import SECRET
        with open(key, "w") as f:
            f.write(SECRET.hex() + chr(10))
        listing, out = os.path.join(self.tmp.name, "list.json"), os.path.join(self.tmp.name, "rtout")
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(make_runtime.main(["list", self.runtime_zip, "--id", "rt-gui", "--out", listing]), 0)
            self.assertEqual(make_runtime.main(["sign", listing, "--key", key, "--out-dir", out]), 0)
        self.manifest = os.path.join(out, runtime.MANIFEST_NAME)
        self.rt = os.path.join(self.app_dir, "runtime")

    def prepare(self, srv, zip_path=None):
        b, ev = self.backend(srv, "--runtime-manifest", self.manifest)
        if zip_path:
            b.opts.runtime_zip = zip_path
        b.prepare()
        return b, ev

    def test_목록과_같은_runtime_은_확인하고_준비된다(self):
        b, ev = self.prepare(self.serve())
        self.assertEqual(ev[-1][0], "ready", ev[-3:])
        self.assertTrue(any(e[0] == "log" and "rt-gui" in e[1] and "확인했습니다" in e[1] for e in ev))

    def test_망가진_runtime_은_zip_에서_다시_풀고_고쳐진다(self):
        srv = self.serve()
        self.prepare(srv)
        with open(os.path.join(self.rt, "Lib", "x.py"), "w") as f:                 # python.exe 는 그대로 둔다 (없으면 창이 설치부터 다시 한다)
            f.write("evil")
        with open(os.path.join(self.rt, "evil.dll"), "w") as f:
            f.write("낯선 파일")
        b, ev = self.prepare(srv)
        self.assertEqual(ev[-1][0], "ready", ev[-4:])
        self.assertTrue(any(e[0] == "status" and "복구" in e[1] for e in ev), "복구한다고 알린다")
        with open(os.path.join(self.rt, "Lib", "x.py"), "rb") as f:
            self.assertEqual(f.read(), b"1")
        self.assertFalse(os.path.exists(os.path.join(self.rt, "evil.dll")))

    def test_zip_이_목록과_다르면_한_번만_다시_풀고_실패로_알린다(self):
        other = os.path.join(self.tmp.name, "other.zip")
        with zipfile.ZipFile(other, "w") as z:
            z.writestr("python.exe", b"MZ")
            z.writestr("Lib/x.py", b"different")
        b, ev = self.prepare(self.serve(), zip_path=other)
        self.assertEqual(ev[-1][0], "failed")
        self.assertIn("서명된 목록", ev[-1][1])
        self.assertEqual(sum(1 for e in ev if e[0] == "status" and "복구" in e[1]), 1, "다시 푸는 것은 한 번뿐이다")
        self.assertNotIn("ready", self.kinds(ev))

    def test_실행_직전에도_runtime_을_확인한다(self):
        b, ev = self.prepare(self.serve())
        self.assertEqual(ev[-1][0], "ready")
        ev.clear()
        with open(os.path.join(self.rt, "Lib", "x.py"), "w") as f:
            f.write("evil")
        b.play()
        self.assertEqual(self.kinds(ev), ["game_ended"])
        self.assertIsNone(ev[-1][1])
        self.assertIn("실행하지 않음", ev[-1][2])
        self.assertIn("다시 확인", ev[-1][2])
        self.assertFalse(os.path.exists(self.mark), "클라이언트는 실행되지 않았다")

    def test_실행_환경을_대조하는_동안_멈춘_것처럼_보이지_않게_알린다(self):
        b, ev = self.prepare(self.serve())
        notice = [i for i, e in enumerate(ev) if e[0] == "status" and "실행 환경을 확인하는 중" in e[1]]
        self.assertEqual(len(notice), 1, [e for e in ev if e[0] == "status"])
        i = notice[0]
        self.assertEqual(ev[i + 1], ("progress", None), "막대가 흐른다")
        after_update = max(j for j, e in enumerate(ev) if e[0] == "log" and (e[1].startswith("최신 버전") or e[1].startswith("업데이트했습니다")))
        done = next(j for j, e in enumerate(ev) if e[0] == "log" and "확인했습니다" in e[1] and "rt-gui" in e[1])
        self.assertTrue(after_update < i < done, "프로그램 확인이 끝난 뒤, 실행 환경 확인이 끝나기 전에 알린다")

    def test_목록이_없는_개발_환경은_영향이_없다(self):
        b, ev = self.backend(self.serve())
        b.prepare()
        self.assertEqual(ev[-1][0], "ready")
        self.assertFalse(any(e[0] == "log" and "확인했습니다" in e[1] and "실행 환경" in e[1] for e in ev))
        self.assertFalse(any(e[0] == "status" and "실행 환경을 확인하는 중" in e[1] for e in ev), "대조하지 않으면 알리지도 않는다")


def _tk_ok():
    try:
        import tkinter
        r = tkinter.Tk()
        r.destroy()
        return True
    except Exception:
        return False


@unittest.skipUnless(_tk_ok(), "tkinter 창을 만들 수 없다")
class WindowTests(GuiBackendCase):
    def pump(self, app, until, seconds=20.0):
        import time
        end = time.time() + seconds
        while time.time() < end and not until():
            app.root.update()
            time.sleep(0.02)

    def make(self, srv):
        app = gui.App(self.options(f"127.0.0.1:{srv.port}" if srv else ""))
        self.addCleanup(self.collect)
        self.addCleanup(app.close)
        return app

    @staticmethod
    def collect():
        import gc
        gc.collect()                                                # tk 객체는 주 스레드에서 지워야 한다 (다른 스레드에서 지워지면 Tcl 이 멈춘다)

    def test_런처는_사각형_런처_아이콘만_쓴다(self):
        app = self.make(None)
        logo = getattr(app, "_logo_img", None)
        self.assertIsNotNone(logo, "제목 옆에 런처 아이콘이 있다")
        self.assertIn(logo.height(), gui.LOGO_SIZES)
        self.assertEqual(logo.width(), logo.height(), "사각형 아이콘이다")
        self.assertTrue(gui.asset("launcher_icon.ico"), "창 아이콘(제목 줄, 작업 표시줄)은 런처 아이콘이다")
        self.assertIsNone(gui.asset("no_such_file.png"), "없는 자원은 None (옛 exe 에서 새 창 코드가 돌아도 멈추지 않는다)")
        with open(gui.__file__, encoding="utf-8") as f:
            code = f.read()
        for other in ("exe_icon", "run_logo", "app_icon", "app_run"):
            self.assertNotIn(other, code, f"런처 창은 게임의 아이콘({other})을 쓰지 않는다")

    def test_제목의_서식과_자리는_아이콘과_상관없이_원래대로다(self):
        app = self.make(None)
        app.root.update()
        title = next(w for w in app.root.winfo_children() if str(w.cget("text")) == "머신무스메")
        self.assertEqual(title.cget("font").split()[-2:], ["26", "bold"], "제목 글자 서식은 그대로")
        title_center = title.winfo_rootx() + title.winfo_width() / 2
        window_center = app.root.winfo_rootx() + app.root.winfo_width() / 2
        self.assertLess(abs(title_center - window_center), 2, "아이콘 때문에 제목이 한쪽으로 밀리지 않는다")
        logo = next(w for w in app.root.winfo_children() if str(w.cget("image")) if w.winfo_class() == "Label")
        self.assertLessEqual(logo.winfo_rootx() + logo.winfo_width(), title.winfo_rootx(), "아이콘은 제목 왼쪽에 있고 겹치지 않는다")

    def test_로고_크기는_화면_배율에_맞춰_고른다(self):
        app = self.make(None)
        app.root.tk.call("tk", "scaling", 2.0 * 96 / 72)             # 배율 200%
        self.assertEqual(app._logo().height(), 128)
        app.root.tk.call("tk", "scaling", 96 / 72)                   # 100%
        self.assertEqual(app._logo().height(), 64)

    def test_준비되면_게임_실행_단추가_켜지고_누르면_실행된다(self):
        orig = launcher_main.find_python
        launcher_main.find_python = lambda d, e=None: sys.executable
        self.addCleanup(lambda: setattr(launcher_main, "find_python", orig))
        app = self.make(self.serve())
        self.assertEqual(str(app.play_button["state"]), "disabled")
        self.pump(app, lambda: app.ready)
        self.assertTrue(app.ready, app.status["text"])
        self.assertEqual(str(app.play_button["state"]), "normal")
        self.assertIn("v1.0.0", app.version_label["text"])
        app.play()
        self.pump(app, lambda: os.path.exists(self.mark) and not app.busy)
        self.assertFalse(app.busy)
        self.assertIn("종료 코드 7", app.status["text"])
        self.assertEqual(str(app.play_button["state"]), "normal")

    def test_게임이_실행되면_런처는_최소화되고_끝나면_돌아온다(self):
        app = self.make(self.serve())
        self.pump(app, lambda: app.ready)
        app.handle(("game_started",))
        app.root.update()
        self.assertEqual(app.root.state(), "iconic")
        app.handle(("game_ended", 0, ""))
        app.root.update()
        self.assertEqual(app.root.state(), "normal")
        self.assertIn("종료되었습니다", app.status["text"])

    def test_눌러도_되는_때만_단추가_분홍색이다(self):
        orig = launcher_main.find_python
        launcher_main.find_python = lambda d, e=None: sys.executable
        self.addCleanup(lambda: setattr(launcher_main, "find_python", orig))
        app = self.make(self.serve())
        off_bg = str(app.play_button["bg"])
        self.pump(app, lambda: app.ready)
        self.assertNotEqual(str(app.play_button["bg"]), off_bg)
        app.play()
        self.assertEqual((str(app.play_button["state"]), str(app.play_button["bg"])), ("disabled", off_bg))
        self.pump(app, lambda: os.path.exists(self.mark) and not app.busy)          # 일하는 스레드가 끝난 뒤에 창을 닫는다 (Tcl 은 다른 스레드에서 지우면 멈춘다)

    def test_서버_주소가_없으면_입력란이_보이고_저장하면_진행한다(self):
        srv = self.serve()
        app = self.make(None)
        self.pump(app, lambda: not app.busy and app.server_row.winfo_manager() != "")
        self.assertEqual(app.server_row.winfo_manager(), "pack")
        self.assertEqual(str(app.play_button["state"]), "disabled")
        app.server_var.set("틀린 주소")
        app.save_server()
        self.assertEqual(app.server_row.winfo_manager(), "pack", "틀린 주소는 받지 않는다")
        app.server_var.set(f"127.0.0.1:{srv.port}")
        app.save_server()
        self.pump(app, lambda: app.ready)
        self.assertTrue(app.ready)
        self.assertEqual(app.server_row.winfo_manager(), "")

    def test_서버_주소_입력란은_지금_주소를_채워_넣지_않는다(self):
        srv = self.serve()
        app = self.make(srv)
        self.pump(app, lambda: app.ready)
        app.show_server()
        self.assertEqual(app.server_var.get(), "", "화면에 주소가 보이면 안 된다")
        self.assertIn("표시하지 않습니다", app.server_hint["text"])
        self.assertNotIn(str(srv.port), app.server_hint["text"])

    def test_서버_주소를_비워서_저장하면_지금_주소를_그대로_쓴다(self):
        srv = self.serve()
        app = self.make(srv)
        self.pump(app, lambda: app.ready)
        app.show_server()
        app.server_var.set("")
        app.save_server()
        self.assertEqual(app.server_row.winfo_manager(), "", "입력란만 닫는다")
        self.assertEqual(app.backend.server, f"127.0.0.1:{srv.port}")
        self.assertTrue(app.ready, "다시 확인하지 않는다")

    def test_새_서버_주소를_저장하면_가려서_저장하고_입력란을_비운다(self):
        srv = self.serve()
        app = self.make(None)
        self.pump(app, lambda: not app.busy and app.server_row.winfo_manager() != "")
        app.server_var.set(f"127.0.0.1:{srv.port}")
        app.save_server()
        self.assertEqual(app.server_var.get(), "")
        self.assertEqual(core.load_saved_server(self.cfg_dir), f"127.0.0.1:{srv.port}")
        with open(core.server_file(self.cfg_dir), encoding="ascii") as f:
            self.assertNotIn(str(srv.port), f.read())
        self.pump(app, lambda: app.ready)

    def test_틀린_서버_주소의_오류_문구도_주소를_가린다(self):
        app = self.make(None)
        self.pump(app, lambda: not app.busy)
        app.server_var.set("203.0.113.5:99999")
        app.save_server()
        self.assertNotIn("203.0.113.5", app.status["text"])
        self.assertFalse(os.path.exists(core.server_file(self.cfg_dir)))

    def test_실패하면_다시_확인할_수_있다(self):
        app = self.make(None)
        self.pump(app, lambda: not app.busy)
        app.backend.server = "127.0.0.1:1"
        app.start()
        self.pump(app, lambda: not app.busy and "업데이트하지" in app.log.get("1.0", "end"), 30)
        self.assertEqual(str(app.play_button["state"]), "disabled")
        self.assertEqual(str(app.again_button["state"]), "normal")


if __name__ == "__main__":
    unittest.main()
