"""저장소 루트(common 패키지가 있는 곳)를 import 경로에 넣는다. 저장소에서 `python -m launcher` 로 돌릴 때와 시험에서 필요하다.
exe(PyInstaller)로 묶으면 common 이 안에 들어가므로 아무 일도 하지 않는다."""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.isdir(os.path.join(_ROOT, "common")) and _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
