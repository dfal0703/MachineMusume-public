"""경기 리플레이 뷰어. 저장소 루트에서 `python -m client.viewer` 로 실행한다.

    python -m client.viewer --demo                           데모 경기를 계산해서 재생
    python -m client.viewer --demo --weather rain --units 8
    python -m client.viewer --meta result.json --replay replay.bin   서버가 보낸 경기 결과(JSON 요약)와 리플레이를 재생
    python -m client.viewer --demo --screenshot out.png --at 12.5    장면을 PNG 로 저장하고 끝낸다 (확인용)
    python -m client.viewer --live 폴더                       훈련 보기: 학습 프로그램이 폴더에 내놓는 판을 차례로 재생 (client/training 의 ground.show())

조작: 스페이스 재생/일시정지, 좌우 화살표 한 프레임씩, 아래의 슬라이더와 버튼.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="python -m client.viewer", description="머신무스메 경기 리플레이 뷰어")
    p.add_argument("--demo", action="store_true", help="데모 경기를 계산해서 재생한다")
    p.add_argument("--meta", help="경기 결과 요약(JSON, RaceResult.to_dict())")
    p.add_argument("--replay", help="리플레이 파일 (RaceResult.replay 바이트)")
    p.add_argument("--units", type=int, default=6, help="데모 유닛 수 (기본 6)")
    p.add_argument("--seed", type=int, default=1, help="데모 경기 시드")
    p.add_argument("--weather", default="clear", choices=("clear", "rain", "dust"))
    p.add_argument("--size", default="1280x720", help="창 크기 (예: 1280x720)")
    p.add_argument("--screenshot", help="이 경로에 PNG 로 저장하고 끝낸다")
    p.add_argument("--at", type=float, default=0.0, help="--screenshot 을 찍을 시각(초)")
    p.add_argument("--live", metavar="폴더", help="훈련 보기: 학습 프로그램이 이 폴더(client/viewer/livefeed.py)에 내놓는 판을 차례로 재생한다")
    p.add_argument("--live-timeout", type=float, default=60.0, help="--live 와 --screenshot 을 같이 쓸 때 첫 판을 기다리는 시간(초)")
    return p.parse_args(argv)


def load_source(args):
    """(Replay, meta dict)."""
    from sim.replay import Replay
    if args.demo:
        from .demo import demo_race
        res, blob = demo_race(args.units, args.seed, args.weather)
        meta = json.loads(json.dumps(res.to_dict()))
    elif args.meta and args.replay:
        with open(args.meta, "r", encoding="utf-8") as f:
            meta = json.load(f)
        with open(args.replay, "rb") as f:
            blob = f.read()
    else:
        raise SystemExit("--demo 또는 --meta 와 --replay 를 함께 주어야 한다")
    return Replay.from_bytes(blob), meta


def run_live(args):
    """훈련 보기: 폴더에 새 판이 오면 처음부터 재생한다. 재생 중에 온 판은 건너뛰고 끝나면 가장 최근 판을 본다. 창을 닫을 때까지 계속 돈다."""
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from PySide6.QtQuickControls2 import QQuickStyle
    from sim.replay import Replay, ReplayError
    from . import livefeed
    from .player import Player

    app = QGuiApplication(sys.argv[:1])
    from client import appicon
    appicon.apply(app)                  # 제목 줄과 작업 표시줄의 아이콘 (머신무스메 원형 아이콘)
    QQuickStyle.setStyle("Basic")
    w, h = (int(x) for x in args.size.lower().split("x"))
    view = QQuickView()
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    scene_url = QUrl.fromLocalFile(os.path.join(HERE, "Scene.qml"))
    wait_url = QUrl.fromLocalFile(os.path.join(HERE, "Waiting.qml"))
    view.rootContext().setContextProperty("liveStatus", "훈련 중인 판을 기다리는 중입니다…")
    view.setSource(wait_url)
    if view.status() != QQuickView.Ready:
        for e in view.errors():
            print("QML 오류:", e.toString(), file=sys.stderr)
        return 2
    view.setTitle("머신무스메 - 훈련 보기")
    view.resize(w, h)
    view.show()

    state = {"player": None, "last": 0, "exit": None}

    def grab():
        img = view.grabWindow()
        ok = img.save(args.screenshot)
        print(f"저장: {args.screenshot} ({img.width()}x{img.height()}, {'성공' if ok else '실패'}), 판 {state['last']}")
        app.exit(0 if ok else 1)

    def poll():
        player = state["player"]
        if player is not None and player.playing:
            return                                      # 재생 중에는 기다린다 (그 사이에 끝난 판은 건너뛰고 가장 최근 판을 본다)
        got = livefeed.latest(args.live, state["last"])
        if got is None:
            return
        n, blob, meta, label = got
        state["last"] = n
        try:
            new_player = Player(Replay.from_bytes(blob), meta)
        except (ReplayError, KeyError, ValueError, TypeError) as e:
            print(f"판 {n} 을 읽을 수 없어 건너뜁니다: {type(e).__name__}: {e}", file=sys.stderr)
            return
        view.setSource(wait_url)                        # 이전 장면을 먼저 치운다 (옛 장면이 새 player 를 읽지 않게)
        view.rootContext().setContextProperty("player", new_player)
        view.setSource(scene_url)
        if view.status() != QQuickView.Ready:
            for e in view.errors():
                print("QML 오류:", e.toString(), file=sys.stderr)
            return
        state["player"] = new_player                    # QML 이 쓰는 동안 파이썬이 들고 있어야 한다
        view.setTitle("머신무스메 - 훈련 보기" + (f" - {label}" if label else ""))
        if args.screenshot:
            new_player.seek(args.at)
            QTimer.singleShot(1500, grab)
        else:
            new_player.toggle()

    poll_timer, tick_timer = QTimer(), QTimer()
    poll_timer.setInterval(300)
    poll_timer.timeout.connect(poll)
    poll_timer.start()
    tick_timer.setInterval(16)
    tick_timer.timeout.connect(lambda: state["player"] is not None and state["player"].tick(0.016))
    tick_timer.start()
    if args.screenshot:
        def give_up():
            if state["last"] == 0:
                print(f"{args.live_timeout:g}초 안에 판이 오지 않았습니다", file=sys.stderr)
                app.exit(3)
        QTimer.singleShot(int(args.live_timeout * 1000), give_up)
    return app.exec()


def main(argv=None):
    args = parse_args(argv)
    if args.live:
        return run_live(args)
    replay, meta = load_source(args)
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from PySide6.QtQuickControls2 import QQuickStyle
    from .player import Player

    app = QGuiApplication(sys.argv[:1])
    from client import appicon
    appicon.apply(app)                  # 제목 줄과 작업 표시줄의 아이콘 (머신무스메 원형 아이콘)
    # 윈도우 버전마다 기본 스타일이 달라서(Windows, Fusion, FluentWinUI3) 그 스타일이 설치돼 있어야만 뜬다. 앱(client/app)과 같이 Basic 으로 고정한다.
    QQuickStyle.setStyle("Basic")
    w, h = (int(x) for x in args.size.lower().split("x"))
    view = QQuickView()
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    player = Player(replay, meta)
    view.rootContext().setContextProperty("player", player)
    view.setSource(QUrl.fromLocalFile(os.path.join(HERE, "Scene.qml")))
    if view.status() != QQuickView.Ready:
        for e in view.errors():
            print("QML 오류:", e.toString(), file=sys.stderr)
        return 2
    view.setTitle("머신무스메 - 경기 보기")
    view.resize(w, h)
    view.show()

    if args.screenshot:
        player.seek(args.at)

        def grab():
            img = view.grabWindow()
            ok = img.save(args.screenshot)
            print(f"저장: {args.screenshot} ({img.width()}x{img.height()}, {'성공' if ok else '실패'}), 시각 {player.time:.1f}초")
            app.exit(0 if ok else 1)
        QTimer.singleShot(1500, grab)
    else:
        timer = QTimer()
        timer.setInterval(16)
        timer.timeout.connect(lambda: player.tick(0.016))
        timer.start()
        player.toggle()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
