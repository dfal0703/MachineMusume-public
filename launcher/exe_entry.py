"""PyInstaller 가 묶는 진입 파일. launcher 패키지의 `python -m launcher` 와 같은 일을 한다(상대 import 를 쓰는 __main__.py 를 직접 묶을 수 없어서 따로 둔다)."""
import sys

from launcher.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
