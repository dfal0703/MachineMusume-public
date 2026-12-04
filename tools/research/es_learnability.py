"""유닛이 학습으로 실제로 서고 걸을 수 있는가: 진화 전략(OpenAI-ES)으로 **처음부터** 학습시켜 본다.

이것은 게임 디자인의 타당성 실험이다(트랙 길이와 몸 설계가 "학습으로 달릴 수 있다"는 가정 위에 있다). 사용자 모델이 따라야 하는 방법이 아니다.
환경은 보상을 주지 않으므로(sim/training.py) 적합도는 **이 스크립트가 관측만으로 계산**한다: 몸통 기울기(gravity_body)와 높이(height).

    python tools/research/es_learnability.py --out 결과폴더 --stand-gens 250 --walk-gens 500

1단계 `stand`: 6초 동안 서 있기. 적합도 = 평균(똑바로 선 정도 x 엉덩이 높이). 쓰러지면(높이 0.35m 미만이 0.5초 이어짐) 거기서 끝내고 남은 시간은 0점.
2단계 `walk`: 1단계의 결과에서 이어서 10초 동안 앞으로 가기. 적합도 = 간 거리 + 3 x 평균 선 정도.
판정은 학습에 쓰지 않은 시드에서 **엄격한 기준**으로 한다: 엉덩이 높이 0.75m 초과이고 몸통이 거의 수직(똑바로 선 정도 0.9 초과)인 시간의 비율.
(이전 실험은 느슨한 기준 때문에 "엎드려 엉덩이만 든" 자세를 선 것으로 잘못 셌다. sim/README.md 에 정정을 적어 두었다.)

정책: 관측 38 -> 은닉 32(tanh) -> 행동 10(tanh)의 작은 MLP(약 1,600개 값). 관측 정규화는 고정된 평균과 배율이고 번들(sdk)로 포장할 때 그대로 들어간다.
결과의 가중치는 `stand_theta.npy`, `walk_theta.npy`, 번들은 `stand.mmb`, `walk.mmb`(경기 샌드박스에서 같은 행동을 낸다), 요약은 `result.json`.
"""
import argparse
import json
import multiprocessing as mp
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sim import ACT_DIM, OBS_DIM  # noqa: E402

H = 32
# 시계 입력(ES_CLOCK=1): 정책에 박자를 준다. 주기적인 걸음을 만들기 쉬워진다. 시간 t(초)의 sin, cos 를 이 주파수(Hz)마다 입력에 더한다.
# 번들(sdk.bundle.pack_mlp)은 시계 없는 MLP 만 만든다. 시계 입력을 쓰는 모델은 직접 짠 정책(상태를 가진 WASM)이어야 한다.
CLOCK_FREQS = (1.0, 1.5, 2.0) if os.environ.get("ES_CLOCK") == "1" else ()
IN_DIM = OBS_DIM + 2 * len(CLOCK_FREQS)
SIZES = (IN_DIM * H, H, H * ACT_DIM, ACT_DIM)
D = sum(SIZES)

# 관측 정규화: (obs - OFFSET) * SCALE. 배율은 대략의 크기를 1 근처로 맞춘다 (sim.arena.OBS_LAYOUT 의 순서)
OFFSET = np.zeros(OBS_DIM)
OFFSET[9] = 0.84                                  # 서 있을 때의 높이
SCALE = np.ones(OBS_DIM)
SCALE[3:6] = 0.5                                  # 몸통 선속도 (m/s)
SCALE[6:9] = 0.2                                  # 각속도 (rad/s)
SCALE[9] = 3.0
SCALE[20:30] = 0.1                                # 관절 각속도
SCALE[32] = 0.02                                  # 진행 거리
SCALE[34:38:2] = 0.1                              # 장애물 거리
SCALE[35:38:2] = 10.0                             # 장애물 높이

STAND_BONUS = 0.3          # 걷기 단계의 적합도 = (선 채로 간 거리 + STAND_BONUS) x 평균 선 정도
FALL_HEIGHT = 0.35
FALL_STEPS = 25
STRICT_HEIGHT, STRICT_UPRIGHT = 0.75, 0.9


def unpack(theta):
    a, b, c, d = np.cumsum(SIZES)
    return (theta[:a].reshape(H, IN_DIM), theta[a:b], theta[b:c].reshape(ACT_DIM, H), theta[c:d])


def clock(t):
    return np.array([f(2 * np.pi * hz * t) for hz in CLOCK_FREQS for f in (np.sin, np.cos)])


def act(theta, obs, t=0.0):
    w1, b1, w2, b2 = unpack(theta)
    x = (obs - OFFSET) * SCALE
    if CLOCK_FREQS:
        x = np.concatenate([x, clock(t)])
    return np.tanh(w2 @ np.tanh(w1 @ x + b1) + b2)


