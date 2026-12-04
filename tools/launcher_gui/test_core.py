"""tools/launcher_gui/core.py 단위 테스트 (runtime 풀기, 진행률). 실행: python -m unittest discover -s tools/launcher_gui"""
import json
import os
import sys
import tempfile
import unittest
import zipfile

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from launcher_gui import core  # noqa: E402


def make_zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)


FILES = {"python.exe": b"MZ", "Lib/site-packages/a/b.py": b"x = 1\n", "python312._pth": b"python312.zip\n..\n", "DLLs/": b""}


class SavedServerTests(unittest.TestCase):
    """서버 주소를 가려서 저장하고, launcher.json 의 평문 주소를 지운다."""

    HOST = "203.0.113.5:7979"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = os.path.join(self.tmp.name, "MM")

    def write_launcher_json(self, **data):
        os.makedirs(self.cfg, exist_ok=True)
        with open(os.path.join(self.cfg, "launcher.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def read_launcher_json(self):
        with open(os.path.join(self.cfg, "launcher.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_저장하고_읽는다(self):
        core.save_server(self.cfg, self.HOST)
        self.assertEqual(core.load_saved_server(self.cfg), self.HOST)

    def test_파일에_주소가_그대로_보이지_않는다(self):
        core.save_server(self.cfg, self.HOST)
        with open(core.server_file(self.cfg), encoding="ascii") as f:
            text = f.read()
        self.assertNotIn("203.0.113.5", text)
        self.assertNotIn("7979", text)
        self.assertEqual(os.listdir(self.cfg), [core.SERVER_FILE], "임시 파일이 남지 않는다")

    def test_올바르지_않은_주소는_저장하지_않는다(self):
        for bad in ("", "   ", "틀린 주소", "a b:1", "host:99999"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                core.save_server(self.cfg, bad)
        self.assertFalse(os.path.exists(core.server_file(self.cfg)))

    def test_없거나_깨졌으면_빈_글(self):
        self.assertEqual(core.load_saved_server(self.cfg), "")
        os.makedirs(self.cfg)
        for junk in ("203.0.113.5:7979", "mm1.%%%", "", "\xff\xfe"):
            with open(core.server_file(self.cfg), "wb") as f:
                f.write(junk.encode("latin-1"))
            with self.subTest(junk=junk):
                self.assertEqual(core.load_saved_server(self.cfg), "", "평문이나 깨진 값은 주소로 받지 않는다")

    def test_launcher_json_의_평문_주소를_지우고_다른_설정은_남긴다(self):
        self.write_launcher_json(server=self.HOST, fingerprint="f" * 64, tls=True, install_dir="C:\\x")
        self.assertTrue(core.hide_saved_server(self.cfg, default="198.51.100.1:7979"))
        self.assertEqual(self.read_launcher_json(), {"fingerprint": "f" * 64, "tls": True, "install_dir": "C:\\x"})
        with open(os.path.join(self.cfg, "launcher.json"), encoding="utf-8") as f:
            self.assertNotIn("203.0.113.5", f.read())

    def test_기본_주소와_다른_평문_주소는_가려서_옮겨_둔다(self):
        """옛 버전에서 사람이 입력해 저장한 주소를 잃지 않는다."""
        self.write_launcher_json(server=self.HOST)
        core.hide_saved_server(self.cfg, default="198.51.100.1:7979")
        self.assertEqual(core.load_saved_server(self.cfg), self.HOST)

    def test_기본_주소와_같으면_옮기지_않는다(self):
        self.write_launcher_json(server=self.HOST)
        core.hide_saved_server(self.cfg, default=self.HOST)
        self.assertEqual(core.load_saved_server(self.cfg), "")
        self.assertNotIn("server", self.read_launcher_json())

    def test_이미_가려서_저장한_주소가_있으면_덮어쓰지_않는다(self):
        core.save_server(self.cfg, "198.51.100.9:7000")
        self.write_launcher_json(server=self.HOST)
        core.hide_saved_server(self.cfg, default="")
        self.assertEqual(core.load_saved_server(self.cfg), "198.51.100.9:7000")

    def test_지울_것이_없으면_아무것도_하지_않는다(self):
        self.assertFalse(core.hide_saved_server(self.cfg))
        self.assertFalse(os.path.exists(self.cfg), "폴더도 만들지 않는다")
        self.write_launcher_json(tls=True)
        before = os.stat(os.path.join(self.cfg, "launcher.json")).st_mtime_ns
        self.assertFalse(core.hide_saved_server(self.cfg))
        self.assertEqual(os.stat(os.path.join(self.cfg, "launcher.json")).st_mtime_ns, before)

    def test_깨진_launcher_json_은_창을_멈추지_않는다(self):
        os.makedirs(self.cfg)
        with open(os.path.join(self.cfg, "launcher.json"), "w") as f:
            f.write("{ not json")
        self.assertFalse(core.hide_saved_server(self.cfg))

    def test_평문_주소가_이상하면_옮기지_않고_지우지도_못한다(self):
        self.write_launcher_json(server="틀린 주소")
        self.assertFalse(core.hide_saved_server(self.cfg, default=""))
        self.assertEqual(core.load_saved_server(self.cfg), "")


class MaskedPortTests(unittest.TestCase):
    """가림막이 포트를 모르는 주소를 가리면 런처가 붙인 `:포트` 가 `(서버 주소):포트` 로 남는다. 포트도 서버의 위치를 이루므로 같이 가린다."""

    def test_가린_주소_뒤의_포트를_지운다(self):
        self.assertEqual(core.mask_masked_port("서버 (서버 주소):7979 에서 최신 버전을 확인합니다."), "서버 (서버 주소) 에서 최신 버전을 확인합니다.")
        self.assertEqual(core.mask_masked_port("(서버 주소):1 와 (서버 주소):65535"), "(서버 주소) 와 (서버 주소)")

    def test_다른_글은_건드리지_않는다(self):
        for text in ("포트 7979 를 쓴다", "(서버 주소) 에서", "(서버 주소): 포트", "(서버 주소):abc", "시각 12:30:45", ""):
            with self.subTest(text=text):
                self.assertEqual(core.mask_masked_port(text), text)
        self.assertEqual(core.mask_masked_port(5), 5, "글이 아니면 그대로")

    def test_포트가_아닌_긴_숫자는_앞_5자리만_지우지_않는다(self):
        self.assertEqual(core.mask_masked_port("(서버 주소):123456"), "(서버 주소):123456", "6자리 이상은 포트가 아니다")


class SavedFingerprintTests(unittest.TestCase):
    """서버 인증서 지문도 주소처럼 가려서 저장하고, launcher.json 의 평문 지문을 지운다 (지문으로 인터넷 스캔 기록에서 서버를 찾을 수 있다)."""

    FP = "ab" * 32
    EXE_FP = "cd" * 32

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = os.path.join(self.tmp.name, "MM")

    def write_launcher_json(self, **data):
        os.makedirs(self.cfg, exist_ok=True)
        with open(os.path.join(self.cfg, "launcher.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def read_launcher_json(self):
        with open(os.path.join(self.cfg, "launcher.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_저장하고_읽는다(self):
        core.save_fingerprint(self.cfg, self.FP.upper())
        self.assertEqual(core.load_saved_fingerprint(self.cfg), self.FP, "소문자로 읽는다")

    def test_파일에_지문이_그대로_보이지_않는다(self):
        core.save_fingerprint(self.cfg, self.FP)
        with open(core.fingerprint_file(self.cfg), encoding="ascii") as f:
            text = f.read()
        self.assertNotIn(self.FP, text)
        self.assertNotIn(self.FP[:12], text)
        self.assertEqual(os.listdir(self.cfg), [core.FINGERPRINT_FILE], "임시 파일이 남지 않는다")

    def test_올바르지_않은_지문은_저장하지_않는다(self):
        for bad in ("", "abc", "zz" * 32, "ab" * 31, "ab" * 33, None, 5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                core.save_fingerprint(self.cfg, bad)
        self.assertFalse(os.path.exists(core.fingerprint_file(self.cfg)))

    def test_없거나_깨졌으면_빈_글(self):
        from launcher_gui import addrcode
        self.assertEqual(core.load_saved_fingerprint(self.cfg), "")
        os.makedirs(self.cfg)
        for junk in (self.FP, "mm1.%%%", "", addrcode.encode("지문이 아닌 글")):
            with open(core.fingerprint_file(self.cfg), "wb") as f:
                f.write(junk.encode("utf-8"))
            with self.subTest(junk=junk):
                self.assertEqual(core.load_saved_fingerprint(self.cfg), "", "평문이나 깨진 값, 지문 모양이 아닌 값은 받지 않는다")

    def test_launcher_json_의_평문_지문을_지우고_다른_설정은_남긴다(self):
        self.write_launcher_json(server="203.0.113.5:7979", fingerprint=self.FP, tls=True, install_dir="C:\\x")
        self.assertTrue(core.hide_saved_fingerprint(self.cfg, default=self.EXE_FP))
        self.assertEqual(self.read_launcher_json(), {"server": "203.0.113.5:7979", "tls": True, "install_dir": "C:\\x"})
        with open(os.path.join(self.cfg, "launcher.json"), encoding="utf-8") as f:
            self.assertNotIn(self.FP, f.read())

    def test_기본_지문과_다른_평문_지문은_가려서_옮겨_둔다(self):
        """사람이 `--fingerprint` 로 정해 저장된 지문을 잃지 않는다."""
        self.write_launcher_json(fingerprint=self.FP)
        core.hide_saved_fingerprint(self.cfg, default=self.EXE_FP)
        self.assertEqual(core.load_saved_fingerprint(self.cfg), self.FP)

    def test_기본_지문과_같으면_옮기지_않는다(self):
        self.write_launcher_json(fingerprint=self.EXE_FP)
        self.assertTrue(core.hide_saved_fingerprint(self.cfg, default=self.EXE_FP.upper()))
        self.assertEqual(core.load_saved_fingerprint(self.cfg), "")
        self.assertFalse(os.path.exists(core.fingerprint_file(self.cfg)))

    def test_이미_가려서_저장한_지문을_덮어쓰지_않는다(self):
        core.save_fingerprint(self.cfg, self.FP)
        self.write_launcher_json(fingerprint="ef" * 32)
        core.hide_saved_fingerprint(self.cfg, default=self.EXE_FP)
        self.assertEqual(core.load_saved_fingerprint(self.cfg), self.FP)
        self.assertNotIn("fingerprint", self.read_launcher_json())

    def test_지울_것이_없으면_아무것도_하지_않는다(self):
        self.assertFalse(core.hide_saved_fingerprint(self.cfg))
        self.write_launcher_json(tls=True)
        before = self.read_launcher_json()
        self.assertFalse(core.hide_saved_fingerprint(self.cfg))
        self.assertEqual(self.read_launcher_json(), before)

    # ---- 예비 지문 (쉼표로 잇는다) ----

    def test_valid_pins(self):
        two = f"{self.FP.upper()},{self.EXE_FP}"
        self.assertEqual(core.valid_pins(two), f"{self.FP},{self.EXE_FP}", "소문자로 바꾸고 순서를 지킨다")
        self.assertEqual(core.valid_pins(self.FP), self.FP)
        four = ",".join(c * 64 for c in "abcd")
        self.assertEqual(core.valid_pins(four), four)
        for bad in ("", None, 5, f"{self.FP},", f",{self.FP}", f"{self.FP},zz", f"{self.FP};{self.EXE_FP}",
                    f"{self.FP}, {self.EXE_FP}", four + "," + "e" * 64):
            with self.subTest(bad=bad):
                self.assertEqual(core.valid_pins(bad), "")

    def test_예비_지문까지_저장하고_읽는다(self):
        core.save_fingerprint(self.cfg, f"{self.FP},{self.EXE_FP}")
        self.assertEqual(core.load_saved_fingerprint(self.cfg), f"{self.FP},{self.EXE_FP}")
        with open(core.fingerprint_file(self.cfg), encoding="ascii") as f:
            text = f.read()
        self.assertNotIn(self.FP, text)
        self.assertNotIn(self.EXE_FP, text)

    def test_launcher_json_의_평문_예비_지문도_지우고_가려서_옮겨_둔다(self):
        self.write_launcher_json(fingerprint=f"{self.FP},{'ef' * 32}")
        self.assertTrue(core.hide_saved_fingerprint(self.cfg, default=self.EXE_FP))
        self.assertNotIn("fingerprint", self.read_launcher_json())
        self.assertEqual(core.load_saved_fingerprint(self.cfg), f"{self.FP},{'ef' * 32}")

    def test_글_속의_지문은_모두_가린다(self):
        text = f"접속 실패: {self.FP},{self.EXE_FP} 와 다름"
        masked = core.mask_fingerprints(text)
        self.assertNotIn(self.FP, masked)
        self.assertNotIn(self.EXE_FP, masked)
        self.assertEqual(masked.count("(지문)"), 2)

    def test_모양이_틀린_평문_지문도_지운다(self):
        self.write_launcher_json(fingerprint="지문이 아니다", tls=True)
        self.assertTrue(core.hide_saved_fingerprint(self.cfg, default=self.EXE_FP))
        self.assertEqual(self.read_launcher_json(), {"tls": True})
        self.assertFalse(os.path.exists(core.fingerprint_file(self.cfg)), "지문이 아닌 글은 가려서 옮기지 않는다")

    def test_글_속의_지문을_가린다(self):
        text = f"지문 {self.FP} 가 다르다 / {self.FP.upper()} / 앞 {self.FP[:12]}"
        out = core.mask_fingerprints(text)
        self.assertNotIn(self.FP, out)
        self.assertNotIn(self.FP.upper(), out)
        self.assertEqual(out.count("(지문)"), 2)
        self.assertIn(self.FP[:12], out, "64자가 아닌 짧은 토막은 그대로 둔다")

    def test_더_긴_16진수_덩어리_속의_64자는_지문이_아니다(self):
        """파일 해시처럼 64자보다 긴 덩어리를 잘라 가리지 않는다."""
        long_hex = "a" * 65
        self.assertEqual(core.mask_fingerprints(long_hex), long_hex)
        self.assertEqual(core.mask_fingerprints(12), 12, "글이 아니면 그대로")


class InstallRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.zip = os.path.join(self.tmp.name, "runtime.zip")
        self.app = os.path.join(self.tmp.name, "app")
        make_zip(self.zip, FILES)

    def test_푼다(self):
        seen = []
        core.install_runtime(self.zip, self.app, "id1", lambda d, t: seen.append((d, t)))
        rt = core.runtime_dir(self.app)
        self.assertTrue(os.path.isfile(os.path.join(rt, "python.exe")))
        self.assertEqual(open(os.path.join(rt, "Lib", "site-packages", "a", "b.py"), "rb").read(), b"x = 1\n")
        self.assertTrue(os.path.isdir(os.path.join(rt, "DLLs")))
        self.assertEqual(seen[-1][0], seen[-1][1], "마지막 진행은 100%")
        self.assertEqual(core.runtime_status(self.app, "id1"), "ok")
        self.assertFalse(os.path.exists(rt + ".new"))

    def test_상태(self):
        self.assertEqual(core.runtime_status(self.app, "id1"), "missing")
        core.install_runtime(self.zip, self.app, "id1")
        self.assertEqual(core.runtime_status(self.app, "id1"), "ok")
        self.assertEqual(core.runtime_status(self.app, "id2"), "outdated", "내장된 runtime 이 바뀌면 다시 푼다")
        self.assertEqual(core.runtime_status(self.app, None), "ok", "내장된 것이 없으면 파이썬이 있는지만 본다")

    def test_새_버전으로_바꾸면_옛_파일이_남지_않는다(self):
        core.install_runtime(self.zip, self.app, "id1")
        make_zip(self.zip, {"python.exe": b"MZ2", "new.txt": b"n"})
        core.install_runtime(self.zip, self.app, "id2")
        rt = core.runtime_dir(self.app)
        self.assertEqual(open(os.path.join(rt, "python.exe"), "rb").read(), b"MZ2")
        self.assertTrue(os.path.exists(os.path.join(rt, "new.txt")))
        self.assertFalse(os.path.exists(os.path.join(rt, "Lib")))
        self.assertFalse(os.path.exists(rt + ".old"))

    def test_zip_밖으로_나가는_이름은_거부하고_아무것도_남기지_않는다(self):
        for bad in ("../evil.txt", "/abs.txt", "C:/x.txt", "a/../../b.txt", "a//b.txt"):
            with self.subTest(name=bad):
                make_zip(self.zip, {"python.exe": b"MZ", bad: b"x"})
                with self.assertRaises(core.RuntimeInstallError):
                    core.install_runtime(self.zip, self.app, "id")
                self.assertFalse(os.path.exists(core.runtime_dir(self.app)))
                self.assertFalse(os.path.exists(core.runtime_dir(self.app) + ".new"))
                self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "evil.txt")))

    def test_python_exe_가_없는_묶음은_거부한다(self):
        make_zip(self.zip, {"x.txt": b"1"})
        with self.assertRaises(core.RuntimeInstallError):
            core.install_runtime(self.zip, self.app, "id")
        self.assertFalse(os.path.exists(core.runtime_dir(self.app)))

    def test_실패하면_옛_runtime_이_그대로다(self):
        core.install_runtime(self.zip, self.app, "id1")
        make_zip(self.zip, {"python.exe": b"MZ", "../evil": b"x"})
        with self.assertRaises(core.RuntimeInstallError):
            core.install_runtime(self.zip, self.app, "id2")
        self.assertEqual(core.runtime_status(self.app, "id1"), "ok")

    def test_깨진_zip(self):
        with open(self.zip, "wb") as f:
            f.write(b"not a zip")
        with self.assertRaises(core.RuntimeInstallError):
            core.install_runtime(self.zip, self.app, "id")
        self.assertFalse(os.path.exists(core.runtime_dir(self.app) + ".new"))

    def test_file_id(self):
        a = core.file_id(self.zip)
        self.assertEqual(len(a), 16)
        self.assertEqual(a, core.file_id(self.zip))
        make_zip(self.zip, {"python.exe": b"other"})
        self.assertNotEqual(a, core.file_id(self.zip))


class TextTests(unittest.TestCase):
    def test_진행률_읽기(self):
        self.assertEqual(core.parse_percent("  받는 중 50% (1,000 / 2,000 바이트)"), 50)
        self.assertEqual(core.parse_percent("  받는 중 100% (1 / 1 바이트)"), 100)
        self.assertEqual(core.parse_percent("  받는 중 999% (1 / 1 바이트)"), 100)
        self.assertIsNone(core.parse_percent("서버 127.0.0.1:7979 에서 최신 버전을 확인합니다."))

    def test_종료_코드_문구(self):
        for code in (2, 3, 4, 5):
            self.assertNotIn("종료 코드", core.exit_text(code))
        self.assertIn("77", core.exit_text(77))


if __name__ == "__main__":
    unittest.main()
