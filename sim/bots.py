"""봇: 방에 넣을 수 있는, 플랫폼이 제공하는 모델들. 설명은 sim/README.md.

봇은 사용자 모델과 똑같은 **모델 번들**(sdk)이고 경기에서 똑같이 샌드박스로 실행된다. 특별 취급이 없다.
훈련한 가중치는 sim/bot_assets/ 에 있다. 이 목록은 개발 중에 시험과 데모에 실제로 쓴 모델들이다. 잘 달리는 모델은 없다(걷지 못한다). 방 옵션의 봇은 이 id 로 고른다.

    from sim import bots
    bots.list_bots()                  # [{"id": "lurcher", "name": "쏠림이", "description": ...}, ...]
    blob = bots.bundle("lurcher")     # 모델 번들 바이트 (같은 id 는 항상 같은 바이트)

일부러 무한 루프나 NaN 을 내는 샌드박스 시험용 모델은 방에 넣는 즉시 실격이라 봇이 아니다 (sdk 의 시험에만 있다).
"""
import os
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from sdk import bundle as _bundle

from . import ACT_DIM, OBS_DIM, unit

# 훈련한 가중치 에셋(.npz). 패키지가 아닌 폴더로 둔 것은 `unittest discover -s sim` 이 하위 패키지를 최상위로 가져오다 깨지지 않게 하려는 것이다.
ASSET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_assets")


class BotError(KeyError):
    """없는 봇 id."""


@dataclass(frozen=True)
class Bot:
    id: str            # 영문 식별자. 방 옵션에 저장되는 값
    name: str          # 화면에 보이는 이름
    description: str
    origin: str        # 어떻게 만들었는가: "훈련", "설계", "무작위"


# 목록 순서는 고정이다 (방 옵션과 화면의 순서)
BOTS = (
    Bot("lurcher", "쏠림이", "앞으로 쏠리며 몇 미터 나아가는 모델. 걷는 것이 아니라 쓰러지며 간다.", "훈련"),
    Bot("stander", "꼿꼿이", "제자리에 곧게 서 있는 모델. 관절을 곧게 선 자세에 붙잡는 PD 제어이고 학습한 것이 아니다.", "설계"),
    Bot("folder", "숙임이", "몸을 깊이 숙인 채 엉덩이만 높이 유지하는 모델. 진화 전략이 '서 있기' 지표를 속여서 찾은 자세다.", "훈련"),
    Bot("flailer", "허둥이", "무작위 가중치라 팔다리를 허우적대다 쓰러지는 모델.", "무작위"),
    Bot("limp", "흐물이", "관절에 힘을 주지 않아 바로 무너지는 모델 (토크 0).", "설계"),
)
_BY_ID = {b.id: b for b in BOTS}


def ids():
    return tuple(b.id for b in BOTS)


def get(bot_id):
    try:
        return _BY_ID[bot_id]
    except (KeyError, TypeError):
        raise BotError(f"없는 봇 {bot_id!r} (가능: {', '.join(ids())})") from None


def list_bots():
    """화면과 프로토콜에 보여 줄 봇 목록 (JSON 으로 보낼 수 있다)."""
    return [{"id": b.id, "name": b.name, "description": b.description, "origin": b.origin} for b in BOTS]


# ---------- 모델 만들기 ----------

def pd_stander_layers(kp_leg=100.0, kd_leg=10.0, kp_arm=30.0, kd_arm=3.0):
    """관절을 0 자세에 붙잡는 PD 제어를 은닉층 없는 선형 모델로 쓴다: 행동 = (kp * (0 - 각도) - kd * 속도) / gear.

    관측의 관절 각도(10:20)와 각속도(20:30)만 쓴다. 출력은 러너가 [-1, 1] 로 자른다. 5초 동안 서 있음을 sim 시험으로 확인했다.
    """
    W = np.zeros((ACT_DIM, OBS_DIM))
    for j, name in enumerate(unit.JOINT_ORDER):
        leg = "hip" in name or "knee" in name
        kp, kd = (kp_leg, kd_leg) if leg else (kp_arm, kd_arm)
        gear = unit.JOINTS[name].gear
        W[j, 10 + j] = -kp / gear
        W[j, 20 + j] = -kd / gear
    return [(W, np.zeros(ACT_DIM), "identity")], np.zeros(OBS_DIM), np.ones(OBS_DIM)


def _from_npz(name):
    with np.load(os.path.join(ASSET_DIR, name + ".npz"), allow_pickle=False) as z:
        acts = [str(a) for a in z["activations"]]
        layers = [(z[f"W{k}"], z[f"b{k}"], a) for k, a in enumerate(acts)]
        return layers, z["obs_mean"], z["obs_std"]


def _limp_layers():
    return [(np.zeros((ACT_DIM, OBS_DIM)), np.zeros(ACT_DIM), "identity")], np.zeros(OBS_DIM), np.ones(OBS_DIM)


_BUILDERS = {
    "lurcher": lambda: _from_npz("lurcher"),
    "stander": pd_stander_layers,
    "folder": lambda: _from_npz("folder"),
    "flailer": lambda: _from_npz("flailer"),
    "limp": _limp_layers,
}
assert set(_BUILDERS) == set(_BY_ID)


@lru_cache(maxsize=None)
def bundle(bot_id):
    """봇의 모델 번들 바이트. 같은 id 는 항상 같은 바이트다."""
    b = get(bot_id)
    layers, mean, std = _BUILDERS[bot_id]()
    return _bundle.pack_mlp(layers, obs_mean=mean, obs_std=std, name=b.name)
