"""로컬 훈련장 명령줄 도구. 저장소 루트에서 `python -m client.training`.

    python -m client.training list                              내 모델 목록 (세대, 대표 모델 칸)
    python -m client.training import 모델.mmb --name 이름        번들 파일을 내 모델로 가져온다
    python -m client.training slot 1 m3                         m3 를 대표 모델 1번 칸에 둔다 (서버에 올리는 것은 아니다)
    python -m client.training slot 1 --clear                    1번 칸을 비운다
    python -m client.training upload-check                      대표 모델 칸 전체를 서버에 올릴 수 있는지 검사한다 (보내지는 않는다)
    python -m client.training play m1 --bots stander,lurcher    m1 의 번들을 봇과 함께 한 판 달리게 한다 (세대가 오르고 훈련 데이터가 저장된다)
    python -m client.training episodes m1                       저장된 훈련 데이터
    python -m client.training rm m1 --yes                       모델과 훈련 데이터를 지운다 (되돌릴 수 없다)

`--root 폴더`로 저장소 위치를 바꾼다 (기본: 사용자 설정 폴더의 models/).
"""
import argparse
import os
import sys
import unicodedata

from sim import rules

from .ground import TrainingGround
from .store import ModelStore, StoreError


def _width(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _pad(text, width):
    return text + " " * max(0, width - _width(text))


def _table(rows, header):
    cols = list(zip(*([header] + rows)))
    widths = [max(_width(str(c)) for c in col) for col in cols]
    lines = ["  ".join(_pad(str(c), w) for c, w in zip(row, widths)).rstrip() for row in [header] + rows]
    return "\n".join(lines)


def _kb(n):
    return f"{n / 1024:,.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:,.1f} MB"


def cmd_list(store, args, out):
    models = store.models()
    if not models:
        print("모델이 없습니다. 학습 프로그램이 `ModelStore().create(...)`로 만들거나 `import`로 가져오세요.", file=out)
        return 0
    placed = {}
    for s, m in store.slots().items():
        if m:
            placed.setdefault(m.id, []).append(s)
    rows = [[m.id, m.name, str(m.generation), "있음" if m.has_bundle else "없음", ",".join(map(str, placed[m.id])) + "번" if m.id in placed else "-",
             _kb(store.episodes_size(m.id))] for m in models]
    print(_table(rows, ["번호", "이름", "세대", "번들", "대표 칸", "훈련 데이터"]), file=out)
    return 0


def cmd_import(store, args, out):
    try:
        with open(args.file, "rb") as f:
            blob = f.read(16 * 1024 * 1024 + 1)
    except OSError as e:
        raise StoreError("cannot_read", f"파일을 읽을 수 없다: {e}") from None
    m = store.import_bundle(blob, name=args.name)
    print(f"{m.id} '{m.name}' 을(를) 가져왔습니다 (세대 {m.generation}).", file=out)
    return 0


def cmd_slot(store, args, out):
    if args.clear:
        store.clear_slot(args.slot)
        print(f"대표 모델 {args.slot}번 칸을 비웠습니다.", file=out)
        return 0
    if not args.model:
        raise StoreError("usage", "모델 번호를 주거나 --clear 를 주세요")
    store.assign_slot(args.slot, args.model)
    print(f"{args.model} 을(를) 대표 모델 {args.slot}번 칸에 두었습니다. (서버에 올리는 것은 아닙니다)", file=out)
    return 0


def cmd_upload_check(store, args, out):
    plan = store.prepare_uploads()
    for u in plan.uploads:
        print(f"{u.slot}번 칸  {u.model_id} '{u.name}'  세대 {u.generation}  번들 {_kb(len(u.bundle))}  "
              f"스텝당 연산량 {u.fuel_per_step:,} / 등록 기준 1,000,000  통과", file=out)
        for w in u.warnings:
            print(f"    경고: {w}", file=out)
    for p in plan.problems:
        print(f"{p.message}  [{p.code}]", file=out)
    if plan.empty_slots:
        print("비어 있는 칸: " + ", ".join(f"{s}번" for s in plan.empty_slots), file=out)
    if not plan.uploads and not plan.problems:
        print("대표 모델 칸이 모두 비어 있습니다.", file=out)
    print("올릴 수 있습니다 (서버로 보내지는 않았습니다)." if plan.ok and plan.uploads else
          ("문제를 고친 뒤에 올릴 수 있습니다." if not plan.ok else ""), file=out)
    return 0 if plan.ok else 1


def cmd_play(store, args, out):
    bots = tuple(b for b in (args.bots or "").split(",") if b)
    ground = TrainingGround(store, args.models, bots=bots, weather=args.weather, duration=args.duration)
    info = ground.play(seed=args.seed)
    names = {m.id: m.name for m in ground.models}
    distance = info["distance"] if ground.units > 1 else [info["distance"]]
    finished = info["finished"] if ground.units > 1 else [info["finished"]]
    print(f"한 판을 마쳤습니다 (시드 {ground.env.seed}, 날씨 {args.weather}, {info['time']:.1f}초).", file=out)
    for u, model_id in enumerate(ground.model_ids):
        err = info["policy_errors"].get(model_id)
        print(f"  {model_id} '{names[model_id]}': {distance[u]:.2f} m{' 완주' if finished[u] else ''}, 세대 {info['generations'][model_id]}"
              f"{f'  (정책 오류: {err})' if err else ''}", file=out)
    if bots:
        print("  봇: " + ", ".join(f"{b} {d:.2f} m" for b, d in zip(bots, info["rivals"])), file=out)
    return 0


def cmd_episodes(store, args, out):
    infos = store.episodes(args.model)
    if not infos:
        print("저장된 훈련 데이터가 없습니다.", file=out)
        return 0
    rows = [[str(i.generation), f"{i.meta.get('steps', '?')}", f"{i.meta.get('final_distance', 0):.2f} m", str(i.meta.get("weather", "")),
             str(i.meta.get("seed", "")), _kb(i.size)] for i in infos]
    print(_table(rows, ["세대", "스텝", "간 거리", "날씨", "시드", "크기"]), file=out)
    print(f"합계 {len(infos)}판, {_kb(sum(i.size for i in infos))}", file=out)
    return 0


def cmd_rm(store, args, out):
    m = store.get(args.model)
    if not args.yes:
        raise StoreError("not_confirmed", f"{m.id} '{m.name}' 과(와) 훈련 데이터를 지우면 되돌릴 수 없습니다. 정말 지우려면 --yes 를 붙이세요")
    store.delete(args.model)
    print(f"{m.id} '{m.name}' 을(를) 지웠습니다.", file=out)
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="python -m client.training", description="머신무스메 로컬 훈련장: 내 모델, 세대, 대표 모델 칸")
    p.add_argument("--root", help="저장소 폴더 (기본: 사용자 설정 폴더의 models/)")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="내 모델 목록").set_defaults(func=cmd_list)
    s = sub.add_parser("import", help="번들 파일을 내 모델로 가져온다")
    s.add_argument("file")
    s.add_argument("--name")
    s.set_defaults(func=cmd_import)
    s = sub.add_parser("slot", help="대표 모델 칸에 두거나 비운다")
    s.add_argument("slot", type=int)
    s.add_argument("model", nargs="?")
    s.add_argument("--clear", action="store_true")
    s.set_defaults(func=cmd_slot)
    sub.add_parser("upload-check", help="대표 모델 칸 전체를 서버에 올릴 수 있는지 검사한다 (보내지는 않는다)").set_defaults(func=cmd_upload_check)
    s = sub.add_parser("play", help="번들이 있는 모델을 한 판 달리게 한다")
    s.add_argument("models", nargs="+", metavar="model")
    s.add_argument("--bots", help="방에 넣을 봇의 id 들 (쉼표로 구분)")
    s.add_argument("--seed", type=int)
    s.add_argument("--weather", default="clear", choices=("clear", "rain", "dust"))
    s.add_argument("--duration", type=float, help="제한 시간(초). 생략하면 경기와 같다")
    s.set_defaults(func=cmd_play)
    s = sub.add_parser("episodes", help="저장된 훈련 데이터 목록")
    s.add_argument("model")
    s.set_defaults(func=cmd_episodes)
    s = sub.add_parser("rm", help="모델과 훈련 데이터를 지운다")
    s.add_argument("model")
    s.add_argument("--yes", action="store_true", help="되돌릴 수 없음을 알고 지운다")
    s.set_defaults(func=cmd_rm)
    return p


def main(argv=None, out=None):
    out = out or sys.stdout
    args = build_parser().parse_args(argv)
    store = ModelStore(args.root)
    try:
        return args.func(store, args, out)
    except (StoreError, rules.RulesError) as e:
        print(f"오류: {getattr(e, 'message', None) or e}", file=sys.stderr)
        return 1
    except ValueError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
