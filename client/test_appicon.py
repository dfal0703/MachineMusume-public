"""client/appicon.py: 게임 창과 경기 화면의 아이콘. 실행: python -m unittest client.test_appicon"""
import importlib.util
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

HAVE = importlib.util.find_spec("PySide6") is not None


@unittest.skipUnless(HAVE, "PySide6 가 필요하다")
class AppIconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtGui import QGuiApplication
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

    def test_아이콘_파일이_있고_여러_크기가_든다(self):
        from PySide6.QtGui import QIcon
        from client import appicon
        self.assertTrue(os.path.isfile(appicon.ICON_PATH))
        icon = QIcon(appicon.ICON_PATH)
        self.assertFalse(icon.isNull())
        sizes = {s.width() for s in icon.availableSizes()}
        self.assertTrue({16, 32, 256} <= sizes, sizes)            # 제목 줄(16), 작업 표시줄(32~48), 큰 아이콘(256)

    def test_앱에_창_아이콘을_건다(self):
        from PySide6.QtGui import QGuiApplication
        from client import appicon
        icon = appicon.apply(self.app)
        self.assertFalse(icon.isNull())
        self.assertFalse(QGuiApplication.windowIcon().isNull())

    def test_파일이_없으면_조용히_넘어간다(self):
        from client import appicon
        old = appicon.ICON_PATH
        appicon.ICON_PATH = os.path.join(os.path.dirname(old), "nothing.ico")
        try:
            self.assertTrue(appicon.apply(self.app).isNull())
        finally:
            appicon.ICON_PATH = old

    def test_클라이언트와_경기_화면이_모두_부른다(self):
        for rel in (("app", "main.py"), ("viewer", "main.py")):
            with open(os.path.join(_ROOT, "client", *rel), encoding="utf-8") as f:
                self.assertIn("appicon.apply(app)", f.read(), rel)


if __name__ == "__main__":
    unittest.main()
