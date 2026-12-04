"""학습 프로그램이 로컬 훈련장을 쓰는 **최소한의 예**. 이 라이브러리 쓰는 법을 보여 주는 것이고, 잘 달리게 만드는 학습법이 아니다.

    python -m client.training.example_learner --iterations 10 --duration 4              새 모델을 만들어 학습한다
    python -m client.training.example_learner --iterations 10 --model m1                 이미 있는 모델 m1 을 이어서 학습한다 (세대도 이어진다)

하는 일 (가장 단순한 언덕 오르기, (1+1)-ES):
  1. 모델을 하나 만든다(store.create) 또는 이미 있는 모델의 저장된 가중치를 꺼낸다(--model).
  2. 훈련장 방을 연다.              TrainingGround(store, [모델], bots=...)
  3. 판마다 정책의 가중치에 잡음을 더해 한 판 달린다. 환경은 보상을 주지 않으므로 **무엇을 좋게 볼지는 학습 프로그램이 정한다**
     (여기서는 마지막에 앞으로 간 거리).
  4. 더 멀리 갔으면 그 가중치를 받아들인다.
  5. 판이 끝날 때마다 훈련장이 세대를 올리고 훈련 데이터를 저장한다 (이 프로그램은 신경 쓰지 않는다).
  6. 끝나면 가중치를 모델 번들로 포장해서 저장하고(`save_bundle`), 새 모델이면 대표 모델 칸에 두고 서버에 올릴 수 있는지 검사한다.

학습 프로그램이 자기 모델의 행동을 직접 계산하므로 `ground.step()`에 행동을 넘긴다. 번들을 저장소에 넣어 두면 학습 프로그램 없이도
`ground.play()`나 `python -m client.training play`로 같은 모델이 달린다.
"""
import argparse
import sys

import numpy as np

from sdk import bundle
from sim import ACT_DIM, OBS_DIM

from .ground import TrainingGround
from .store import ModelStore

HIDDEN = 16
ACTIVATION = {"identity": lambda x: x, "tanh": np.tanh, "relu": lambda x: np.maximum(x, 0.0), "sigmoid": lambda x: 1.0 / (1.0 + np.exp(-x))}


class Policy:
    """MLP 정책: 층 목록 [(W, b, 활성화 이름), ...] 과 (있으면) 관측 정규화. 모델 번들(sdk.bundle.pack_mlp)과 같은 모양이라 그대로 포장된다."""

    def __init__(self, layers, mean=None, std=None):
        self.layers, self.mean, self.std = layers, mean, std

    def act(self, obs):
        """관측 -> 행동."""
        x = obs if self.mean is None else (obs - self.mean) / self.std
        for w, b, name in self.layers:
            x = ACTIVATION[name](w @ x + b)
        return x

    def perturbed(self, rng, sigma):
        """모든 가중치와 편향에 잡음을 더한 새 정책 (관측 정규화는 그대로)."""
        return Policy([(w + sigma * rng.standard_normal(w.shape), b + sigma * rng.standard_normal(b.shape), name) for w, b, name in self.layers],
                      self.mean, self.std)

    def pack(self, name):
        return bundle.pack_mlp(self.layers, obs_mean=self.mean, obs_std=self.std, name=name)


def init_policy(rng):
    """처음 시작하는 정책: 관측 38 -> 은닉 16(tanh) -> 행동 10(tanh)."""
    return Policy([(rng.standard_normal((HIDDEN, OBS_DIM)) * 0.1, np.zeros(HIDDEN), "tanh"),
                   (rng.standard_normal((ACT_DIM, HIDDEN)) * 0.1, np.zeros(ACT_DIM), "tanh")])


def load_policy(blob):
    """저장된 모델 번들에서 정책을 꺼낸다(이어서 학습하려고). 신경망 코어로 만든 모델이 아니면 sdk.bundle.BundleError."""
    layers, mean, std = bundle.read_mlp(blob)
    return Policy(layers, mean, std)


