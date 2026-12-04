"""tools/launcher_gui/uninstall.py 단위 테스트. **임시 폴더만 쓴다** (이 PC의 실제 설치 폴더와 내 모델 폴더는 건드리지 않는다).
실행: python -m unittest discover -s tools/launcher_gui -t ."""
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (_ROOT, os.path.join(_ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from launcher_gui import uninstall as un  # noqa: E402


def write(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class Fake(unittest.TestCase):
    """임시 폴더 안에 설치된 모습을 흉내 낸다: <tmp>/Local/MM (런처 설정 + app), <tmp>/Roaming/MachineMusume (내 데이터), <tmp>/dl/MachineMusume.exe."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        self.cfg = os.path.join(self.root, "Local", "MM")
        self.app = os.path.join(self.cfg, "app")
        self.data = os.path.join(self.root, "Roaming", "MachineMusume")
        self.exe = os.path.join(self.root, "dl", un.EXE_NAME)
        # 시험이 이 PC의 실제 폴더를 가리키지 않는다는 것을 확인한다
        for p in (self.cfg, self.app, self.data, self.exe):
            self.assertTrue(p.startswith(self.root), p)

    def install(self, models=2, exe=True):
        write(os.path.join(self.app, "manifest.json"), b"{}")
        write(os.path.join(self.app, "manifest.sig"), b"sig")
        write(os.path.join(self.app, "runtime", "python.exe"), b"MZ" * 1000)
        write(os.path.join(self.app, "client", "__main__.py"), b"print(1)")
        write(os.path.join(self.cfg, "launcher.json"), b"{}")
        write(os.path.join(self.cfg, "server.mm"), b"mm1.x")
        write(os.path.join(self.cfg, "code.lock"), b"")
        write(os.path.join(self.cfg, "launcher-gui.log"), b"log")
        write(os.path.join(self.cfg, "launcher-code.log"), b"log")
        write(os.path.join(self.cfg, "code", "launcher", "x.py"), b"1")
        write(os.path.join(self.data, "client.json"), b"{}")
        for i in range(1, models + 1):
            write(os.path.join(self.data, "models", f"m{i}", "bundle.mmb"), b"B" * 100)
            write(os.path.join(self.data, "models", f"m{i}", "meta.json"), b"{}")
        write(os.path.join(self.data, "replays", "a.mmrp"), b"R")
        if exe:
            write(self.exe, b"MZ")

    def plan(self, **kw):
        kw.setdefault("exe", self.exe)
        return un.make_plan(self.cfg, self.app, client_dir=self.data, **kw)


class PlanTests(Fake):
    def test_설치한_것을_종류별로_모은다(self):
        self.install(models=3)
        plan = self.plan()
        self.assertEqual([t.key for t in plan.targets], ["program", "launcher", "data"])
        self.assertEqual(plan.models, 3)
        self.assertEqual(plan.exe, self.exe)
        program, launcher, data = plan.targets
        self.assertEqual([i.path for i in program.items], [self.app])
        self.assertEqual(sorted(os.path.basename(i.path) for i in launcher.items), ["code", "code.lock", "launcher-code.log", "launcher-gui.log", "launcher.json", "server.mm"])
        self.assertEqual(sorted(os.path.basename(i.path) for i in data.items), ["client.json", "models", "replays"])
        self.assertFalse(plan.problems)
        self.assertFalse(plan.empty)
        self.assertGreater(program.size, 2000)

    def test_프로그램_폴더는_설정_폴더_안에서도_따로_한_번만_센다(self):
        self.install()
        launcher = self.plan().targets[1]
        self.assertNotIn(self.app, [i.path for i in launcher.items])
        self.assertNotIn(self.app, launcher.unknown)

    def test_모르는_파일은_지우지_않을_것으로_모은다(self):
        self.install()
        write(os.path.join(self.cfg, "notes.txt"))
        write(os.path.join(self.data, "backup", "x.bin"))
        plan = self.plan()
        self.assertEqual([os.path.basename(u) for u in plan.targets[1].unknown], ["notes.txt"])
        self.assertEqual([os.path.basename(u) for u in plan.targets[2].unknown], ["backup"])

    def test_없는_폴더는_계획에_들어가지_않는다(self):
        plan = self.plan()
        self.assertTrue(plan.empty)
        self.assertEqual(plan.models, 0)
        self.assertFalse(any(t.exists for t in plan.targets))

    def test_표식이_없는_폴더는_지우지_않는다(self):
        """이름이 같은 다른 프로그램의 폴더일 수 있다."""
        write(os.path.join(self.cfg, "somebody-elses.dat"))
        write(os.path.join(self.data, "photos", "a.jpg"))
        plan = self.plan()
        self.assertEqual(len(plan.problems), 2)
        self.assertTrue(all(t.problem and not t.items for t in plan.targets[1:]))
        self.assertTrue(plan.empty)

    def test_프로그램_폴더는_서명_표식이_둘_다_있어야_한다(self):
        write(os.path.join(self.app, "manifest.json"), b"{}")
        write(os.path.join(self.app, "other.txt"))
        plan = self.plan()
        self.assertIn("manifest.sig", plan.targets[0].problem)
        self.assertFalse(plan.targets[0].items)

    def test_exe_는_이름이_맞을_때만_지운다(self):
        self.install()
        other = os.path.join(self.root, "dl", "notepad.exe")
        write(other)
        self.assertEqual(self.plan(exe=other).exe, "")
        self.assertEqual(self.plan(exe=None).exe, "")
        self.assertEqual(self.plan(exe=os.path.join(self.root, "dl", "nope", un.EXE_NAME)).exe, "", "없는 파일")
        self.assertEqual(self.plan().exe, self.exe)

    def test_내_모델_수만_센다(self):
        self.install(models=2)
        os.makedirs(os.path.join(self.data, "models", "notamodel"))
        write(os.path.join(self.data, "models", "m9.txt"))
        self.assertEqual(un.count_models(self.data), 2)
        self.assertEqual(un.count_models(os.path.join(self.root, "none")), 0)


class ProtectedPathTests(Fake):
    def test_드라이브_루트와_홈_폴더와_그_윗_폴더는_지우지_않는다(self):
        home = os.path.join(self.root, "Users", "me")
        os.makedirs(home)
        write(os.path.join(home, "launcher.json"))                # 표식이 있어도
        with mock.patch.dict(os.environ, {"USERPROFILE": home, "HOME": home}):
            for guarded in (home, os.path.dirname(home), os.path.abspath(os.sep)):
                with self.subTest(path=guarded):
                    self.assertTrue(un._is_protected(guarded))
                    t = un._plan_listed("launcher", "런처 설정", guarded, un.LAUNCHER_FILES, un.LAUNCHER_DIRS, un.LAUNCHER_PATTERNS, ("launcher.json",))
                    self.assertTrue(t.problem and not t.items)
        self.assertTrue(os.path.exists(os.path.join(home, "launcher.json")))

    def test_프로그램_폴더가_홈이어도_지우지_않는다(self):
        home = os.path.join(self.root, "Users", "me")
        write(os.path.join(home, "manifest.json"))
        write(os.path.join(home, "manifest.sig"))
        with mock.patch.dict(os.environ, {"USERPROFILE": home, "HOME": home}):
            t = un._plan_program(home)
        self.assertTrue(t.problem and not t.items)

    def test_홈_안의_일반_폴더는_보호하지_않는다(self):
        home = os.path.join(self.root, "Users", "me")
        with mock.patch.dict(os.environ, {"USERPROFILE": home, "HOME": home}):
            self.assertFalse(un._is_protected(os.path.join(home, "AppData", "Local", "MM")))


class LinkTests(Fake):
    def link(self, target, name):
        try:
            os.symlink(target, name, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("이 환경에서는 심볼릭 링크를 만들 수 없다")

    def test_링크는_따라가지_않고_링크만_지운다(self):
        self.install()
        outside = os.path.join(self.root, "outside")
        write(os.path.join(outside, "keep.txt"), b"keep")
        os.remove(os.path.join(self.cfg, "code", "launcher", "x.py"))
        os.rmdir(os.path.join(self.cfg, "code", "launcher"))
        os.rmdir(os.path.join(self.cfg, "code"))
        self.link(outside, os.path.join(self.cfg, "code"))
        plan = self.plan()
        self.assertTrue(next(i for i in plan.targets[1].items if i.path.endswith("code")).link)
        res = un.execute(plan)
        self.assertTrue(res.ok, res.failed)
        self.assertEqual(open(os.path.join(outside, "keep.txt"), "rb").read(), b"keep", "링크가 가리키는 곳은 그대로")
        self.assertFalse(os.path.lexists(os.path.join(self.cfg, "code")))

    def test_설정_폴더_자체가_링크이면_지우지_않는다(self):
        real = os.path.join(self.root, "real")
        write(os.path.join(real, "launcher.json"))
        os.makedirs(os.path.dirname(self.cfg), exist_ok=True)
        self.link(real, self.cfg)
        plan = un.make_plan(self.cfg, self.app, client_dir=self.data)
        self.assertIn("링크", plan.targets[1].problem)
        res = un.execute(plan)
        self.assertTrue(os.path.exists(os.path.join(real, "launcher.json")))
        self.assertFalse(res.ok)


class ExecuteTests(Fake):
    def test_전부_지운다(self):
        self.install()
        res = un.execute(self.plan())
        self.assertTrue(res.ok, res.failed)
        self.assertFalse(os.path.exists(self.app))
        self.assertFalse(os.path.exists(self.cfg), "비었으면 설정 폴더도 지운다")
        self.assertFalse(os.path.exists(self.data), "비었으면 내 데이터 폴더도 지운다 (내 모델 포함)")
        self.assertTrue(os.path.exists(self.exe), "exe 는 execute 가 지우지 않는다")
        self.assertTrue(os.path.isdir(os.path.dirname(self.cfg)), "윗 폴더(Local)는 남긴다")
        self.assertTrue(os.path.isdir(os.path.dirname(self.data)), "윗 폴더(Roaming)는 남긴다")

    def test_모르는_파일이_있으면_그것과_폴더는_남는다(self):
        self.install()
        write(os.path.join(self.data, "backup", "mine.mmb"), b"precious")
        res = un.execute(self.plan())
        self.assertTrue(res.ok)
        self.assertEqual([os.path.basename(k) for k in res.kept], ["backup"])
        self.assertEqual(open(os.path.join(self.data, "backup", "mine.mmb"), "rb").read(), b"precious")
        self.assertFalse(os.path.exists(os.path.join(self.data, "models")))
        self.assertFalse(os.path.exists(os.path.join(self.data, "client.json")))

    def test_지우기_전에는_아무것도_지우지_않는다(self):
        self.install()
        self.plan()
        un.describe(self.plan())
        self.assertTrue(os.path.exists(os.path.join(self.data, "models", "m1", "bundle.mmb")))

    def test_읽기_전용_파일도_지운다(self):
        self.install()
        ro = os.path.join(self.app, "client", "__main__.py")
        os.chmod(ro, stat.S_IREAD)
        res = un.execute(self.plan())
        self.assertTrue(res.ok, res.failed)
        self.assertFalse(os.path.exists(self.app))

    def test_하나가_실패해도_나머지는_계속한다(self):
        self.install()
        real = un.remove_path

        def flaky(path, *a, **k):
            return "사용 중" if path.endswith("launcher.json") else real(path, retries=1, wait=0)
        with mock.patch.object(un, "remove_path", flaky):
            res = un.execute(self.plan())
        self.assertFalse(res.ok)
        self.assertEqual([(os.path.basename(p), why) for p, why in res.failed], [("launcher.json", "사용 중")])
        self.assertFalse(os.path.exists(self.app))
        self.assertFalse(os.path.exists(os.path.join(self.data, "models")), "내 데이터도 계속 지운다")
        self.assertTrue(os.path.exists(os.path.join(self.cfg, "launcher.json")))
        self.assertTrue(os.path.isdir(self.cfg), "못 지운 것이 있으면 폴더가 남는다")

    def test_안전_검사에_걸린_곳은_건너뛰고_알린다(self):
        write(os.path.join(self.cfg, "stranger.dat"))
        res = un.execute(self.plan())
        self.assertFalse(res.ok)
        self.assertEqual([label for label, _ in res.skipped], ["런처 설정"])
        self.assertTrue(os.path.exists(os.path.join(self.cfg, "stranger.dat")))

    def test_진행을_알린다(self):
        self.install()
        seen = []
        un.execute(self.plan(), on_progress=seen.append)
        self.assertTrue(any("프로그램" in s for s in seen))
        self.assertTrue(any("내 데이터" in s and "models" in s for s in seen))

    def test_두_번_해도_오류가_없다(self):
        self.install()
        un.execute(self.plan())
        res = un.execute(self.plan())
        self.assertTrue(res.ok)
        self.assertEqual(res.removed, [])

    def test_remove_path_는_없는_것에_빈_글을_돌려준다(self):
        self.assertEqual(un.remove_path(os.path.join(self.root, "nothing")), "")

    def test_remove_path_의_실패_이유(self):
        write(os.path.join(self.root, "f.txt"))
        with mock.patch.object(un.os, "unlink", side_effect=PermissionError(13, "액세스가 거부되었습니다")), \
                mock.patch.object(un.os, "chmod", side_effect=PermissionError(13, "액세스가 거부되었습니다")):
            self.assertEqual(un.remove_path(os.path.join(self.root, "f.txt"), retries=2, wait=0), "액세스가 거부되었습니다")


class ExeRemovalTests(unittest.TestCase):
    def test_명령(self):
        cmd = un.exe_removal_command(r"C:\Users\me\Downloads\MachineMusume.exe")
        self.assertEqual(cmd[:3], ["cmd.exe", "/d", "/c"])
        self.assertIn(r'del /f /q "C:\Users\me\Downloads\MachineMusume.exe"', cmd[3])
        self.assertIn("ping 127.0.0.1", cmd[3], "실행 중인 exe 가 끝나길 기다린다")

    def test_윈도우가_아닌_곳에서도_윈도우_경로의_이름을_본다(self):
        """리눅스의 os.path.basename 은 역슬래시를 구분자로 보지 않는다. 이름 검사는 어느 쪽이든 같아야 한다(서버 PC 의 리눅스 시험이 이것으로 깨졌다)."""
        import posixpath
        from unittest import mock
        bs = chr(92)
        with mock.patch.object(un.os.path, "basename", posixpath.basename):
            self.assertIsNotNone(un.exe_removal_command("C:" + bs + "Users" + bs + "me" + bs + "Downloads" + bs + "MachineMusume.exe"))
            self.assertIsNone(un.exe_removal_command("C:" + bs + "Users" + bs + "me" + bs + "Downloads" + bs + "notepad.exe"))
        for path, name in (("C:" + bs + "a" + bs + "b.exe", "b.exe"), ("/a/b.exe", "b.exe"), ("b.exe", "b.exe"), ("C:" + bs + "a" + bs + "b" + bs, "b"), ("", "")):
            with self.subTest(path=path):
                self.assertEqual(un._file_name(path), name)

    def test_이름이_다르거나_위험한_글자가_있으면_만들지_않는다(self):
        for bad in (r"C:\x\notepad.exe", r"C:\a&b\MachineMusume.exe", r"C:\50%\MachineMusume.exe", 'C:\\a"b\\MachineMusume.exe', "", None,
                    r"C:\a^b\MachineMusume.exe", "C:\\a\nb\\MachineMusume.exe"):
            with self.subTest(bad=bad):
                self.assertIsNone(un.exe_removal_command(bad))

    def test_윈도우에서는_창_없이_띄운다(self):
        with mock.patch.object(un.os, "name", "nt"), mock.patch.object(un.subprocess, "Popen") as popen:
            self.assertTrue(un.schedule_exe_removal(r"C:\x\MachineMusume.exe"))
        args, kwargs = popen.call_args
        self.assertEqual(args[0][0], "cmd.exe")
        self.assertFalse(kwargs.get("shell"), "셸을 거치지 않는다")

    def test_윈도우가_아니면_띄우지_않는다(self):
        with mock.patch.object(un.os, "name", "posix"), mock.patch.object(un.subprocess, "Popen") as popen:
            self.assertFalse(un.schedule_exe_removal("/x/MachineMusume.exe"))
        popen.assert_not_called()

    def test_띄우지_못하면_False(self):
        with mock.patch.object(un.os, "name", "nt"), mock.patch.object(un.subprocess, "Popen", side_effect=OSError("x")):
            self.assertFalse(un.schedule_exe_removal(r"C:\x\MachineMusume.exe"))


class DescribeTests(Fake):
    def test_무엇이_지워지는지_알려_준다(self):
        self.install(models=3)
        write(os.path.join(self.data, "backup", "x"))
        text = un.describe(self.plan())
        self.assertIn("되돌릴 수 없습니다", text)
        self.assertIn(self.app, text)
        self.assertIn(self.data, text)
        self.assertIn("내 모델 3개", text)
        self.assertIn(self.exe, text)
        self.assertIn("1개는 지우지 않습니다", text)
        self.assertIn("서버의 계정과 서버에 올려 둔 대표 모델은 지워지지 않습니다", text)

    def test_모델이_없으면_모델_수를_말하지_않는다(self):
        self.install(models=0)
        self.assertNotIn("내 모델", un.describe(self.plan()))

    def test_지우지_않는_곳은_이유를_말한다(self):
        write(os.path.join(self.cfg, "stranger.dat"))
        write(os.path.join(self.data, "client.json"))
        text = un.describe(self.plan())
        self.assertIn("지우지 않음", text)


class RunTests(Fake):
    def run_it(self, confirm=True, **kw):
        asked, told, sched = [], [], []
        kw.setdefault("exe", self.exe)
        result = un.run(self.cfg, self.app, confirm=lambda t: asked.append(t) or confirm, notify=told.append, client_dir=self.data,
                        schedule=lambda e: sched.append(e) or True, **kw)
        return result, asked, told, sched

    def test_확인하면_지우고_exe_를_예약한다(self):
        self.install()
        result, asked, told, sched = self.run_it()
        self.assertTrue(result)
        self.assertEqual(len(asked), 1)
        self.assertFalse(os.path.exists(self.app) or os.path.exists(self.cfg) or os.path.exists(self.data))
        self.assertEqual(sched, [self.exe])
        self.assertIn("지웠습니다", told[0])
        self.assertIn("이 창이 닫힌 뒤에", told[0])

    def test_취소하면_아무것도_지우지_않는다(self):
        self.install()
        result, asked, told, sched = self.run_it(confirm=False)
        self.assertFalse(result)
        self.assertEqual((told, sched), ([], []))
        self.assertTrue(os.path.exists(os.path.join(self.data, "models", "m1", "bundle.mmb")))
        self.assertTrue(os.path.exists(os.path.join(self.app, "manifest.json")))

    def test_지우기_직전에_before_delete_를_부른다(self):
        self.install()
        state = []
        self.run_it(before_delete=lambda: state.append(os.path.exists(self.app)))
        self.assertEqual(state, [True], "이때까지는 아무것도 지워지지 않았다 (열어 둔 로그를 닫을 기회)")

    def test_취소하면_before_delete_도_부르지_않는다(self):
        self.install()
        called = []
        self.run_it(confirm=False, before_delete=lambda: called.append(1))
        self.assertEqual(called, [])

    def test_지울_것이_없으면_알리고_묻지_않는다(self):
        result, asked, told, sched = self.run_it(exe=None)
        self.assertFalse(result)
        self.assertEqual(asked, [])
        self.assertIn("지울 것이 없습니다", told[0])

    def test_일부를_못_지우면_exe_는_남긴다(self):
        self.install()
        real = un.remove_path
        with mock.patch.object(un, "remove_path", lambda p, *a, **k: "사용 중" if p.endswith("client.json") else real(p, retries=1, wait=0)):
            result, asked, told, sched = self.run_it()
        self.assertTrue(result)
        self.assertEqual(sched, [], "다시 해 볼 수 있게 exe 를 남긴다")
        self.assertIn("일부를 지우지 못했습니다", told[0])
        self.assertIn("client.json", told[0])
        self.assertIn(self.exe, told[0], "직접 지울 위치를 알려 준다")

    def test_exe_가_아닌_실행이면_exe_는_다루지_않는다(self):
        self.install()
        result, asked, told, sched = self.run_it(exe=None)
        self.assertTrue(result)
        self.assertEqual(sched, [])
        self.assertNotIn("런처 프로그램", told[0])
        self.assertNotIn("런처 프로그램", asked[0])

    def test_예약을_못_하면_직접_지우라고_알린다(self):
        self.install()
        told = []
        un.run(self.cfg, self.app, confirm=lambda t: True, notify=told.append, client_dir=self.data, exe=self.exe, schedule=lambda e: False)
        self.assertIn("직접 지워 주세요", told[0])


class TwoStepTests(Fake):
    """화면은 확인(prepare)과 삭제(carry_out)를 나눠서 부른다 (삭제는 다른 스레드에서)."""

    def test_확인하기_전에는_prepare_가_아무것도_지우지_않는다(self):
        self.install()
        asked = []
        plan = un.prepare(self.cfg, self.app, confirm=lambda t: asked.append(t) or True, notify=lambda t: None, client_dir=self.data, exe=self.exe)
        self.assertIsNotNone(plan)
        self.assertEqual(len(asked), 1)
        self.assertTrue(os.path.exists(os.path.join(self.data, "models", "m1", "bundle.mmb")))

    def test_취소하면_prepare_는_None(self):
        self.install()
        self.assertIsNone(un.prepare(self.cfg, self.app, confirm=lambda t: False, notify=lambda t: None, client_dir=self.data))
        self.assertTrue(os.path.exists(self.app))

    def test_carry_out_은_지우고_결과를_알린다(self):
        self.install()
        plan = un.prepare(self.cfg, self.app, confirm=lambda t: True, notify=lambda t: None, client_dir=self.data, exe=self.exe)
        told, sched = [], []
        res = un.carry_out(plan, notify=told.append, schedule=lambda e: sched.append(e) or True)
        self.assertTrue(res.ok)
        self.assertEqual(sched, [self.exe])
        self.assertIn("지웠습니다", told[0])
        self.assertFalse(os.path.exists(self.data))


class SweepTests(Fake):
    """제거 뒤에 런처 코드 갱신 기록(commit)이 지운 폴더를 다시 만들 수 있다. 그것만 다시 치운다."""

    def test_다시_만들어진_코드_기록을_치우고_빈_폴더도_지운다(self):
        write(os.path.join(self.cfg, "code", "state.json"), b"{}")
        write(os.path.join(self.cfg, "code.lock"), b"")
        self.assertTrue(un.sweep(self.cfg))
        self.assertFalse(os.path.exists(self.cfg))

    def test_못_지운_다른_설정은_건드리지_않는다(self):
        write(os.path.join(self.cfg, "code", "state.json"), b"{}")
        write(os.path.join(self.cfg, "launcher.json"), b"{}")
        self.assertTrue(un.sweep(self.cfg))
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "code")))
        self.assertTrue(os.path.exists(os.path.join(self.cfg, "launcher.json")), "청소는 코드 갱신이 만드는 것만 지운다")

    def test_치울_것이_없으면_False(self):
        self.assertFalse(un.sweep(self.cfg))
        write(os.path.join(self.cfg, "launcher.json"), b"{}")
        self.assertFalse(un.sweep(self.cfg))
        self.assertTrue(os.path.exists(os.path.join(self.cfg, "launcher.json")))

    def test_표식이_없는_폴더는_치우지_않는다(self):
        write(os.path.join(self.cfg, "stranger.dat"))
        self.assertFalse(un.sweep(self.cfg))
        self.assertTrue(os.path.exists(os.path.join(self.cfg, "stranger.dat")))


class DisarmTests(Fake):
    """제거 뒤에 런처 코드 갱신의 commit 이 지운 폴더를 되살리지 못한다 (옛 exe 의 entry.py 는 이것을 모른다)."""

    def state_path(self):
        return os.path.join(self.cfg, "code", "state.json")

    def make_session(self, version="v1"):
        from launcher import bootstrap
        write(self.state_path(), ('{"bad": [], "pending": "%s"}' % version).encode())
        return bootstrap.Session(source="disk", version=version, state_path=self.state_path())

    def test_commit_이_상태_파일을_쓰는_것을_막는다(self):
        s = self.make_session()
        self.assertGreaterEqual(un.disarm_code_update_commit(), 1)
        shutil_rmtree(os.path.join(self.cfg, "code"))
        self.assertFalse(s.commit(0))
        self.assertFalse(os.path.exists(self.state_path()), "지운 폴더가 다시 만들어지지 않는다")

    def test_막지_않은_세션은_commit_이_상태_파일을_고친다(self):
        """위 시험이 의미가 있다는 것을 보이는 대조군."""
        s = self.make_session("v2")
        self.assertTrue(s.commit(0))
        with open(self.state_path(), encoding="ascii") as f:
            self.assertIn('"pending": null', f.read())

    def test_세션이_없으면_0(self):
        import gc
        gc.collect()
        n = un.disarm_code_update_commit()
        self.assertGreaterEqual(n, 0)

    def test_타이머가_늦게_commit_해도_막혀_있다(self):
        import threading
        s = self.make_session()
        un.disarm_code_update_commit()
        shutil_rmtree(os.path.join(self.cfg, "code"))
        t = threading.Timer(0.05, s.commit)
        t.start()
        t.join()
        self.assertFalse(os.path.exists(self.state_path()))


def shutil_rmtree(path):
    import shutil
    shutil.rmtree(path, ignore_errors=True)


class CompatibilityTests(unittest.TestCase):
    def test_이미_나간_exe_에_없을_수_있는_모듈을_쓰지_않는다(self):
        """런처 코드 갱신으로 이 파일이 옛 exe 에 가면, exe 에 없는 모듈을 쓰는 순간 코드 전체를 거부당한다."""
        with open(un.__file__, encoding="utf-8") as f:
            text = f.read()
        for module in ("dataclasses", "pathlib", "typing", "ctypes", "winreg"):
            self.assertNotIn(f"import {module}", text)
            self.assertNotIn(f"from {module} import", text)


class LocationTests(unittest.TestCase):
    def test_내_데이터_폴더는_클라이언트와_같은_규칙이다(self):
        with mock.patch.dict(os.environ, {"MACHINEMUSUME_CONFIG_DIR": r"D:\mm-test"}):
            self.assertEqual(un.default_client_dir(), r"D:\mm-test")
        env = {k: v for k, v in os.environ.items() if k != "MACHINEMUSUME_CONFIG_DIR"}
        env["APPDATA"] = r"C:\fake\Roaming"
        env["XDG_CONFIG_HOME"] = "/fake/config"
        with mock.patch.dict(os.environ, env, clear=True):
            if os.name == "nt":
                self.assertEqual(un.default_client_dir(), os.path.join(r"C:\fake\Roaming", "MachineMusume"))
            else:
                self.assertEqual(un.default_client_dir(), os.path.join("/fake/config", "machinemusume"))

    def test_클라이언트의_설정_폴더_규칙과_어긋나지_않는다(self):
        """exe 에는 client 가 없어서 규칙을 다시 적었다. 저장소에서는 같은 값이어야 한다."""
        try:
            from client.net import settings
        except ImportError:
            self.skipTest("client 를 가져올 수 없다")
        self.assertEqual(un.default_client_dir(), settings.config_dir())


if __name__ == "__main__":
    unittest.main()
