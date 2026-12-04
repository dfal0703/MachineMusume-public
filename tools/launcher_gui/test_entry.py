"""tools/launcher_gui/entry.py 의 `--selftest` 시험. 실행: python -m unittest discover -s tools/launcher_gui

`bootstrap.selftest` 는 launcher*, launcher_gui* 모듈을 갈아 끼운 채 돌아오므로 시험 프로세스 안에서 부르면 시험 자신의 모듈이 바뀐다.
그래서 새 파이썬 프로세스에서 부른다(launcher/test_codeenv.py 와 같은 까닭)."""
import os
import subprocess
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from launcher import make_update  # noqa: E402

CALL = "import sys; sys.path[:0] = [sys.argv[1], sys.argv[1] + '/tools']; sys.dont_write_bytecode = True; from launcher_gui import entry; sys.exit(entry.selftest(sys.argv[2:]))"


class SelftestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tree = os.path.join(self.tmp.name, "tree")
        self.out = os.path.join(self.tmp.name, "result.txt")
        make_update.assemble_code(_ROOT, self.tree)

    def run_selftest(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "MM_"))}
        p = subprocess.run([sys.executable, "-I", "-B", "-c", CALL, _ROOT, *args], capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
        text = None
        if os.path.exists(self.out):
            with open(self.out, encoding="utf-8") as f:
                text = f.read()
        return p.returncode, text

    def test_저장소의_코드_트리는_통과한다(self):
        code, text = self.run_selftest("--selftest", self.tree, "--selftest-out", self.out)
        self.assertEqual((code, text), (0, "통과\n"))

    def test_exe_에_없는_모듈을_쓰는_코드는_걸리고_이유가_파일에_남는다(self):
        with open(os.path.join(self.tree, "launcher", "zz_needs_missing.py"), "w", encoding="utf-8") as f:
            f.write("import module_that_the_exe_does_not_have_xyz\n")
        code, text = self.run_selftest("--selftest", self.tree, "--selftest-out", self.out)
        self.assertEqual(code, 1)
        self.assertIn("module_that_the_exe_does_not_have_xyz", text)

    def test_문법_오류가_있는_코드도_걸린다(self):
        with open(os.path.join(self.tree, "launcher_gui", "zz_broken.py"), "w", encoding="utf-8") as f:
            f.write("def (:\n")
        code, text = self.run_selftest("--selftest", self.tree, "--selftest-out", self.out)
        self.assertEqual(code, 1)
        self.assertIn("SyntaxError", text)

    def test_폴더를_주지_않으면_실패로_알린다(self):
        code, text = self.run_selftest("--selftest")
        self.assertEqual(code, 1)

    def test_launcher_와_launcher_gui_가_다_있어야_한다(self):
        empty = os.path.join(self.tmp.name, "empty")
        os.makedirs(empty)
        code, text = self.run_selftest("--selftest", empty, "--selftest-out", self.out)
        self.assertEqual(code, 1)
        self.assertIn("launcher/ 와 launcher_gui/", text)

    def test_결과_파일을_주지_않아도_종료_코드로_알린다(self):
        self.assertEqual(self.run_selftest("--selftest", self.tree)[0], 0)
        self.assertEqual(self.run_selftest("--selftest", os.path.join(self.tmp.name, "nothing"))[0], 1)


class CrashLogTests(unittest.TestCase):
    """충돌 기록(launcher-crash.log)과 오류 창에 서버 주소가 그대로 남지 않는다. 오류 창은 띄우지 않고(ctypes 를 가짜로 바꾼다) 임시 폴더에만 쓴다."""

    def test_충돌_글에서_서버_주소를_가린다(self):
        from unittest import mock
        from launcher_gui import entry
        shown = []

        class FakeUser32:
            @staticmethod
            def MessageBoxW(hwnd, text, title, flags):
                shown.append(text)

        class FakeWindll:
            user32 = FakeUser32()

        fake_ctypes = mock.Mock(windll=FakeWindll())
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}), mock.patch.dict(sys.modules, {"ctypes": fake_ctypes}):
            entry.crash("Traceback ...\nOSError: [Errno 10060] 연결 실패 203.0.113.5:7979 (또 198.51.100.7)\n")
            with open(os.path.join(tmp, "MM", "launcher-crash.log"), encoding="utf-8") as f:
                logged = f.read()
        self.assertNotIn("203.0.113.5", logged)
        self.assertNotIn("198.51.100.7", logged)
        self.assertIn("연결 실패", logged, "주소만 가리고 나머지는 남긴다")
        self.assertEqual(len(shown), 1)
        self.assertNotIn("203.0.113.5", shown[0])
        self.assertNotIn("198.51.100.7", shown[0])

    def test_도메인_주소도_충돌_글에서_가린다(self):
        """일반적인 가림은 IPv4 만 알아본다. 서버 주소를 도메인으로 두면(주소를 바꿔도 exe 를 다시 나눠 주지 않으려고) 알고 있는 주소로 가려야 한다."""
        from unittest import mock
        from launcher_gui import entry
        with mock.patch.object(entry, "known_server", return_value="my-server.duckdns.org:7979"):
            out = entry._masked("OSError: 연결 실패 my-server.duckdns.org:7979 (또 my-server.duckdns.org 와 198.51.100.7)")
        self.assertNotIn("duckdns", out)
        self.assertNotIn("198.51.100.7", out)
        self.assertIn("연결 실패", out)

    def test_주소를_모르면_일반_가림만_한다(self):
        from unittest import mock
        from launcher_gui import entry
        with mock.patch.object(entry, "known_server", return_value=""):
            out = entry._masked("연결 실패 203.0.113.5 그리고 example.org")
        self.assertNotIn("203.0.113.5", out)
        self.assertIn("example.org", out)

    def test_포트를_모르는_주소_뒤의_포트도_가린다(self):
        from unittest import mock
        from launcher_gui import entry
        with mock.patch.object(entry, "known_server", return_value="game.example.test"):
            out = entry._masked("서버 game.example.test:7979 에 접속하지 못했습니다")
        self.assertNotIn("7979", out)
        self.assertNotIn("game.example.test", out)

    def test_가리기가_실패해도_기록은_남긴다(self):
        from unittest import mock
        from launcher_gui import entry
        from launcher_gui import addrcode
        with mock.patch.object(addrcode, "mask_text", side_effect=RuntimeError("가리기 실패")):
            self.assertEqual(entry._masked("그대로 203.0.113.5"), "그대로 203.0.113.5")


