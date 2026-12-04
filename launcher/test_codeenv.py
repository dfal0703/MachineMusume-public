"""런처 코드 갱신의 시험 도구(launcher/bootstrap.py 시험과 tests/test_code_update.py 가 함께 쓴다). 시험이 아니라 환경을 만든다.

임시 폴더 안에 서버 PC 의 릴리스 폴더(launcher/ 는 진짜 코드에 표식을 더한 것, tools/launcher_gui/ 는 가짜 창), 서명 키, baseline 의 가짜 launcher_gui,
설정 폴더, 그리고 새 파이썬 프로세스에서 `use_newest_code` 를 부르는 driver 를 만든다. **새 프로세스**인 까닭: 갈아 끼우기가 `launcher*` 를 sys.modules 에서
지우고 다시 import 하므로 시험 프로세스 자신의 모듈이 바뀌면 안 된다.
"""
import json
import os
import shutil
import subprocess
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import ed25519, make_update  # noqa: E402

DRIVER = r'''
import json, os, sys
sys.path.insert(0, os.environ["MM_TEST_REPO"])
sys.path.insert(1, os.environ["MM_TEST_BASELINE"])
sys.dont_write_bytecode = True      # 저장소에 .pyc 를 남기지 않으려고 baseline 을 올릴 때만 켠다
from launcher import bootstrap
sys.dont_write_bytecode = False     # 여기서부터는 bootstrap 이 스스로 켜야 한다(디스크 코드 폴더에 .pyc 를 쓰면 낯선 파일이 된다)
cfg = json.loads(sys.argv[1])
pub = bytes.fromhex(cfg["pub"]) if cfg.get("pub") else None
session = bootstrap.use_newest_code(cfg["argv"], cfg.get("bundle"), commit_after=None, public_key=pub, sync_timeout=cfg.get("timeout", 3.0), lock_timeout=cfg.get("lock_timeout", 5.0))
flag = sys.dont_write_bytecode
sys.dont_write_bytecode = True
import launcher, launcher_gui.app as app
if "commit" in cfg:
    session.commit(cfg["commit"])
print("RESULT " + json.dumps({"source": session.source, "version": session.version, "notes": session.notes, "main": app.MAIN,
                              "gui_file": app.__file__, "launcher_file": launcher.__file__, "code": getattr(launcher, "CODE", None),
                              "bytecode_off": flag, "env": os.environ.get("MM_LAUNCHER_CODE"),
                              "loaded": sorted(n for n in sys.modules if n.startswith("launcher") and sys.modules[n] is not None)}))
'''


