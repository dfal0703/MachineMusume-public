"""게임 화면의 **훈련장 탭**이 별도 프로세스로 띄우는 실행기. 화면이 멈추지 않게 계산은 여기서 하고, 상황은 한 줄에 JSON 하나로 알린다.

    python -m client.training.gui_worker play --models m1,m2 --bots stander,lurcher --weather rain --duration 30 --episodes 5
    python -m client.training.gui_worker example --iterations 10 --duration 8
    python -m client.training.gui_worker example --iterations 10 --duration 8 --model m1     (m1 을 이어서 학습한다)

- `play`: 이미 번들이 있는 내 모델들이 훈련장에서 봇과 달린다 (`TrainingGround.play`). `--episodes 0` 이면 멈추라고 할 때까지 계속한다.
  **판마다 모델의 세대가 1 오르고 훈련 데이터가 저장된다**(훈련장의 규칙).
- `example`: 예제 학습기(`example_learner`)가 새 모델 하나를 만들어 가장 단순한 언덕 오르기로 학습한다. `--model` 을 주면 새로 만들지 않고
  그 모델의 저장된 가중치에서 **이어서 학습하고, 세대도 그 모델의 세대에서 이어진다.**
- 판은 경기 화면(`client.viewer --live`)이 따로 떠서 재생한다. 사용자가 판을 볼 수 있게, 한 판이 끝나면 그 판의 길이만큼 쉬었다가 다음 판을 시작한다
  (`--no-pace` 로 끈다). `--no-show` 면 화면을 띄우지 않는다(시험).
- 표준 입력으로 `stop` 줄을 받으면 지금 판까지만 마치고 끝낸다. **표준 입력이 닫혀도(부모가 사라져도) 멈춘다.**

표준 출력(한 줄에 JSON 하나, ASCII 만):
    {"type": "start", "mode": "play"|"example", ..., "resume": {"id", "name", "generation"}(이어서 학습할 때만)}
    {"type": "episode", "n": 판 번호, "time": 초, "distance": [m...], "finished": [bool...], "rivals": [봇 m...], "generations": {모델: 세대}, "errors": {모델: 코드}}   (play)
    {"type": "learn", "iteration": 번째, "total": 전체, "distance": m, "best": m}                                                           (example)
    {"type": "done", "stopped": bool, "model": {"id", "name", "generation"}}     (example 은 만든 모델)
    {"type": "error", "message": 한국어 이유}
끝나면 종료 코드 0(오류는 1). 판 보기 창은 사용자가 닫거나 `stop` 을 받을 때까지 열어 둔다(done 을 알린 뒤).
"""
import argparse
import json
import sys
import threading
import time

from sdk import bundle as _bundle
from sim import rules as _rules

from .ground import TrainingGround
from .store import ModelStore, StoreError

END_MARGIN = 1.0        # 판이 끝난 뒤 다음 판을 시작하기까지 더 기다리는 시간(초): 경기 화면이 판을 끝까지 재생할 수 있게


def emit(**event):
    print(json.dumps(event, ensure_ascii=True), flush=True)


def watch_stdin(stop):
    """표준 입력에서 `stop` 을 기다린다. 입력이 닫혀도 멈추게 한다."""
    try:
        for line in sys.stdin:
            if line.strip() == "stop":
                break
    except (OSError, ValueError):
        pass
    stop.set()


def _as_list(value, n):
    return list(value) if isinstance(value, (list, tuple)) else [value] * n


def hold_viewer(ground, stop):
    """학습을 마친 뒤에도 마지막 판을 볼 수 있게, 경기 화면을 사용자가 닫을 때까지(또는 stop 을 받을 때까지) 둔다."""
    while ground is not None and ground.viewer_running and not stop.wait(0.3):
        pass