class CodeUpdateArgvTests(unittest.TestCase):
    """런처 코드 갱신이 서버 주소와 지문을 찾게 한다. 이 exe 는 주소를 가려서만 두므로(`server_enc`, `server.mm`) 갱신이 주소를 못 찾아 조용히 건너뛰어졌다."""

    FP = "ab" * 32

    def setUp(self):
        from launcher_gui import entry
        self.entry = entry
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bundle = os.path.join(self.tmp.name, "bundle")
        self.cfg = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.bundle)
        os.makedirs(self.cfg)

    def defaults(self, data):
        with open(os.path.join(self.bundle, "defaults.json"), "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else __import__("json").dumps(data))

    def token(self, server):
        from common import addrcode
        return addrcode.encode(server)

    def run_argv(self, argv=()):
        return self.entry.code_update_argv(list(argv) + ["--config-dir", self.cfg], self.bundle)

    def test_exe_에_든_가린_주소와_지문을_인자로_준다(self):
        self.defaults({"server_enc": self.token("203.0.113.5:7979"), "fingerprint": self.FP})
        out = self.run_argv()
        self.assertEqual((self.entry.option(out, "--server"), self.entry.option(out, "--fingerprint")), ("203.0.113.5:7979", self.FP))

    def test_창에서_바꿔_저장한_주소가_exe_의_기본값보다_앞선다(self):
        self.defaults({"server_enc": self.token("203.0.113.5:7979")})
        with open(os.path.join(self.cfg, "server.mm"), "w", encoding="ascii") as f:
            f.write(self.token("198.51.100.7:8000") + "\n")
        self.assertEqual(self.entry.option(self.run_argv(), "--server"), "198.51.100.7:8000")

    def test_알고_있는_서버_주소(self):
        self.defaults({"server_enc": self.token("my-server.duckdns.org:7979")})
        self.assertEqual(self.entry.known_server(["--config-dir", self.cfg], self.bundle), "my-server.duckdns.org:7979")
        self.assertEqual(self.entry.known_server(["--server", "127.0.0.1:5", "--config-dir", self.cfg], self.bundle), "127.0.0.1:5")
        with open(os.path.join(self.cfg, "server.mm"), "w", encoding="ascii") as f:
            f.write(self.token("198.51.100.7:8000") + "\n")
        self.assertEqual(self.entry.known_server(["--config-dir", self.cfg], self.bundle), "198.51.100.7:8000", "창에서 저장한 주소가 앞선다")

    def test_주소를_모르거나_깨졌으면_빈_글이고_예외는_없다(self):
        self.assertEqual(self.entry.known_server(["--config-dir", self.cfg], self.bundle), "")
        self.defaults({"server_enc": "mm1.????"})
        self.assertEqual(self.entry.known_server(["--config-dir", self.cfg], self.bundle), "")
        with open(os.path.join(self.cfg, "server.mm"), "w", encoding="ascii") as f:
            f.write("mm2.AAAA")
        self.assertEqual(self.entry.known_server(["--config-dir", self.cfg], self.bundle), "")

    def test_이미_준_인자는_건드리지_않는다(self):
        self.defaults({"server_enc": self.token("203.0.113.5:7979"), "fingerprint": self.FP})
        given = ["--server", "127.0.0.1:1", "--fingerprint", "cd" * 32]
        out = self.run_argv(given)
        self.assertEqual((self.entry.option(out, "--server"), self.entry.option(out, "--fingerprint")), ("127.0.0.1:1", "cd" * 32))
        self.assertEqual(out.count("--server"), 1)
        self.assertEqual(out.count("--fingerprint"), 1)

    def test_지문의_대문자는_소문자로_바꿔_준다(self):
        self.defaults({"fingerprint": self.FP.upper()})
        self.assertEqual(self.entry.option(self.run_argv(), "--fingerprint"), self.FP)

    def test_exe_에_가려서_든_지문도_인자로_준다(self):
        """새 exe 는 지문을 가려서(`fingerprint_enc`) 둔다: 지문으로 인터넷 스캔 기록에서 서버를 찾을 수 있다."""
        self.defaults({"server_enc": self.token("203.0.113.5:7979"), "fingerprint_enc": self.token(self.FP.upper())})
        self.assertEqual(self.entry.option(self.run_argv(), "--fingerprint"), self.FP)

    def test_가린_지문이_평문_지문보다_앞선다(self):
        self.defaults({"fingerprint": "cd" * 32, "fingerprint_enc": self.token(self.FP)})
        self.assertEqual(self.entry.known_fingerprint(["--config-dir", self.cfg], self.bundle), self.FP)

    def test_창이_가려_저장한_지문은_exe_에_든_기본값보다_뒤다(self):
        with open(os.path.join(self.cfg, "fingerprint.mm"), "w", encoding="ascii") as f:
            f.write(self.token("cd" * 32) + "\n")
        self.assertEqual(self.entry.known_fingerprint(["--config-dir", self.cfg], self.bundle), "cd" * 32, "exe 에 든 지문이 없으면 저장한 것을 쓴다")
        self.defaults({"fingerprint_enc": self.token(self.FP)})
        self.assertEqual(self.entry.known_fingerprint(["--config-dir", self.cfg], self.bundle), self.FP)
        self.assertEqual(self.entry.known_fingerprint(["--fingerprint", "ef" * 32, "--config-dir", self.cfg], self.bundle), "ef" * 32, "명령행이 가장 앞선다")

    def test_지문을_모르거나_깨졌으면_빈_글이고_예외는_없다(self):
        self.assertEqual(self.entry.known_fingerprint(["--config-dir", self.cfg], self.bundle), "")
        self.defaults({"fingerprint_enc": "mm1.????"})
        self.assertEqual(self.entry.known_fingerprint(["--config-dir", self.cfg], self.bundle), "")
        self.defaults({"fingerprint_enc": self.token("지문이 아닌 글")})
        self.assertEqual(self.entry.known_fingerprint(["--config-dir", self.cfg], self.bundle), "")
        with open(os.path.join(self.cfg, "fingerprint.mm"), "w", encoding="ascii") as f:
            f.write("mm2.AAAA")
        self.assertEqual(self.entry.known_fingerprint(["--config-dir", self.cfg], self.bundle), "")

    def test_없거나_깨진_기본값이면_주소와_지문을_더하지_않는다(self):
        base = ["--config-dir", self.cfg]
        self.assertEqual(self.run_argv(), base)                                  # defaults.json 이 없다
        for data in ("{깨짐", "[]", '"문자열"', {"server_enc": "mm1.????", "fingerprint": "zz" * 32}, {"server_enc": 5, "fingerprint": self.FP[:-1]}):
            with self.subTest(data=data):
                self.defaults(data)
                self.assertEqual(self.run_argv(), base)

    def test_들어온_목록은_바꾸지_않는다(self):
        self.defaults({"server_enc": self.token("203.0.113.5:7979")})
        argv = ["--config-dir", self.cfg]
        self.entry.code_update_argv(argv, self.bundle)
        self.assertEqual(argv, ["--config-dir", self.cfg])

    def test_launcher_bootstrap_이_이_인자로_서버를_찾는다(self):
        """이 목록을 `bootstrap` 이 읽어서 서버 주소와 지문으로 쓴다 (실제 접속은 하지 않는다)."""
        from launcher import bootstrap
        self.defaults({"server_enc": self.token("203.0.113.5:7979"), "fingerprint": self.FP})
        args = bootstrap._parse_args(self.run_argv())
        self.assertEqual((args.server, args.fingerprint), ("203.0.113.5:7979", self.FP))

    def test_코드_갱신이_실제로_그_주소와_지문으로_서버에_묻는다(self):
        from unittest import mock
        from launcher import bootstrap
        self.defaults({"server_enc": self.token("203.0.113.5:7979"), "fingerprint": self.FP})
        calls = []

        def fake_sync(code_dir, public_key, host, port, fingerprint, tls, accept, timeout):
            calls.append((host, port, fingerprint, tls))
            raise bootstrap.ChannelUnsupported()

        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(bootstrap, "_sync", fake_sync):
            os.environ.pop("MM_NO_CODE_UPDATE", None)
            session = bootstrap.use_newest_code(self.run_argv(), self.bundle, commit_after=None)
        self.assertEqual(calls, [("203.0.113.5", 7979, self.FP, True)])
        self.assertEqual(session.source, "baseline", "받을 코드가 없으니 exe 안의 코드로 뜬다")

    def test_주소를_주지_않으면_코드_갱신은_서버를_찾지_못한다(self):
        """대조군: 이 함수 없이(옛 방식) 부르면, 가려서만 둔 주소는 `bootstrap` 이 못 찾는다."""
        from unittest import mock
        from launcher import bootstrap
        self.defaults({"server_enc": self.token("203.0.113.5:7979"), "fingerprint": self.FP})
        calls = []
        with mock.patch.object(bootstrap, "_sync", lambda *a: calls.append(a)):
            bootstrap.use_newest_code(["--config-dir", self.cfg], self.bundle, commit_after=None)
        self.assertEqual(calls, [])


class FingerprintDefaultTests(unittest.TestCase):
    """exe 에 든 지문(`-Fingerprint`)을 런처 창이 쓴다."""

    FP = "ab" * 32

    def options(self, defaults):
        from launcher_gui import app
        opts = app.Options([])
        opts.defaults = defaults
        return opts

    def test_exe_에_든_지문(self):
        self.assertEqual(self.options({"fingerprint": self.FP.upper()}).default_fingerprint(), self.FP)

    def test_없거나_모양이_틀리면_빈_글(self):
        for d in ({}, {"fingerprint": ""}, {"fingerprint": self.FP[:-1]}, {"fingerprint": 5}, {"fingerprint": "g" * 64},
                  {"fingerprint": f"{self.FP},zz"}, {"fingerprint": f"{self.FP},"}):
            with self.subTest(d=d):
                self.assertEqual(self.options(d).default_fingerprint(), "")

    def test_예비_지문이_든_exe(self):
        """주 지문 + 예비 지문(쉼표로 이은 글). 창은 그대로 런처에 넘긴다."""
        two = f"{self.FP.upper()},{'cd' * 32}"
        o = self.options({"fingerprint": two})
        self.assertEqual(o.default_fingerprint(), f"{self.FP},{'cd' * 32}")
        argv = o.run_argv("203.0.113.5:7979", "C:/x")
        self.assertEqual(argv[argv.index("--fingerprint") + 1], f"{self.FP},{'cd' * 32}")

    def test_가려서_든_예비_지문도_읽는다(self):
        from launcher_gui import addrcode
        two = f"{self.FP},{'cd' * 32}"
        o = self.options({"fingerprint_enc": addrcode.encode(two)})
        self.assertEqual(o.default_fingerprint(), two)

    def test_창이_런처에_주는_인자의_차례는_명령행_다음_exe_의_지문(self):
        from launcher_gui import app
        o = self.options({"fingerprint": self.FP})
        argv = o.run_argv("203.0.113.5:7979", "C:/x")
        self.assertEqual(argv[argv.index("--fingerprint") + 1], self.FP)
        o2 = app.Options(["--fingerprint", "cd" * 32])
        o2.defaults = {"fingerprint": self.FP}
        argv = o2.run_argv("203.0.113.5:7979", "C:/x")
        self.assertEqual(argv[argv.index("--fingerprint") + 1], "cd" * 32)
        self.assertEqual(argv.count("--fingerprint"), 1)

    def test_지문이_없으면_인자를_주지_않는다(self):
        argv = self.options({}).run_argv("203.0.113.5:7979", "C:/x")
        self.assertNotIn("--fingerprint", argv)


if __name__ == "__main__":
    unittest.main()