class CodeEnv:
    def __init__(self, tmp):
        self.tmp = tmp
        self.key = os.path.join(tmp, "update-signing.key")
        make_update.genkey(self.key)
        self.secret = make_update.read_secret(self.key)
        self.public = ed25519.public_key(self.secret)
        self.baseline = os.path.join(tmp, "baseline")           # exe 안의 launcher_gui 를 흉내 낸다 (launcher 는 진짜 저장소의 것)
        os.makedirs(os.path.join(self.baseline, "launcher_gui"))
        open(os.path.join(self.baseline, "launcher_gui", "__init__.py"), "w").close()
        with open(os.path.join(self.baseline, "launcher_gui", "app.py"), "w", encoding="utf-8") as f:
            f.write('MAIN = "baseline"\n')
        self.config = os.path.join(tmp, "config")
        self.bundle = os.path.join(tmp, "bundle")               # exe 의 번들 폴더(launcher_version.txt, exe_build.txt, defaults.json)
        os.makedirs(self.bundle)
        self.driver = os.path.join(tmp, "driver", "driver.py")
        os.makedirs(os.path.dirname(self.driver))
        with open(self.driver, "w", encoding="utf-8") as f:
            f.write(DRIVER)
        self.code_dir = os.path.join(self.config, "code")

    # ---- 서버 PC 의 릴리스에서 코드 묶음 만들기 ----

    def release(self, version, main=None, broken=None, min_exe=0, extra=None):
        """서명된 코드 묶음(update-code 폴더)을 만들어 경로를 돌려준다. main: 가짜 launcher_gui.app 의 MAIN 값(기본 version).
        broken: 'import'(app 을 import 하면 예외), 'exit'(SystemExit), 'nolauncher'(launcher/ 를 빼고 만들기: 어긋난 묶음) 또는 None."""
        root = os.path.join(self.tmp, "rel-" + version.replace("/", "_") + ("-" + broken if broken else ""))
        shutil.rmtree(root, ignore_errors=True)
        shutil.copytree(os.path.join(_ROOT, "launcher"), os.path.join(root, "launcher"), ignore=shutil.ignore_patterns("__pycache__", "test_*"))
        with open(os.path.join(root, "launcher", "__init__.py"), "a", encoding="utf-8") as f:
            f.write(f'\nCODE = "{version}"\n')
        gui = os.path.join(root, "tools", "launcher_gui")
        os.makedirs(gui)
        open(os.path.join(gui, "__init__.py"), "w").close()
        body = {"import": "raise RuntimeError('새 코드가 깨졌다(시험)')\n", "exit": "raise SystemExit('새 코드가 끝내려 한다(시험)')\n"}.get(broken, "")
        with open(os.path.join(gui, "app.py"), "w", encoding="utf-8") as f:
            f.write(f'{body}MAIN = "{main or version}"\n')
        for rel, text in (extra or {}).items():                 # 코드 묶음에 더 넣을 파일(예: launcher/zz_extra.py)
            with open(os.path.join(root, *rel.split("/")), "w", encoding="utf-8") as f:
                f.write(text)
        make_update.build_code(root, version, "c-" + version, self.key, min_exe=min_exe)
        return os.path.join(root, "update-code")

    def install(self, update_code_dir):
        """update-code 폴더를 설정 폴더의 code/ 로 복사한다(= updater.sync 가 한 결과). state.json 은 sync 가 건드리지 않으므로 그대로 둔다."""
        os.makedirs(self.code_dir, exist_ok=True)
        for name in ("launcher", "launcher_gui"):
            shutil.rmtree(os.path.join(self.code_dir, name), ignore_errors=True)
            shutil.copytree(os.path.join(update_code_dir, "files", name), os.path.join(self.code_dir, name))
        for name in ("manifest.json", "manifest.sig"):
            shutil.copyfile(os.path.join(update_code_dir, name), os.path.join(self.code_dir, name))

    def set_bundle(self, version=None, exe_build=None, server=None):
        for name, value in (("launcher_version.txt", version), ("exe_build.txt", None if exe_build is None else str(exe_build))):
            if value is not None:
                with open(os.path.join(self.bundle, name), "w", encoding="ascii") as f:
                    f.write(value)
        if server is not None:
            with open(os.path.join(self.bundle, "defaults.json"), "w", encoding="utf-8") as f:
                json.dump({"server": server}, f)

    # ---- 새 프로세스에서 실행 ----

    def run(self, *extra_argv, commit=None, env=None, use_pub=True, bundle=True, timeout=3.0, pub=None, lock_timeout=5.0):
        """use_newest_code 를 새 프로세스에서 부르고 결과(dict)를 돌려준다. 프로세스가 비정상 종료하면 AssertionError."""
        cfg = {"argv": ["--config-dir", self.config, *extra_argv], "bundle": self.bundle if bundle else None, "timeout": timeout, "lock_timeout": lock_timeout}
        if use_pub:
            cfg["pub"] = (pub or self.public).hex()
        if commit is not None:
            cfg["commit"] = commit
        full_env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "MM_"))}
        full_env.update({"MM_TEST_REPO": _ROOT, "MM_TEST_BASELINE": self.baseline, **(env or {})})
        r = subprocess.run([sys.executable, "-X", "utf8", "-B", self.driver, json.dumps(cfg)], capture_output=True, env=full_env, timeout=120)
        out = r.stdout.decode("utf-8", "replace")
        lines = [ln for ln in out.splitlines() if ln.startswith("RESULT ")]
        assert r.returncode == 0 and lines, f"driver 실패 (종료 {r.returncode})\n{out}\n{r.stderr.decode('utf-8', 'replace')}"
        return json.loads(lines[-1][len("RESULT "):])

    def selftest(self, files_dir):
        """bootstrap.selftest(files_dir) 를 새 프로세스에서 부르고 결과(None 또는 이유 글)를 돌려준다."""
        code = ("import json, os, sys\nsys.path.insert(0, os.environ['MM_TEST_REPO']); sys.path.insert(1, os.environ['MM_TEST_BASELINE'])\n"
                "sys.dont_write_bytecode = True\nfrom launcher import bootstrap\nprint('RESULT ' + json.dumps(bootstrap.selftest(sys.argv[1])))\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "MM_"))}
        env.update({"MM_TEST_REPO": _ROOT, "MM_TEST_BASELINE": self.baseline})
        r = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", code, files_dir], capture_output=True, env=env, timeout=120)
        lines = [ln for ln in r.stdout.decode("utf-8", "replace").splitlines() if ln.startswith("RESULT ")]
        assert r.returncode == 0 and lines, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
        return json.loads(lines[-1][len("RESULT "):])

    def state(self):
        try:
            with open(os.path.join(self.code_dir, "state.json"), "r", encoding="utf-8") as f:
                return json.load(f)
        except OSError:
            return None