def adapt_theta(theta):
    """시계 없는 정책(서기)의 가중치를 시계 입력이 있는 모양으로 넓힌다 (새 입력의 가중치는 0)."""
    if len(theta) == D:
        return theta
    w1 = theta[:OBS_DIM * H].reshape(H, OBS_DIM)
    rest = theta[OBS_DIM * H:]
    return np.concatenate([np.hstack([w1, np.zeros((H, IN_DIM - OBS_DIM))]).ravel(), rest])


def init_theta(rng):
    w1 = rng.standard_normal((H, IN_DIM)) / np.sqrt(IN_DIM)
    w2 = rng.standard_normal((ACT_DIM, H)) * 0.1
    return np.concatenate([w1.ravel(), np.zeros(H), w2.ravel(), np.zeros(ACT_DIM)])


def stand_score(obs):
    upright = max(0.0, -float(obs[2]))                       # 몸통 좌표계의 중력 z. 똑바로 서면 -1
    return upright * upright * min(1.0, max(0.0, (float(obs[9]) - 0.45) / 0.39))


_ENVS = {}


def rollout(job):
    """(theta, seed, duration, mode) -> dict. 한 에피소드를 달린다. 워커 프로세스마다 환경을 하나 둔다."""
    from sim.training import TrainingEnv
    theta, seed, duration, mode = job
    env = _ENVS.get(duration)
    if env is None:
        env = _ENVS[duration] = TrainingEnv(duration=duration, track_length=1000.0)    # 결승선에서 끝나지 않게 길게
    obs = env.reset(seed)
    steps = int(round(duration * 50))
    total = strict = low = n = 0
    gain, prev = 0.0, float(obs[32])                          # gain: 서 있는 동안(높이 > 0.6m, 몸통이 거의 수직) 앞으로 간 거리. 쓰러지며 넘어지는 것은 세지 않는다
    info = {"distance": 0.0}
    for k in range(steps):
        obs, done, info = env.step(act(theta, obs, k / 50.0))
        n += 1
        if obs[9] > 0.6 and -obs[2] > 0.8:
            gain += float(obs[32]) - prev
        prev = float(obs[32])
        s = stand_score(obs)
        total += s
        if obs[9] > STRICT_HEIGHT and -obs[2] > STRICT_UPRIGHT:
            strict += 1
        low = low + 1 if obs[9] < FALL_HEIGHT else 0
        if low >= FALL_STEPS or done:
            break
    mean_stand = total / steps                                # 끝나 버린 뒤는 0점으로 센다
    distance = float(info["distance"])
    fit = mean_stand if mode == "stand" else (gain + STAND_BONUS) * mean_stand       # 곱셈: 쓰러져서 끝나면(mean_stand 가 작아지면) 앞으로 쏠려서 번 거리도 줄어든다
    return {"fit": fit, "stand": mean_stand, "strict": strict / steps, "distance": distance, "gain": gain, "steps": n}


def evaluate(pool, theta, mode, duration, seeds):
    rs = pool.map(rollout, [(theta, s, duration, mode) for s in seeds])
    return {k: float(np.mean([r[k] for r in rs])) for k in ("fit", "stand", "strict", "distance", "gain")} | {"seconds": float(np.mean([r["steps"] for r in rs])) / 50}


def centered_ranks(x):
    r = np.empty(len(x))
    r[np.argsort(x)] = np.arange(len(x))
    return r / (len(x) - 1) - 0.5


