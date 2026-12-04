"""client/training/gui_worker.py: 게임 화면의 훈련장 탭이 띄우는 실행기. 실제 프로세스로 돌려서 표준 출력의 JSON 줄과 종료를 본다.
실행: python -m unittest discover -s client/training -t ."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = all(importlib.util.find_spec(m) is not None for m in ("numpy", "wasmtime", "mujoco"))

if HAVE:
    import numpy as np
    from sdk import bundle
    from client.training import ModelStore

ENV = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "MM_"))}


def spawn(*args):
    return subprocess.Popen([sys.executable, "-E", "-s", "-B", "-m", "client.training.gui_worker", *args], cwd=_ROOT, env=ENV,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")


def run_worker(*args, timeout=120):
    """실행기를 새 프로세스로 돌려 (JSON 사건들, 종료 코드, 표준 오류)를 돌려준다. 표준 입력은 열어 둔다(닫으면 부모가 사라진 것으로 보고 멈춘다)."""
    p = spawn(*args)
    watchdog = threading.Timer(timeout, p.kill)
    watchdog.start()
    try:
        out, err = p.stdout.read(), p.stderr.read()
        p.wait()
    finally:
        watchdog.cancel()
        p.stdin.close()
    return [json.loads(line) for line in out.splitlines() if line.strip()], p.returncode, err


def pack(rng, name):
    w0, w1 = rng.standard_normal((8, 38)) * 0.1, rng.standard_normal((10, 8)) * 0.1
    return bundle.pack_mlp([(w0, np.zeros(8), "tanh"), (w1, np.zeros(10), "tanh")], name=name)


@unittest.skipUnless(HAVE, "numpy, wasmtime, mujoco 가 필요하다")
class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "models")
        self.store = ModelStore(self.root)
        self.model = self.store.create("달리기", bundle=pack(np.random.default_rng(3), "달리기"))

    def base(self, *rest):
        return ["--root", self.root, "--no-show", "--no-pace", *rest]

    def read_until(self, p, kind, count):
        """실행기가 계속 도는 동안 kind 사건이 count 번 나올 때까지 읽는다."""
        lines = []
        while len([e for e in lines if e["type"] == kind]) < count:
            line = p.stdout.readline()
            if not line:                                                                       # (assert 의 설명 글을 미리 만들면 stderr.read() 가 끝나기를 기다리므로 여기서만 읽는다)
                self.fail("실행기가 너무 일찍 끝났다: " + p.stderr.read())
            lines.append(json.loads(line))
        return lines

    def stop_and_finish(self, p, lines):
        p.stdin.write("stop\n")
        p.stdin.flush()
        rest, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, err)
        return lines + [json.loads(x) for x in rest.splitlines() if x.strip()]

    def test_내_모델이_봇과_달리고_판마다_알린다(self):
        events, code, err = run_worker(*self.base("play", "--models", self.model.id, "--bots", "stander,lurcher", "--duration", "2", "--episodes", "2", "--seed", "5"))
        self.assertEqual(code, 0, err)
        self.assertEqual([e["type"] for e in events], ["start", "episode", "episode", "done"])
        start, ep1, ep2, done = events
        self.assertEqual((start["mode"], start["models"], start["bots"]), ("play", [{"id": self.model.id, "name": "달리기"}], ["stander", "lurcher"]))
        self.assertEqual((ep1["n"], ep2["n"]), (1, 2))
        self.assertEqual(len(ep1["distance"]), 1)
        self.assertEqual(len(ep1["rivals"]), 2)                                              # 봇 둘
        self.assertEqual((ep1["generations"], ep2["generations"]), ({self.model.id: 1}, {self.model.id: 2}))    # 판마다 세대가 올랐다
        self.assertEqual(done, {"type": "done", "stopped": False, "episodes": 2})
        self.assertEqual(self.store.get(self.model.id).generation, 2)                        # 저장소에도 반영됐다
        self.assertEqual(len(self.store.episodes(self.model.id)), 2)                         # 훈련 데이터도 저장됐다

    def test_같은_시드는_같은_거리(self):
        a = run_worker(*self.base("play", "--models", self.model.id, "--duration", "2", "--seed", "9"))[0]
        b = run_worker(*self.base("play", "--models", self.model.id, "--duration", "2", "--seed", "9"))[0]
        self.assertEqual(a[1]["distance"], b[1]["distance"])

    def test_모델을_둘_내면_거리가_둘이다(self):
        other = self.store.create("둘째", bundle=pack(np.random.default_rng(4), "둘째"))
        events, code, err = run_worker(*self.base("play", "--models", f"{self.model.id},{other.id}", "--duration", "2"))
        self.assertEqual(code, 0, err)
        self.assertEqual(len(events[1]["distance"]), 2)
        self.assertEqual(len(events[1]["finished"]), 2)

    def test_stop_을_받으면_지금_판까지만_하고_끝낸다(self):
        p = spawn(*self.base("play", "--models", self.model.id, "--duration", "1", "--episodes", "0"))
        self.addCleanup(lambda: p.poll() is None and p.kill())
        lines = self.stop_and_finish(p, self.read_until(p, "episode", 2))                    # 계속 도는 것을 확인한 뒤 멈추게 한다
        self.assertEqual(lines[-1]["type"], "done")
        self.assertTrue(lines[-1]["stopped"])

    def test_표준_입력이_닫히면_멈춘다(self):
        p = spawn(*self.base("play", "--models", self.model.id, "--duration", "1", "--episodes", "0"))
        self.addCleanup(lambda: p.poll() is None and p.kill())
        self.assertTrue(p.stdout.readline())
        p.stdin.close()                                                                       # 부모(게임 화면)가 사라진 것
        out, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, err)

    def test_없는_모델은_이유를_알리고_오류로_끝난다(self):
        events, code, err = run_worker(*self.base("play", "--models", "m99"))
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]["type"], "error")
        self.assertTrue(events[-1]["message"])

    def test_번들이_없는_모델은_이유를_알린다(self):
        empty = self.store.create("빈 모델")
        events, code, err = run_worker(*self.base("play", "--models", empty.id, "--duration", "2"))
        self.assertEqual(code, 1, err)
        self.assertEqual(events[-1]["type"], "error")

    def test_같은_모델을_두_번_내면_오류(self):
        events, code, err = run_worker(*self.base("play", "--models", f"{self.model.id},{self.model.id}"))
        self.assertEqual((code, events[-1]["type"]), (1, "error"))

    def test_예제_학습기가_새_모델을_만든다(self):
        events, code, err = run_worker(*self.base("example", "--iterations", "3", "--duration", "1"))
        self.assertEqual(code, 0, err)
        self.assertEqual([e["type"] for e in events], ["start", "learn", "learn", "learn", "done"])
        self.assertEqual([e["iteration"] for e in events if e["type"] == "learn"], [1, 2, 3])
        best = [e["best"] for e in events if e["type"] == "learn"]
        self.assertEqual(best, sorted(best))                                                  # 가장 먼 거리는 줄지 않는다
        model = events[-1]["model"]
        self.assertEqual(model["generation"], 3)
        self.assertTrue(self.store.get(model["id"]).has_bundle)                               # 번들까지 저장했다

    def test_예제_학습기가_이어서_학습하면_세대가_이어진다(self):
        events, code, err = run_worker(*self.base("example", "--iterations", "2", "--duration", "1", "--model", self.model.id))
        self.assertEqual(code, 0, err)
        self.assertEqual(events[0]["resume"], {"id": self.model.id, "name": "달리기", "generation": 0})
        self.assertEqual(events[-1]["model"], {"id": self.model.id, "name": "달리기", "generation": 2})
        self.assertEqual(len(self.store.models()), 1, "새 모델을 만들지 않는다")

    def test_이어서_학습할_수_없는_모델은_오류로_알린다(self):
        events, code, err = run_worker(*self.base("example", "--iterations", "2", "--duration", "1", "--model", "m99"))
        self.assertEqual((code, events[-1]["type"]), (1, "error"))

    def test_예제_학습기도_stop_을_받으면_그때까지의_모델을_저장한다(self):
        p = spawn(*self.base("example", "--iterations", "50", "--duration", "1"))
        self.addCleanup(lambda: p.poll() is None and p.kill())
        lines = self.stop_and_finish(p, self.read_until(p, "learn", 2))
        done = lines[-1]
        self.assertEqual((done["type"], done["stopped"]), ("done", True))
        self.assertTrue(self.store.get(done["model"]["id"]).has_bundle)
        self.assertLess(done["model"]["generation"], 50)


if __name__ == "__main__":
    unittest.main()