def rollout(ground, policy, seed):
    """정책 하나로 한 판을 달린다. 마지막 info 를 돌려준다. (판이 끝나면 훈련장이 세대를 올리고 데이터를 저장한다)"""
    obs = ground.reset(seed)
    done = False
    info = {}
    while not done:
        obs, done, info = ground.step(policy.act(obs))
    return info


def learn(store, iterations=10, duration=None, seed=0, name="예제 학습자", bots=("stander", "lurcher"), sigma=0.05,
          on_ground=None, progress=None, should_stop=None, model_id=None):
    """모델을 만들어 iterations 번 시도해 보고, 가장 멀리 간 가중치를 번들로 저장한다. 만든 모델(Model)을 돌려준다.

    model_id 를 주면 새 모델을 만들지 않고 **그 모델을 이어서 학습한다**: 저장된 번들의 가중치(와 관측 정규화)에서 시작하고,
    판마다 오르는 세대도 그 모델의 세대에서 이어진다(저장소가 세대를 올린다). 신경망 코어로 만든 MLP 만 된다(아니면 sdk.bundle.BundleError).

    게임 화면의 훈련장 탭이 이 학습기를 돌릴 때 쓰는 선택 인자(없으면 아무 일도 없다):
      on_ground(ground): 훈련장 방을 만든 직후에 부른다 (`ground.show()` 로 판을 보여 주려고).
      progress(번째, 전체, 이번 판의 거리, 지금까지 가장 먼 거리): 한 판을 마칠 때마다 부른다.
      should_stop(): True 를 돌려주면 거기서 멈추고 그때까지의 가장 좋은 가중치를 저장한다."""
    rng = np.random.default_rng(seed)
    if model_id is None:
        model, best = store.create(name), init_policy(rng)
    else:
        model = store.get(model_id)
        best, name = load_policy(store.bundle(model_id)), model.name     # 없는 모델, 번들 없음, MLP 가 아님은 여기서 알린다
    ground = TrainingGround(store, [model.id], bots=bots, duration=duration)
    if on_ground is not None:
        on_ground(ground)
    best_distance = rollout(ground, best, seed=seed)["distance"]
    if progress is not None:
        progress(1, iterations, best_distance, best_distance)
    for i in range(1, iterations):
        if should_stop is not None and should_stop():
            break
        candidate = best.perturbed(rng, sigma)
        distance = rollout(ground, candidate, seed=seed + i)["distance"]
        if distance >= best_distance:
            best, best_distance = candidate, distance
        if progress is not None:
            progress(i + 1, iterations, distance, best_distance)
    store.save_bundle(model.id, best.pack(name))
    return store.get(model.id)


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m client.training.example_learner", description=__doc__.split("\n")[0])
    p.add_argument("--iterations", type=int, default=10)
    p.add_argument("--duration", type=float, help="한 판의 제한 시간(초). 생략하면 경기와 같다")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--root", help="저장소 폴더 (기본: 사용자 설정 폴더의 models/)")
    p.add_argument("--model", help="이 모델(번호, 예: m1)을 이어서 학습한다. 생략하면 새 모델을 만든다")
    args = p.parse_args(argv)
    store = ModelStore(args.root)
    before = store.get(args.model).generation if args.model else None
    model = learn(store, args.iterations, args.duration, args.seed, model_id=args.model)
    if args.model:
        print(f"{model.id} '{model.name}': 이어서 {args.iterations}판을 마쳐서 세대 {before} -> {model.generation}, 훈련 데이터 {len(store.episodes(model.id))}판 저장")
        return 0
    print(f"{model.id} '{model.name}': {args.iterations}판을 마쳐서 세대 {model.generation}, 훈련 데이터 {len(store.episodes(model.id))}판 저장")
    store.assign_slot(1, model.id)
    plan = store.prepare_uploads()
    print(f"대표 모델 1번 칸에 두었다. 서버에 올릴 수 있는가: {'예' if plan.ok else '아니오: ' + plan.problems[0].message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