def es(pool, theta, mode, gens, duration, pop, sigma, lr, rng, log, tag, eval_seeds, eval_every=10, min_gain=None):
    m, v, t = np.zeros(D), np.zeros(D), 0
    best, best_score = theta.copy(), -1.0
    for g in range(1, gens + 1):
        eps = rng.standard_normal((pop // 2, D))
        cands = np.concatenate([theta + sigma * eps, theta - sigma * eps])
        seed = int(rng.integers(1, 2 ** 30))                  # 한 세대의 후보는 모두 같은 시드(같은 장애물)로 겨룬다
        res = pool.map(rollout, [(c, seed, duration, mode) for c in cands])
        fits = np.array([r["fit"] for r in res])
        w = centered_ranks(fits)
        grad = ((w[:pop // 2] - w[pop // 2:]) @ eps) / (pop * sigma)
        t += 1
        m = 0.9 * m + 0.1 * grad
        v = 0.999 * v + 0.001 * grad * grad
        theta = theta + lr * (m / (1 - 0.9 ** t)) / (np.sqrt(v / (1 - 0.999 ** t)) + 1e-8) - 0.005 * lr * theta
        if g % eval_every == 0 or g == gens:
            ev = evaluate(pool, theta, mode, duration, eval_seeds)
            score = ev["strict"] if mode == "stand" else ev["gain"]
            if score > best_score:
                best, best_score = theta.copy(), score
            log(f"[{tag}] 세대 {g:4d}  후보 평균 {fits.mean():.3f} 최고 {fits.max():.3f} | 평가: 엄격히 선 비율 {ev['strict']:.2f} 선 채로 간 거리 {ev['gain']:.2f}m (전체 {ev['distance']:.2f}m) "
                f"버틴 시간 {ev['seconds']:.1f}s")
    return best, best_score


def pack(theta, path, name):
    from sdk import bundle
    w1, b1, w2, b2 = unpack(theta)
    blob = bundle.pack_mlp([(w1, b1, "tanh"), (w2, b2, "tanh")], obs_mean=OFFSET, obs_std=1.0 / SCALE, name=name)
    with open(path, "wb") as f:
        f.write(blob)


def subprocess_main(argv):
    import subprocess
    return subprocess.call([sys.executable, os.path.abspath(__file__)] + list(argv))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--out", required=True)
    p.add_argument("--stand-gens", type=int, default=250)
    p.add_argument("--walk-gens", type=int, default=500)
    p.add_argument("--pop", type=int, default=96)
    p.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--stand-sigma", type=float, default=0.1)
    p.add_argument("--walk-sigma", type=float, default=0.05)
    p.add_argument("--lr", type=float, default=0.03)
    p.add_argument("--clock", action="store_true", help="정책 입력에 시계(sin/cos)를 더한다")
    p.add_argument("--init-theta", help="서기 단계를 건너뛰고 이 .npy 의 가중치에서 시작한다")
    p.add_argument("--duration", type=float, default=10.0, help="걷기 단계의 에피소드 길이(초)")
    args = p.parse_args(argv)
    if args.clock and os.environ.get("ES_CLOCK") != "1":      # 작업 프로세스는 새로 뜨므로(spawn) 환경변수로 넘긴다
        os.environ["ES_CLOCK"] = "1"
        return subprocess_main(argv if argv is not None else sys.argv[1:])
    os.makedirs(args.out, exist_ok=True)
    logf = open(os.path.join(args.out, "log.txt"), "a", encoding="utf-8")

    def log(msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    rng = np.random.default_rng(args.seed)
    eval_seeds = [900_001 + i for i in range(6)]
    held_out = [700_001 + i for i in range(10)]
    result = {"args": vars(args), "hidden": H, "params": D}
    t0 = time.time()
    with mp.Pool(args.workers) as pool:
        theta = adapt_theta(np.load(args.init_theta)) if args.init_theta else init_theta(rng)
        log(f"시작: 정책 매개변수 {D}개, 후보 {args.pop}, 작업 프로세스 {args.workers}")
        result["initial"] = evaluate(pool, theta, "stand", 6.0, held_out)
        log(f"학습 전(무작위 정책)의 엄격히 선 비율 {result['initial']['strict']:.2f}")
        if args.stand_gens > 0:
            theta, _ = es(pool, theta, "stand", args.stand_gens, 6.0, args.pop, args.stand_sigma, args.lr, rng, log, "서기", eval_seeds)
            np.save(os.path.join(args.out, "stand_theta.npy"), theta)
            if not CLOCK_FREQS:
                pack(theta, os.path.join(args.out, "stand.mmb"), "서는 모델")
            result["stand"] = evaluate(pool, theta, "stand", 10.0, held_out)
            log(f"서기 결과(학습에 쓰지 않은 시드 10개, 10초): 엄격히 선 비율 {result['stand']['strict']:.2f}, 버틴 시간 {result['stand']['seconds']:.1f}s")
        if args.walk_gens > 0:
            theta, _ = es(pool, theta, "walk", args.walk_gens, args.duration, args.pop, args.walk_sigma, args.lr, rng, log, "걷기", eval_seeds)
            np.save(os.path.join(args.out, "walk_theta.npy"), theta)
            if not CLOCK_FREQS:
                pack(theta, os.path.join(args.out, "walk.mmb"), "걷는 모델")
            result["walk"] = evaluate(pool, theta, "walk", args.duration, held_out)
            log(f"걷기 결과(학습에 쓰지 않은 시드 10개, {args.duration:g}초): 선 채로 간 거리 {result['walk']['gain']:.2f}m (전체 {result['walk']['distance']:.2f}m), 엄격히 선 비율 {result['walk']['strict']:.2f}, "
                f"버틴 시간 {result['walk']['seconds']:.1f}s")
    result["seconds"] = round(time.time() - t0)
    with open(os.path.join(args.out, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    log(f"끝 ({result['seconds']}초)")


if __name__ == "__main__":
    mp.freeze_support()
    main()