def run_play(args, store, stop):
    ids = [m for m in args.models.split(",") if m]
    bots = tuple(b for b in (args.bots or "").split(",") if b)
    ground = TrainingGround(store, ids, bots=bots, weather=args.weather, duration=args.duration)
    emit(type="start", mode="play", models=[{"id": m.id, "name": m.name} for m in ground.models], bots=list(bots), weather=args.weather,
         duration=args.duration, episodes=args.episodes)
    try:
        if not args.no_show:
            ground.show()
        n = 0
        while not stop.is_set() and (args.episodes == 0 or n < args.episodes):
            info = ground.play(seed=None if args.seed is None else args.seed + n)
            n += 1
            emit(type="episode", n=n, time=round(float(info["time"]), 2), distance=[round(float(d), 3) for d in _as_list(info["distance"], ground.units)],
                 finished=[bool(f) for f in _as_list(info["finished"], ground.units)], rivals=[round(float(d), 3) for d in info.get("rivals", [])],
                 generations=info["generations"], errors=info["policy_errors"])
            if not args.no_pace and not (args.episodes and n >= args.episodes):
                stop.wait(float(info["time"]) + END_MARGIN)
        emit(type="done", stopped=stop.is_set(), episodes=n)
        if not args.no_show:
            hold_viewer(ground, stop)
    finally:
        ground.close()
    return 0


def run_example(args, store, stop):
    from . import example_learner
    grounds = []
    pace = [0.0]

    def on_ground(ground):
        grounds.append(ground)
        if not args.no_show:
            ground.show()

    def progress(i, total, distance, best):
        emit(type="learn", iteration=i, total=total, distance=round(float(distance), 3), best=round(float(best), 3))
        if not args.no_pace and i < total:
            stop.wait(pace[0])

    resume = None
    if args.model:
        before = store.get(args.model)                       # 없는 모델이면 StoreError
        resume = {"id": before.id, "name": before.name, "generation": before.generation}
    emit(type="start", mode="example", iterations=args.iterations, duration=args.duration, resume=resume)
    try:
        # 한 판의 길이를 알아야 쉬는 시간을 정한다: 지정하지 않았으면 경기와 같은 기본값(훈련 환경의 것)
        from sim.arena import ArenaConfig
        pace[0] = float(args.duration if args.duration is not None else ArenaConfig().duration) + END_MARGIN
        model = example_learner.learn(store, args.iterations, args.duration, args.seed, on_ground=on_ground, progress=progress, should_stop=stop.is_set,
                                      model_id=args.model)
        emit(type="done", stopped=stop.is_set(), model={"id": model.id, "name": model.name, "generation": model.generation})
        if not args.no_show and grounds:
            hold_viewer(grounds[0], stop)
    finally:
        for g in grounds:
            g.close()
    return 0


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="python -m client.training.gui_worker", description=__doc__.split("\n")[0])
    p.add_argument("--root", help="모델 저장소 폴더 (기본: 사용자 설정 폴더의 models/)")
    p.add_argument("--no-show", action="store_true", help="경기 화면을 띄우지 않는다 (시험)")
    p.add_argument("--no-pace", action="store_true", help="판이 끝나도 쉬지 않고 바로 다음 판을 한다 (시험)")
    sub = p.add_subparsers(dest="mode", required=True)
    a = sub.add_parser("play", help="번들이 있는 내 모델이 봇과 달린다")
    a.add_argument("--models", required=True, help="모델 번호들 (쉼표로)")
    a.add_argument("--bots", default="", help="봇 id 들 (쉼표로)")
    a.add_argument("--weather", default="clear")
    a.add_argument("--duration", type=float, help="한 판의 제한 시간(초). 생략하면 경기와 같다")
    a.add_argument("--episodes", type=int, default=1, help="몇 판 (0 이면 멈추라고 할 때까지)")
    a.add_argument("--seed", type=int, help="첫 판의 시드 (생략하면 무작위, 다음 판은 +1)")
    b = sub.add_parser("example", help="예제 학습기가 새 모델을 학습한다")
    b.add_argument("--iterations", type=int, default=10)
    b.add_argument("--duration", type=float, help="한 판의 제한 시간(초). 생략하면 경기와 같다")
    b.add_argument("--seed", type=int, default=0)
    b.add_argument("--model", help="이 모델(번호)을 이어서 학습한다. 생략하면 새 모델")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    stop = threading.Event()
    threading.Thread(target=watch_stdin, args=(stop,), daemon=True).start()
    try:
        store = ModelStore(args.root)
        return (run_play if args.mode == "play" else run_example)(args, store, stop)
    except (StoreError, _rules.RulesError, _bundle.BundleError) as e:
        emit(type="error", message=getattr(e, "message", str(e)))
        return 1
    except Exception as e:      # 화면이 이유를 보여 줄 수 있게 알리고, 자세한 것은 표준 오류로
        emit(type="error", message=f"{type(e).__name__}: {e}")
        raise


if __name__ == "__main__":
    sys.exit(main())
