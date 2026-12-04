"""client/training/model_code_rules.txt (모델 파이썬 코드 작성 규칙)가 코드와 어긋나지 않는지 본다: 관측·행동 표, 한도, 연산량 표, 오류 메시지, 쓰는 함수, 그리고
**문서의 완성된 예를 실제로 돌려 본다.** 실행: python -m unittest discover -s client/training -t .  (numpy, wasmtime, mujoco 필요)"""
import ast
import contextlib
import importlib.util
import io
import os
import re
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

DOC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "model_code_rules.txt")
HAVE = all(importlib.util.find_spec(m) is not None for m in ("numpy", "wasmtime", "mujoco"))


def read_doc():
    with open(DOC, encoding="utf-8") as f:
        return f.read()


def read_source(*parts):
    with open(os.path.join(_ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def table_rows(text, header_start):
    """header_start 로 시작하는 표 머리줄 다음의 데이터 줄들(셀 목록)."""
    lines = text.splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith(header_start))
    rows = []
    for line in lines[i + 2:]:
        if not line.startswith("|"):
            break
        rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return rows


def python_blocks(text):
    return re.findall(r"```python\n(.*?)```", text, re.DOTALL)


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class DocMatchesCodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = read_doc()

    def test_문서가_있고_앱이_읽을_수_있는_이름이다(self):
        """업데이트에서 .md 는 빠진다(launcher/manifest.py). 사용자 PC에 배포되려면 .txt 여야 한다."""
        from launcher import manifest
        self.assertTrue(DOC.endswith(".txt"))
        self.assertFalse(manifest.is_excluded("client/training/model_code_rules.txt"), "배포에서 빠지면 안 된다")
        manifest.check_path("client/training/model_code_rules.txt")

    def test_관측_표가_arena_OBS_LAYOUT_과_같다(self):
        from sim import OBS_DIM
        from sim.arena import OBS_LAYOUT
        rows = table_rows(self.doc, "| 위치 | 이름 |")
        doc = []
        for pos, name, _ in rows:
            a, _, b = pos.partition(":")
            doc.append((name.strip("`"), int(a), int(b) if b else int(a) + 1))
        self.assertEqual(doc, [tuple(x) for x in OBS_LAYOUT])
        self.assertEqual(OBS_LAYOUT[-1][2], OBS_DIM)
        self.assertIn(f"길이 {OBS_DIM}", self.doc)

    def test_행동과_관절_표가_유닛_정의와_같다(self):
        from sim import ACT_DIM
        from sim import unit
        rows = table_rows(self.doc, "| 번호 | 관절 |")
        doc = {}
        for numbers, names, rng, gear in rows:
            ids = [int(n) for n in numbers.split(",")]
            joint_names = [n.strip("` ").split(" ")[0].strip("`") for n in names.split(",")]
            lo, hi = (float(x) for x in rng.split("~"))
            for i, jn in zip(ids, [n.strip("`") for n in re.findall(r"`([a-z_]+)`", names)]):
                doc[i] = (jn, lo, hi, float(gear))
        self.assertEqual(len(doc), ACT_DIM)
        by_name = {f"{j.name}{b.name[b.name.rindex('_'):]}": j for b in unit.BODIES for j in b.joints}
        for i, name in enumerate(unit.JOINT_ORDER):
            jn, lo, hi, gear = doc[i]
            j = by_name[name]
            self.assertEqual((jn, (lo, hi), gear), (name, tuple(float(x) for x in j.range_deg), j.gear), f"{i}번 관절")
        self.assertIn(f"길이 {ACT_DIM}", self.doc)

    def test_환경_상수(self):
        from sim import CONTROL_HZ, INTERFACE_VERSION
        from sim.arena import ArenaConfig, SENSOR_RANGE
        cfg = ArenaConfig()
        self.assertEqual((CONTROL_HZ, INTERFACE_VERSION, cfg.duration, cfg.track_length, SENSOR_RANGE), (50, 1, 30.0, 50.0, 10.0))
        for text in ("제어는 50Hz", "`INTERFACE_VERSION = 1`", "기본 30초(1500 제어 스텝)", "트랙은 **50m**", "10m 안에 없으면 (10, 0)"):
            self.assertIn(text, self.doc)
        self.assertEqual(int(cfg.duration * CONTROL_HZ), 1500)

    def test_한도_표가_코드의_상수와_같다(self):
        from sdk import bundle, runner
        from client.training import store as store_mod
        limits = runner.Limits()
        self.assertEqual((bundle.NN_MAX_LAYERS, bundle.NN_MAX_DIM, bundle.NN_MAX_DATA), (16, 1024, 8 * 1024 * 1024))
        self.assertEqual((bundle.MAX_BUNDLE_BYTES, bundle.MAX_WASM_BYTES, bundle.MAX_DATA_BYTES), (16 * 1024 * 1024, 8 * 1024 * 1024, 8 * 1024 * 1024))
        self.assertEqual((runner.UPLOAD_MAX_FUEL_PER_STEP, limits.step_fuel, limits.init_fuel, limits.memory_bytes),
                         (1_000_000, 5_000_000, 100_000_000, 64 * 1024 * 1024))
        self.assertEqual((bundle.MAX_NAME_CHARS, bundle.MAX_GENERATION), (64, 1_000_000_000))
        self.assertEqual((store_mod.MAX_MODELS, store_mod.DEFAULT_KEEP_EPISODES), (100, 200))
        self.assertEqual(sorted(bundle.ACTIVATIONS), ["identity", "relu", "sigmoid", "tanh"])
        for text in ("층은 **16개까지**", "**1024까지**", "스텝당 연산량이 1,000,000 이하", "경기 중 스텝당 연산량 | 5,000,000", "100,000,000", "64 MiB", "1~64자",
                     "0 ~ 1,000,000,000", "| 내 PC 저장소의 모델 수 | 100개 |", "60초", "`identity`, `tanh`, `relu`, `sigmoid`"):
            self.assertIn(text, self.doc)
        from client.training.ground import TrainingGround  # noqa: F401  (문서가 쓰는 이름)

    def test_연산량_표의_판정과_값이_실제와_같다(self):
        """문서의 표를 그대로 믿고 구조를 고르므로, 통과/거부 판정은 정확해야 하고 값은 3% 안이어야 한다 (이 PC에서 잰 값)."""
        import numpy as np
        from sdk import bundle, runner
        rows = table_rows(self.doc, "| 구조 (입력→은닉→출력) |")
        self.assertGreaterEqual(len(rows), 8)
        checked = 0
        for arch, mac, fuel, verdict in rows:
            hidden = [int(x) for x in arch.split("→")[1:-1]]
            if hidden not in ([64, 64], [256, 256], [275, 275], [300, 300]):       # 시간을 아끼려고 경계 근처만 직접 잰다
                continue
            dims = [38, *hidden, 10]
            rng = np.random.default_rng(0)
            layers = [(rng.standard_normal((dims[i + 1], dims[i])) * 0.1, np.zeros(dims[i + 1]), "tanh") for i in range(len(dims) - 1)]
            measured = runner.trial_run(runner.load(bundle.pack_mlp(layers)), steps=20).max_fuel_per_step
            self.assertEqual(int(mac.replace(",", "")), sum(dims[i] * dims[i + 1] for i in range(len(dims) - 1)), arch)
            self.assertAlmostEqual(measured / int(fuel.replace(",", "")), 1.0, delta=0.03, msg=f"{arch}: 문서 {fuel}, 잰 값 {measured}")
            self.assertEqual("거부" in verdict, measured > runner.UPLOAD_MAX_FUEL_PER_STEP, arch)
            checked += 1
        self.assertEqual(checked, 4)

    def test_문서가_인용한_오류_메시지가_코드에_있다(self):
        sources = "\n".join(read_source(*p) for p in (("sdk", "bundle.py"), ("sdk", "cli.py"), ("sdk", "runner.py"), ("client", "training", "store.py"),
                                                     ("client", "training", "ground.py"), ("sim", "training.py")))
        fragments = ["W 는 (출력, 입력), b 는 (출력,) 모양이어야 한다", "이 앞 레이어의 출력 {", "알 수 없는 활성화", "npz 에 activations 가 없다", "npz 에 {key} 가 없다",
                     "가중치에 NaN 이나 무한대가 있다", "obs_std 는 모두 0 보다 큰 유한한 값이어야 하고, obs_mean 도 유한해야 한다", "obs_mean 과 obs_std 는 함께 주거나 둘 다 생략한다",
                     "이 게임의 모델이 아니다", "too_heavy", "reset() 을 먼저 부른다", "모양이어야 한다", "개까지 둘 수 있다", "레이어는 {NN_MAX_LAYERS}개까지다",
                     "차원은 1~{NN_MAX_DIM} 이어야 한다"]
        for f in fragments:
            self.assertIn(f, sources, f)
        for doc_text in ("W 는 (출력, 입력), b 는 (출력,) 모양이어야 한다", "알 수 없는 활성화", "npz 에 activations 가 없다", "가중치에 NaN 이나 무한대가 있다",
                         "obs_std 는 모두 0 보다 큰 유한한 값이어야 하고, obs_mean 도 유한해야 한다", "obs_mean 과 obs_std 는 함께 주거나 둘 다 생략한다", "이 게임의 모델이 아니다", "too_heavy",
                         "reset() 을 먼저 부른다", "행동은 (10,) 모양이어야 한다", "레이어는 16개까지다", "차원은 1~1024 이어야 한다"):
            self.assertIn(doc_text, self.doc, doc_text)

    def test_문서가_쓰는_함수와_명령이_있다(self):
        from client.training import ModelStore, TrainingGround
        from sdk import bundle
        for obj, names in ((TrainingGround, ("reset", "step", "abort", "show", "close", "play")),
                           (ModelStore, ("create", "save_bundle", "import_bundle", "assign_slot", "prepare_uploads", "episodes", "load_episode", "get")),
                           (bundle, ("pack_mlp", "read_mlp"))):
            for n in names:
                self.assertTrue(hasattr(obj, n), f"{obj} 에 {n} 이 없다")
        cli = read_source("client", "training", "cli.py")
        for sub in ("list", "import", "slot", "upload-check", "play", "rm"):
            self.assertIn(f'add_parser("{sub}"', cli)
            self.assertIn(f"python -m client.training {sub}", self.doc)
        sdk_cli = read_source("sdk", "cli.py")
        for sub in ("pack-npz", "check"):
            self.assertIn(sub, sdk_cli)
            self.assertIn(f"python -m sdk {sub}", self.doc)

    def test_문서의_파이썬_코드는_문법이_맞다(self):
        blocks = python_blocks(self.doc)
        self.assertGreaterEqual(len(blocks), 6)
        for i, code in enumerate(blocks):
            with self.subTest(block=i):
                ast.parse(code)

    def test_단추와_탭_이름이_앱과_같다(self):
        models_tab = read_source("client", "app", "ModelsTab.qml")
        self.assertIn("서버에 등록하기", models_tab)
        self.assertIn("[서버에 등록하기]", self.doc)
        self.assertIn("내 모델", self.doc)

    def test_이_문서를_보여_주는_탭이_있다(self):
        """메인 창의 '코드 규칙' 탭과 모델 만들기 탭의 요약이 이 문서를 가리킨다."""
        lobby = read_source("client", "app", "LobbyPage.qml")
        self.assertIn('"코드 규칙"', lobby)
        self.assertIn("RulesTab {}", lobby)
        self.assertIn("rulesSections", read_source("client", "app", "RulesTab.qml"))
        guide = read_source("client", "app", "GuideTab.qml")
        self.assertIn("goRules", guide)
        self.assertNotIn("sdk/README.md", guide, "설치본에는 .md 가 없다")


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class FullExampleTests(unittest.TestCase):
    """문서의 완성된 예(10절)를 짧게 줄여서 실제로 돌려 본다. 사용자의 모델 폴더가 아니라 임시 폴더를 쓴다."""

    def example_code(self):
        text = read_doc()
        marker = "<!-- test:full-example -->"
        self.assertEqual(text.count(marker), 1)
        code = python_blocks(text[text.index(marker):])[0]
        for old, new in (("EPISODES = 20 ", "EPISODES = 3 "), ("DURATION = None ", "DURATION = 1.0 ")):       # 시험이 오래 걸리지 않게 줄인다
            self.assertEqual(code.count(old), 1, old)
            code = code.replace(old, new)
        return code

    def test_예제를_돌리면_모델이_저장되고_서버에_올릴_수_있다(self):
        code = self.example_code()
        old_env = os.environ.get("MACHINEMUSUME_CONFIG_DIR")
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["MACHINEMUSUME_CONFIG_DIR"] = os.path.join(tmp, "cfg")
            os.chdir(tmp)
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    exec(compile(code, "model_code_rules.txt (예)", "exec"), {"__name__": "__main__"})
                text = out.getvalue()
                self.assertIn("서버에 올릴 수 있습니다", text, text)
                self.assertIn("세대 3", text, "3판을 마쳤으니 세대가 3")
                self.assertTrue(os.path.isfile(os.path.join(tmp, "my_model.mmb")))
                from client.training import ModelStore
                from sdk import bundle
                store = ModelStore()
                m = store.get("m1")
                self.assertEqual((m.name, m.generation, m.has_bundle, store.slot_of("m1")), ("내 첫 모델", 3, True, 1))
                with open(os.path.join(tmp, "my_model.mmb"), "rb") as f:
                    self.assertEqual(bundle.read_bundle(f.read()).manifest["name"], "내 첫 모델")
                self.assertEqual(len(store.episodes("m1")), 3, "판마다 훈련 데이터가 저장된다")
            finally:
                os.chdir(old_cwd)
                if old_env is None:
                    os.environ.pop("MACHINEMUSUME_CONFIG_DIR", None)
                else:
                    os.environ["MACHINEMUSUME_CONFIG_DIR"] = old_env


if __name__ == "__main__":
    unittest.main()
