"""모델 번들을 만들고 시험하는 명령줄 도구. 저장소 루트에서 `python -m sdk` 로 실행한다. 설명은 sdk/README.md.

    python -m sdk pack-npz weights.npz model.mmb [--name 이름]    MLP 가중치(npz)를 모델 번들로 만든다
    python -m sdk check model.mmb [--steps 200]                    서버와 같은 샌드박스·한도로 번들을 시험한다

weights.npz 의 내용: W0, b0, W1, b1, ... (W 는 (출력, 입력) 모양), activations (예: ["tanh", "tanh", "identity"]),
선택으로 obs_mean, obs_std. 이름이 맞지 않거나 모양이 다르면 이유를 알려 준다.
"""
import argparse
import os
import sys

import numpy as np

from . import bundle, runner


def _err(message):
    print(f"오류: {message}", file=sys.stderr)
    return 1


def cmd_pack_npz(args):
    try:
        with np.load(args.npz, allow_pickle=False) as z:  # pickle 은 쓰지 않는다 (남이 만든 파일일 수 있다)
            files = set(z.files)
            if "activations" not in files:
                return _err("npz 에 activations 가 없다 (예: ['tanh', 'tanh', 'identity'])")
            acts = [str(a) for a in z["activations"]]
            layers = []
            for k, act in enumerate(acts):
                for key in (f"W{k}", f"b{k}"):
                    if key not in files:
                        return _err(f"npz 에 {key} 가 없다 (activations 가 {len(acts)}개라서 W0..W{len(acts) - 1}, b0..b{len(acts) - 1} 가 필요하다)")
                layers.append((z[f"W{k}"], z[f"b{k}"], act))
            mean = z["obs_mean"] if "obs_mean" in files else None
            std = z["obs_std"] if "obs_std" in files else None
        name = args.name or os.path.splitext(os.path.basename(args.npz))[0][:bundle.MAX_NAME_CHARS] or "model"
        blob = bundle.pack_mlp(layers, obs_mean=mean, obs_std=std, name=name)
        with open(args.out, "wb") as f:
            f.write(blob)
    except (bundle.BundleError, OSError, ValueError) as e:
        return _err(getattr(e, "message", None) or f"{type(e).__name__}: {e}")
    b = bundle.read_bundle(blob)
    print(f"{args.out}: {len(blob):,}바이트 (이름 {b.manifest['name']!r}, 관측 {b.manifest['obs_dim']}, 행동 {b.manifest['act_dim']}, 레이어 {len(layers)}개)")
    print(f"다음: python -m sdk check {args.out}")
    return 0


def cmd_check(args):
    try:
        with open(args.bundle, "rb") as f:
            blob = f.read(bundle.MAX_BUNDLE_BYTES + 1)
        r = runner.load(blob)
        rep = runner.trial_run(r, steps=args.steps)
    except (bundle.BundleError, runner.PolicyError) as e:
        return _err(f"{e.code}: {e.message}")
    except OSError as e:
        return _err(f"{type(e).__name__}: {e}")
    limit = r.limits.step_fuel
    m = r.bundle.manifest
    print(f"이름 {m['name']!r}, 관측 {r.obs_dim}, 행동 {r.act_dim}, 번들 {len(blob):,}바이트")
    print(f"무작위 관측 {rep.steps}스텝: 스텝당 최대 연산량 {rep.max_fuel_per_step:,} / 한도 {limit:,} ({100 * rep.max_fuel_per_step / limit:.0f}%)")
    print(f"NaN/무한대를 낸 스텝: {rep.violations}")
    if rep.violations:
        print("경고: 행동에 NaN/무한대가 나온다. 경기에서는 0 으로 바뀌고 위반으로 기록된다.")
        return 1
    up = runner.UPLOAD_MAX_FUEL_PER_STEP
    print(f"대표 모델 등록 기준: 스텝당 {up:,} 이하 ({100 * rep.max_fuel_per_step / up:.0f}%)")
    try:
        runner.check_upload(rep)
    except runner.PolicyError as e:
        return _err(f"{e.code}: {e.message}")
    print("통과: 서버와 같은 샌드박스와 한도에서 실행됐고, 대표 모델 등록 기준을 만족한다.")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m sdk", description="머신무스메 모델 번들 도구")
    sub = p.add_subparsers(dest="command", required=True)
    pk = sub.add_parser("pack-npz", help="MLP 가중치(npz)를 모델 번들로 만든다")
    pk.add_argument("npz")
    pk.add_argument("out")
    pk.add_argument("--name", help="모델 이름 (기본: npz 파일 이름)")
    pk.set_defaults(func=cmd_pack_npz)
    ck = sub.add_parser("check", help="번들을 서버와 같은 샌드박스·한도로 시험한다")
    ck.add_argument("bundle")
    ck.add_argument("--steps", type=int, default=200)
    ck.set_defaults(func=cmd_check)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
