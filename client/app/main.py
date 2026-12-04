"""머신무스메 클라이언트. 저장소 루트에서 `python -m client` 로 실행한다.

    python -m client                         로그인 화면
    python -m client --config 파일.json       설정 파일 위치를 바꾼다 (기본: 사용자 설정 폴더의 client.json, client/net/settings.py 참고)

로그인한 뒤의 화면(로비, 대표 모델, 사설방)은 서버가 준비되는 대로 이어진다. 경기 보기는 `python -m client.viewer`.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="python -m client", description="머신무스메 클라이언트")
    p.add_argument("--config", help="설정 파일 경로 (기본: 사용자 설정 폴더의 client.json)")
    return p.parse_args(argv)


def build(session, store=None):
    """(QQmlApplicationEngine, AppController). 화면을 띄우지 않고 만들기만 한다 (시험과 스크린샷용)."""
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from .controller import AppController

    QQuickStyle.setStyle("Basic")           # 기본 스타일에서만 입력란과 버튼의 모양을 바꿀 수 있다
    engine = QQmlApplicationEngine()
    controller = AppController(session, store)
    engine.rootContext().setContextProperty("app", controller)
    engine.load(QUrl.fromLocalFile(os.path.join(HERE, "Main.qml")))
    return engine, controller


def main(argv=None):
    args = parse_args(argv)
    from PySide6.QtGui import QGuiApplication
    from client.net.session import Session
    from client.net.settings import config_with_env, load_config, migrate_config

    app = QGuiApplication(sys.argv[:1])
    from client import appicon
    appicon.apply(app)                  # 제목 줄과 작업 표시줄의 아이콘 (머신무스메 원형 아이콘)
    # 런처가 MM_SERVER, MM_FINGERPRINT 로 넘긴 서버 정보를 설정 파일의 값 위에 덮는다 (입력란을 미리 채우는 값이다)
    migrate_config(args.config)         # 옛 버전이 평문으로 남긴 서버 주소를 시작하자마자 가려서 다시 쓴다 (로그인에 성공하기를 기다리지 않는다)
    session = Session(config=config_with_env(load_config(args.config)), path=args.config)
    engine, controller = build(session)
    if not engine.rootObjects():
        print("QML 을 불러오지 못했다", file=sys.stderr)
        return 2
    app.aboutToQuit.connect(controller.shutdown)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
