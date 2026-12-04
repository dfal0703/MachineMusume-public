"""bootstrap.py 시험(launcher/SELF_UPDATE.md 1단계): 서버 없이 이미 설치된 코드를 고르고 갈아 끼우는 모든 갈래. 갈아 끼우기는 새 프로세스에서 본다(test_codeenv.py).
서버와 붙인 흐름(받기, 갱신, 옛 서버)은 tests/test_code_update.py. 실행: python3 -m unittest discover -s launcher"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import bootstrap, ed25519  # noqa: E402
from launcher.test_codeenv import CodeEnv  # noqa: E402


class EnvCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = CodeEnv(self.tmp.name)

    def installed(self, version="v1", **kw):
        self.env.install(self.env.release(version, **kw))

    def note(self, result, text):
        self.assertTrue(any(text in n for n in result["notes"]), f"{text!r} 가 {result['notes']} 에 없다")


class ActivateTests(EnvCase):
    def test_정상이면_디스크의_코드로_갈아_끼운다(self):
        self.installed("v1")
        r = self.env.run()
        self.assertEqual((r["source"], r["version"], r["main"], r["code"]), ("disk", "v1", "v1", "v1"))
        root = os.path.realpath(self.env.code_dir)
        for key in ("gui_file", "launcher_file"):
            self.assertTrue(os.path.realpath(r[key]).startswith(root), r[key])               # exe(baseline)가 아니라 디스크의 파일이다
        self.assertTrue(r["bytecode_off"])
        self.assertFalse(os.path.exists(os.path.join(self.env.code_dir, "launcher", "__pycache__")))   # 디스크 코드 폴더에 .pyc 를 쓰지 않는다
        self.assertFalse(os.path.exists(os.path.join(self.env.code_dir, "launcher_gui", "__pycache__")))
        self.assertEqual(self.env.state(), {"pending": "v1", "bad": []})

    def test_코드가_없으면_baseline_이고_아무것도_만들지_않는다(self):
        r = self.env.run()
        self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))
        self.assertEqual(r["notes"], [])
        self.assertFalse(os.path.exists(self.env.code_dir))

    def test_서버_주소가_없어도_이미_설치된_코드는_쓴다(self):
        self.installed("v1")
        self.assertEqual(self.env.run()["main"], "v1")


class CommitTests(EnvCase):
    def test_정상_종료하면_pending_을_지운다(self):
        self.installed("v1")
        self.assertEqual(self.env.run(commit=0)["source"], "disk")
        self.assertEqual(self.env.state(), {"pending": None, "bad": []})
        r = self.env.run(commit=None)
        self.assertEqual((r["source"], r["main"]), ("disk", "v1"))             # 다음 시작도 디스크의 코드

    def test_창이_오류_코드로_끝나면_commit_하지_않는다(self):
        self.installed("v1")
        self.env.run(commit=3)
        self.assertEqual(self.env.state()["pending"], "v1")

    def test_시작하다_죽으면_다음_시작은_그_버전을_쓰지_않는다(self):
        self.installed("v1")
        self.env.run()                                                          # commit 없이 끝남 = 시작하다 죽음
        r = self.env.run()
        self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))
        self.note(r, "시작하다 멈췄습니다")
        self.assertEqual(self.env.state(), {"pending": None, "bad": ["v1"]})
        r = self.env.run()                                                      # 그 뒤로도 baseline
        self.assertEqual(r["main"], "baseline")
        self.note(r, "지난번에 시작하다 멈춰서 쓰지 않습니다")

    def test_더_새_버전이_오면_다시_시도한다(self):
        self.installed("v1")
        self.env.run()
        self.env.run()                                                          # v1 은 bad
        self.installed("v2")
        r = self.env.run(commit=0)
        self.assertEqual((r["source"], r["main"]), ("disk", "v2"))
        self.assertEqual(self.env.state(), {"pending": None, "bad": ["v1"]})

    def test_commit_은_자기_버전의_pending_만_지운다(self):
        path = os.path.join(self.tmp.name, "state.json")
        with open(path, "w") as f:
            json.dump({"pending": "v9", "bad": []}, f)
        session = bootstrap.Session("disk", "v1", path)
        self.assertTrue(session.commit(0))
        with open(path) as f:
            self.assertEqual(json.load(f)["pending"], "v9")                     # 다른 버전의 pending 은 그대로
        self.assertFalse(session.commit(0))                                     # 두 번째는 아무 일도 없다

    def test_commit_오류_코드는_무시하고_None_은_정상으로(self):
        path = os.path.join(self.tmp.name, "state.json")
        for code, expected in ((1, False), (2, False), ("x", False), (0, True), (None, True)):
            with open(path, "w") as f:
                json.dump({"pending": "v1", "bad": []}, f)
            self.assertEqual(bootstrap.Session("disk", "v1", path).commit(code), expected, code)

    def test_baseline_Session_의_commit_은_아무것도_하지_않는다(self):
        self.assertFalse(bootstrap.Session().commit(0))


class RejectTests(EnvCase):
    def assert_baseline(self, r, text=None):
        self.assertEqual((r["source"], r["main"], r["code"]), ("baseline", "baseline", None))
        self.assertEqual(os.path.realpath(r["launcher_file"]), os.path.realpath(os.path.join(_ROOT, "launcher", "__init__.py")))   # 진짜 baseline 의 launcher
        if text:
            self.note(r, text)

    def test_파일이_바뀌었으면_쓰지_않는다(self):
        self.installed("v1")
        with open(os.path.join(self.env.code_dir, "launcher_gui", "app.py"), "a") as f:
            f.write("\nevil = 1\n")
        self.assert_baseline(self.env.run(), "다릅니다")

    def test_낯선_파일이_있으면_쓰지_않는다(self):
        self.installed("v1")
        with open(os.path.join(self.env.code_dir, "launcher", "evil.py"), "w") as f:
            f.write("x = 1\n")
        self.assert_baseline(self.env.run(), "낯선 파일")

    def test_파일이_빠졌으면_쓰지_않는다(self):
        self.installed("v1")
        os.remove(os.path.join(self.env.code_dir, "launcher", "updater.py"))
        self.assert_baseline(self.env.run(), "빠짐 1")

    def test_서명이_다른_키의_것이면_쓰지_않는다(self):
        self.installed("v1")
        other = ed25519.public_key(bytes(31) + b"\x07")
        self.assert_baseline(self.env.run(pub=other), "믿을 수 없습니다")

    def test_목록을_바꿔치기하면_쓰지_않는다(self):
        self.installed("v1")
        path = os.path.join(self.env.code_dir, "manifest.json")
        with open(path, "rb") as f:
            data = f.read()
        with open(path, "wb") as f:
            f.write(data.replace(b'"v1"', b'"v9"'))                              # 서명은 그대로, 내용만 고침
        self.assert_baseline(self.env.run(), "믿을 수 없습니다")

    def test_서명_파일이_없으면_쓰지_않는다(self):
        self.installed("v1")
        os.remove(os.path.join(self.env.code_dir, "manifest.sig"))
        self.assert_baseline(self.env.run())

    def test_클라이언트_목록을_코드_자리에_놓아도_쓰지_않는다(self):
        """서명이 맞는 클라이언트 목록(product 가 다름)을 code/ 에 놓는 공격."""
        self.installed("v1")
        from launcher import manifest
        client = {"format": 1, "product": manifest.PRODUCT, "version": "v1", "commit": "c", "total_size": 1,
                  "files": [{"path": "client/a.py", "size": 1, "sha256": "0" * 64}]}
        data, sig = manifest.sign(client, self.env.secret)
        with open(os.path.join(self.env.code_dir, "manifest.json"), "wb") as f:
            f.write(data)
        with open(os.path.join(self.env.code_dir, "manifest.sig"), "w") as f:
            f.write(sig)
        self.assert_baseline(self.env.run(), "믿을 수 없습니다")

    def test_exe_에_든_코드보다_낮으면_쓰지_않고_같거나_높으면_쓴다(self):
        self.installed("v1.0.0")
        self.env.set_bundle(version="v2.0.0")
        self.assert_baseline(self.env.run(), "낮아서")
        self.installed("v2.0.0")
        self.assertEqual(self.env.run(commit=0)["main"], "v2.0.0")             # 같으면 쓴다
        self.installed("v2.0.1")
        self.assertEqual(self.env.run(commit=0)["main"], "v2.0.1")

    def test_baseline_버전을_모르면_낮은_버전_검사를_하지_않는다(self):
        self.installed("v0.0.1")
        self.assertEqual(self.env.run()["main"], "v0.0.1")

    def test_min_exe_가_exe_빌드보다_크면_쓰지_않는다(self):
        self.installed("v1", min_exe=3)
        self.env.set_bundle(exe_build=2)
        self.assert_baseline(self.env.run(), "더 새로운 exe")
        self.env.set_bundle(exe_build=3)
        self.assertEqual(self.env.run(commit=0)["main"], "v1")
        self.assertEqual(self.env.run(commit=0)["main"], "v1")

    def test_exe_빌드_파일이_없으면_0_으로_본다(self):
        self.installed("v1", min_exe=1)
        self.assert_baseline(self.env.run(), "더 새로운 exe")
        self.installed("v1b")
        self.assertEqual(self.env.run()["main"], "v1b")                       # min_exe 가 없는 코드는 쓴다

    def test_끄는_방법(self):
        self.installed("v1")
        self.assert_baseline(self.env.run(env={"MM_NO_CODE_UPDATE": "1"}), "쓰지 않습니다")
        self.assert_baseline(self.env.run("--public-key-file", os.path.join(self.tmp.name, "x.txt")), "쓰지 않습니다")
        self.assertEqual(self.env.run()["main"], "v1")                        # 끄면 상태를 건드리지 않아서 다시 켜면 그대로 쓴다
        self.assertEqual(self.env.state()["bad"], [])


class BrokenCodeTests(EnvCase):
    def test_import_가_실패하면_baseline_으로_되돌리고_bad_로_적는다(self):
        self.installed("v1", broken="import")
        r = self.env.run()
        self.assertEqual((r["source"], r["main"], r["code"]), ("baseline", "baseline", None))    # 되돌린 baseline 의 모듈이 다시 쓰인다
        self.assertEqual(os.path.realpath(r["launcher_file"]), os.path.realpath(os.path.join(_ROOT, "launcher", "__init__.py")))
        self.assertEqual(os.path.realpath(r["gui_file"]), os.path.realpath(os.path.join(self.env.baseline, "launcher_gui", "app.py")))
        self.note(r, "RuntimeError")
        self.assertEqual(self.env.state(), {"pending": None, "bad": ["v1"]})
        self.note(self.env.run(), "지난번에 시작하다 멈춰서 쓰지 않습니다")

    def test_새_코드가_SystemExit_로_끝내려_해도_런처는_baseline_으로_간다(self):
        self.installed("v1", broken="exit")
        r = self.env.run()
        self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))
        self.note(r, "SystemExit")
        self.assertEqual(self.env.state()["bad"], ["v1"])

    def test_launcher__없이_만든_어긋난_묶음은_만들_때_거절된다(self):
        import shutil
        from launcher import make_update
        root = os.path.join(self.tmp.name, "mismatch")
        shutil.copytree(os.path.join(_ROOT, "launcher"), os.path.join(root, "launcher"), ignore=shutil.ignore_patterns("__pycache__"))
        with self.assertRaises(SystemExit):
            make_update.build_code(root, "v1", "c", self.env.key)             # tools/launcher_gui 가 없다


class ServerUnreachableTests(EnvCase):
    def test_서버에_닿지_않아도_설치된_코드를_쓴다(self):
        self.installed("v1")
        r = self.env.run("--server", "127.0.0.1:1", "--no-tls", timeout=1.0)    # 아무도 듣지 않는 포트
        self.assertEqual((r["source"], r["main"]), ("disk", "v1"))
        self.note(r, "확인하지 못했습니다")

    def test_서버가_없고_설치된_코드도_없으면_baseline(self):
        r = self.env.run("--server", "127.0.0.1:1", "--no-tls", timeout=1.0)
        self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))

    def test_서버_주소가_이상해도_멈추지_않는다(self):
        self.installed("v1")
        for bad in ("", "a:b", "bad address", "a:0"):
            with self.subTest(server=bad):
                self.assertEqual(self.env.run("--server", bad, commit=0)["main"], "v1")

    def test_TLS_없는_바깥_주소는_접속하지_않는다(self):
        self.installed("v1")
        r = self.env.run("--server", "example.com:7979", "--no-tls", timeout=1.0)
        self.assertEqual(r["main"], "v1")
        self.note(r, "같은 PC")

    def test_번들의_기본_서버를_쓴다(self):
        self.installed("v1")
        self.env.set_bundle(server="127.0.0.1:1")
        r = self.env.run("--no-tls", timeout=1.0)
        self.note(r, "확인하지 못했습니다")                                    # defaults.json 의 주소로 시도했다


class WholeBundleTests(EnvCase):
    """C-22 의 지적: 코드를 한꺼번에 올리고, 두 창이 동시에 바꾸지 않고, 공개키는 exe 에서만 읽는다."""

    def test_코드_묶음의_모든_모듈을_한꺼번에_올린다(self):
        """창 코드가 나중에 늦게 불러올 모듈도 이 시점에 올라간다: 그 뒤에 파일이 바뀌어도 다른 버전을 섞어 보지 않는다."""
        self.installed("v1", extra={"launcher/zz_extra.py": "LOADED = 1\n"})
        r = self.env.run()
        self.assertIn("launcher.zz_extra", r["loaded"])                           # app 이 부르지 않는 모듈이다
        self.assertIn("launcher.updater", r["loaded"])

    def test_올리다가_하나라도_실패하면_baseline(self):
        self.installed("v1", extra={"launcher/zz_extra.py": "raise RuntimeError('늦게 불러오는 모듈이 깨졌다(시험)')\n"})
        r = self.env.run()
        self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))
        self.note(r, "늦게 불러오는 모듈")
        self.assertNotIn("launcher.zz_extra", r["loaded"])                       # 되돌린 뒤에는 남아 있지 않다

    def test_다른_런처가_코드를_바꾸는_동안에는_exe_코드로_뜬다(self):
        self.installed("v1")
        with bootstrap._Lock(os.path.join(self.env.config, bootstrap.LOCK_NAME), 1.0) as held:
            self.assertTrue(held.acquired)
            r = self.env.run(lock_timeout=0.3)
            self.assertEqual((r["source"], r["main"]), ("baseline", "baseline"))
            self.note(r, "다른 런처가 코드를 바꾸는 중")
        r = self.env.run(commit=0, lock_timeout=0.3)                             # 풀리면 다시 쓴다(잠금 때문에 bad 로 적지 않았다)
        self.assertEqual((r["source"], r["main"]), ("disk", "v1"))

    def test_잠금은_시간이_지나면_포기하고_풀면_다시_잡는다(self):
        path = os.path.join(self.tmp.name, "x.lock")
        with bootstrap._Lock(path, 1.0) as a:
            self.assertTrue(a.acquired)
            t0 = time.monotonic()
            with bootstrap._Lock(path, 0.3) as b:
                self.assertFalse(b.acquired)
            self.assertLess(time.monotonic() - t0, 3.0)
        with bootstrap._Lock(path, 1.0) as c:
            self.assertTrue(c.acquired)

    def test_코드_폴더의_가짜_공개키는_낯선_파일로_거절된다(self):
        """디스크의 코드가 신뢰의 뿌리를 바꾸려는 시도: 묶음에 없는 파일이라 코드를 쓰지 않는다."""
        self.installed("v1")
        with open(os.path.join(self.env.code_dir, "launcher", "update_public_key.txt"), "w") as f:
            f.write("00" * 32)
        r = self.env.run()
        self.assertEqual(r["source"], "baseline")
        self.note(r, "낯선 파일")

    def test_공개키와_runtime_목록은_exe_의_번들에서_읽는다(self):
        from launcher import keys, runtime
        saved = getattr(sys, "_MEIPASS", None)
        sys._MEIPASS = self.tmp.name
        try:
            self.assertEqual(keys.key_file(), os.path.join(self.tmp.name, "update_public_key.txt"))
            with open(os.path.join(self.tmp.name, "runtime_manifest.json"), "w") as f:
                f.write("{}")
            with open(os.path.join(self.tmp.name, "runtime_manifest.sig"), "w") as f:
                f.write("x")
            self.assertEqual(runtime.embedded_files(), (os.path.join(self.tmp.name, "runtime_manifest.json"), os.path.join(self.tmp.name, "runtime_manifest.sig")))
        finally:
            if saved is None:
                del sys._MEIPASS
            else:
                sys._MEIPASS = saved

    def test_창이_읽을_수_있게_어느_코드로_떴는지_환경변수로_알린다(self):
        self.assertEqual(self.env.run()["env"], "런처 코드: exe 에 든 것")
        self.installed("v1")
        self.assertEqual(self.env.run(commit=0)["env"], "런처 코드: 디스크 v1")
        self.assertEqual(self.env.run(env={"MM_NO_CODE_UPDATE": "1"})["env"], "런처 코드: exe 에 든 것")

    def test_selftest_는_exe_에서_코드_트리가_import_되는지_본다(self):
        from launcher import make_update
        good = make_update.assemble_code
        root = os.path.dirname(self.env.release("v1"))
        tree = os.path.join(self.tmp.name, "tree")
        good(root, tree)
        self.assertIsNone(self.env.selftest(tree))
        with open(os.path.join(tree, "launcher", "zz_needs_missing.py"), "w") as f:
            f.write("import module_that_the_exe_does_not_have\n")                  # exe 에 없는 표준 라이브러리를 쓰는 새 코드
        failure = self.env.selftest(tree)
        self.assertIn("module_that_the_exe_does_not_have", failure)
        self.assertIn("launcher/", self.env.selftest(os.path.join(self.tmp.name, "empty")) or "")   # 폴더가 비어 있으면 이유를 알려 준다

    def test_describe(self):
        self.assertEqual(bootstrap.Session().describe(), "런처 코드: exe 에 든 것")
        self.assertEqual(bootstrap.Session("disk", "v0.7.0", None).describe(), "런처 코드: 디스크 v0.7.0")


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.environ.pop, "MM_LAUNCHER_CODE", None)   # use_newest_code 가 이 프로세스의 환경에 적는다

    def test_상태_파일이_망가져도_빈_상태(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            empty = {"pending": None, "bad": []}
            self.assertEqual(bootstrap._read_state(path), empty)
            for content in ("not json", "[1]", "", '{"pending": 5, "bad": "x"}', '{"bad": [1, null]}'):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(content)
                self.assertEqual(bootstrap._read_state(path), empty, content)
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"pending": "v1", "bad": ["a", 5, "b"]}')
            self.assertEqual(bootstrap._read_state(path), {"pending": "v1", "bad": ["a", "b"]})

    def test_bad_목록은_길이를_제한한다(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"pending": None, "bad": [f"v{i}" for i in range(100)]}, f)
            self.assertEqual(bootstrap._read_state(path)["bad"], [f"v{i}" for i in range(80, 100)])

    def test_명령행_옵션은_줄임말로_가로채지_않는다(self):
        args = bootstrap._parse_args(["--ser", "x", "--config", "y", "--autoplay", "--log", "z", "--timeout", "5"])
        self.assertIsNone(args.server)
        self.assertIsNone(args.config_dir)
        args = bootstrap._parse_args(["--server", "h:1", "--config-dir", "d", "--no-tls", "--fingerprint", "ab", "--autoplay"])
        self.assertEqual((args.server, args.config_dir, args.tls, args.fingerprint), ("h:1", "d", False, "ab"))
        self.assertIsNone(bootstrap._parse_args([]).tls)
        self.assertIsNone(bootstrap._parse_args(None).server)

    def test_로그는_덧붙이고_너무_커지면_뒤쪽만_남긴다(self):
        with tempfile.TemporaryDirectory() as tmp:
            bootstrap._log(tmp, "첫 줄")
            bootstrap._log(tmp, "둘째 줄")
            with open(os.path.join(tmp, bootstrap.LOG_NAME), encoding="utf-8") as f:
                lines = f.read().splitlines()
            self.assertEqual([ln.split(" ", 2)[2] for ln in lines], ["첫 줄", "둘째 줄"])
            for i in range(3000):
                bootstrap._log(tmp, f"줄 {i} " + "x" * 40)
            size = os.path.getsize(os.path.join(tmp, bootstrap.LOG_NAME))
            self.assertLess(size, bootstrap.MAX_LOG_BYTES + 200)
            with open(os.path.join(tmp, bootstrap.LOG_NAME), encoding="utf-8") as f:
                self.assertIn("줄 2999", f.read())

    def test_예외를_올리지_않는다(self):
        """설정 폴더 자리에 파일이 있는 등 이상한 환경에서도 baseline Session 을 돌려준다(런처가 시작하지 못하면 안 된다)."""
        with tempfile.TemporaryDirectory() as tmp:
            file_path = os.path.join(tmp, "iam-a-file")
            with open(file_path, "w") as f:
                f.write("x")
            # --config-dir 가 없는 argv 는 이 PC 의 실제 기본 설정 폴더를 쓴다(거기에 사용자가 저장한 서버 주소가 있으면 실서버에 접속할 수도 있다):
            # 임시 폴더로 바꿔 놓고 돈다
            fake_default = os.path.join(tmp, "default-config")
            for argv in (None, [], ["--config-dir", file_path], ["--config-dir", os.path.join(file_path, "sub")], ["--server"], ["--tls", "--no-tls", "--server", "::"]):
                with self.subTest(argv=argv):
                    old = os.environ.pop("MM_NO_CODE_UPDATE", None)
                    try:
                        with mock.patch.object(bootstrap.config, "default_config_dir", return_value=fake_default):
                            s = bootstrap.use_newest_code(argv, tmp, commit_after=None)
                    except SystemExit:
                        self.fail("SystemExit 를 올렸다")
                    finally:
                        if old is not None:
                            os.environ["MM_NO_CODE_UPDATE"] = old
                    self.assertEqual(s.source, "baseline")

    def test_공개키_파일이_없으면_baseline(self):
        """공개키를 읽지 못해 SystemExit 가 나는 경우도 런처를 끝내지 않는다."""
        from launcher import keys
        saved = keys.key_file
        keys.key_file = lambda: os.path.join(tempfile.gettempdir(), "no-such-key-file.txt")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                s = bootstrap.use_newest_code(["--config-dir", tmp], None, commit_after=None)
        finally:
            keys.key_file = saved
        self.assertEqual(s.source, "baseline")
        self.assertTrue(any("건너뜁니다" in n for n in s.notes))


if __name__ == "__main__":
    unittest.main()
