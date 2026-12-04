"""워커의 고정 의존성(server/worker/requirements.txt)이 클라이언트가 시험한 고정(sdk, tools/bench)과 어긋나지 않는지 대조한다.
서버 경기와 클라이언트 로컬 시험이 같은 버전의 wasmtime/numpy/mujoco 를 써야 같은 결과가 나온다. 표준 라이브러리만 쓴다."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pins(relpath):
    out = {}
    with open(os.path.join(ROOT, relpath), encoding="ascii") as f:  # 한글이 들어가면 UnicodeDecodeError: 규칙(ASCII 만) 위반
        for line in f:
            m = re.match(r"^([A-Za-z0-9_.\-]+)==([0-9][^\s#]*)", line.strip())
            if m:
                out[m.group(1).lower()] = m.group(2)
    return out


class WorkerRequirementsTests(unittest.TestCase):
    def test_세_패키지가_정확한_버전으로_고정돼_있다(self):
        worker = pins("server/worker/requirements.txt")
        self.assertEqual(sorted(worker), ["mujoco", "numpy", "wasmtime"])

    def test_클라이언트의_고정과_같다(self):
        worker = pins("server/worker/requirements.txt")
        for other in ("tools/bench/requirements.txt", "sdk/requirements.txt", "sim/requirements.txt"):
            for name, version in pins(other).items():
                with self.subTest(file=other, package=name):
                    self.assertEqual(worker.get(name), version, f"{other} 의 {name}=={version} 과 다르다")


if __name__ == "__main__":
    unittest.main()
