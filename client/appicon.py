"""게임 창과 경기 화면 창의 아이콘 (제목 줄, 작업 표시줄, Alt+Tab). 머신무스메 exe 의 원형 아이콘이다.

`client/assets/app_icon.ico` 는 런처 exe 파일의 아이콘(`tools/launcher_gui/assets/exe_icon.ico`)과 같은 파일이다(여러 크기가 들어 있어 작게 보여도 또렷하다).
창마다 따로 달지 않고 `QGuiApplication` 에 한 번 건다: 게임 창(`python -m client`)과 경기 화면(`python -m client.viewer`)이 모두 이것을 부른다.

윈도우는 창의 프로세스가 python.exe 이면 작업 표시줄 단추를 파이썬 것으로 묶는다. 앱 ID(`SetCurrentProcessExplicitAppUserModelID`)를 정해 두면
이 아이콘으로 나오고, 게임 창과 경기 화면 창이 한 단추로 묶인다. 창을 만들기 전에 불러야 한다.
"""
import os

ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "app_icon.ico")
APP_ID = "MachineMusume.Game"


def apply(app):
    """app(QGuiApplication)에 창 아이콘을 건다. 건 QIcon 을 돌려준다(파일이 없거나 못 읽으면 빈 아이콘이고, 아이콘은 장식이라 조용히 넘어간다)."""
    from PySide6.QtGui import QIcon
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):
            pass
    icon = QIcon(ICON_PATH)
    if not icon.isNull():
        app.setWindowIcon(icon)
    return icon
