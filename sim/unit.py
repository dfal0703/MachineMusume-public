"""유닛(머리, 몸통, 팔 2, 다리 2)의 정의. 물리(MJCF 생성)와 화면 그리기가 같은 데이터를 본다.

좌표: 미터, MuJoCo 좌표계(Z 가 위, 달리는 방향이 +X, 왼쪽이 +Y). 서 있는 자세 기준이다.
이 값들은 모두 **임시(제안)** 이다. 게임 디자인이 정해지면 바꾼다. 바꾸면 관측·행동 형식이 영향받으므로
INTERFACE_VERSION(sim/__init__.py)을 올려야 한다.

관절은 10개이고 전부 모델이 토크로 조종한다 (기획: "관절에만 직접적인 동작 가능"):
    다리(좌/우): hip_pitch(앞뒤), hip_roll(좌우), knee
    팔(좌/우)  : shoulder, elbow
머리는 몸통에 고정이다 (v0). 발목 관절은 없다 (발은 정강이에 붙은 상자).
"""
from dataclasses import dataclass, field

# 충돌 그룹 (MuJoCo contype/conaffinity 비트). 같은 유닛의 몸통/다리는 서로 부딪히고(왼발-오른발 등),
# 팔과 머리는 바닥과 장애물에만 부딪힌다. 월드(바닥, 장애물)는 비트 1.
CONTYPE_WORLD, CONAFFINITY_WORLD = 1, 1
CONTYPE_BODY, CONAFFINITY_BODY = 2, 3       # 몸통과 다리: 월드(1)와 다른 몸통·다리(2)
CONTYPE_LIGHT, CONAFFINITY_LIGHT = 4, 1     # 팔과 머리: 월드(1)만

FOOT_FRICTION = 0.1   # 유닛 쪽 마찰은 작게 둔다. MuJoCo 는 접촉한 두 면의 마찰 중 큰 값을 쓰므로, 이래야 바닥(날씨)이 마찰을 정한다.


@dataclass(frozen=True)
class Geom:
    kind: str                    # "capsule" | "sphere" | "box"
    size: tuple                  # capsule: (반지름,), sphere: (반지름,), box: (반길이 x, y, z)
    mass: float
    pos: tuple = (0.0, 0.0, 0.0)  # sphere, box 의 위치
    fromto: tuple = None          # capsule 의 양 끝 (x1, y1, z1, x2, y2, z2)
    light: bool = False           # True 면 팔/머리 충돌 그룹


@dataclass(frozen=True)
class Joint:
    name: str                    # 접미사 없는 이름 ("hip_pitch"). 좌우는 BodySpec 의 side 로 구분한다
    axis: tuple
    range_deg: tuple
    gear: float                  # 행동 1.0 = 이 토크(N·m)
    # 수동 특성(모델이 명령하지 않아도 항상 작용한다). 몸이 부드럽게 반응해서 학습 초반의 탐색이 쉬워지도록 정했다. (design 실험 참고)
    damping: float = 6.0         # N·m·s/rad
    armature: float = 0.05       # kg·m^2 (관절의 가상 관성)
    stiffness: float = 0.0       # N·m/rad. 0 자세로 되돌리는 수동 스프링


@dataclass(frozen=True)
class Body:
    name: str
    parent: str                  # 부모 몸체 이름. 루트(몸통)는 None
    pos: tuple                   # 부모 기준 위치 (루트는 arena 가 정한다)
    joints: tuple = ()
    geoms: tuple = ()
    sites: tuple = field(default=())   # 발 접촉 센서용: (이름, 위치, 반크기)


def _leg(side, y):
    s = "_" + side
    thigh = Body(
        "thigh" + s, "torso", (0.0, y, 0.0),
        # 엉덩이 좌우(hip_roll)에는 수동 스프링을 둬서 옆으로 쓰러지는 것을 줄인다. (모델은 이 관절도 여전히 명령할 수 있다)
        joints=(Joint("hip_pitch", (0, 1, 0), (-100, 35), 150.0),
                Joint("hip_roll", (1, 0, 0), (-35, 35), 100.0, damping=10.0, stiffness=300.0)),
        geoms=(Geom("capsule", (0.06,), 4.5, fromto=(0, 0, 0, 0, 0, -0.34)),))
    shin = Body(
        "shin" + s, "thigh" + s, (0.0, 0.0, -0.40),
        joints=(Joint("knee", (0, 1, 0), (0, 135), 150.0),),
        geoms=(Geom("capsule", (0.05,), 2.5, fromto=(0, 0, 0, 0, 0, -0.35)),
               Geom("box", (0.14, 0.08, 0.02), 1.0, pos=(0.06, 0.0, -0.42))),     # 큰 발: 서 있기가 훨씬 쉬워진다
        sites=(("foot" + s, (0.06, 0.0, -0.42), (0.15, 0.09, 0.03)),))
    return thigh, shin


def _arm(side, y):
    s = "_" + side
    upper = Body(
        "uarm" + s, "torso", (0.0, y, 0.34),
        joints=(Joint("shoulder", (0, 1, 0), (-150, 60), 50.0),),
        geoms=(Geom("capsule", (0.04,), 1.6, fromto=(0, 0, 0, 0, 0, -0.20), light=True),))
    fore = Body(
        "farm" + s, "uarm" + s, (0.0, 0.0, -0.24),
        joints=(Joint("elbow", (0, 1, 0), (-135, 0), 40.0),),
        geoms=(Geom("capsule", (0.035,), 1.1, fromto=(0, 0, 0, 0, 0, -0.20), light=True),))
    return upper, fore


_torso = Body(
    "torso", None, (0.0, 0.0, 0.0),
    geoms=(Geom("capsule", (0.10,), 12.0, fromto=(0, 0, 0, 0, 0, 0.40)),
           Geom("sphere", (0.09,), 3.0, pos=(0.0, 0.0, 0.56), light=True)))   # 머리 (몸통에 고정)

_thigh_l, _shin_l = _leg("l", 0.09)
_thigh_r, _shin_r = _leg("r", -0.09)
_uarm_l, _farm_l = _arm("l", 0.17)
_uarm_r, _farm_r = _arm("r", -0.17)

# 부모가 자식보다 앞에 오는 순서. 리플레이에 기록되는 몸체 순서이기도 하다.
BODIES = (_torso, _thigh_l, _shin_l, _thigh_r, _shin_r, _uarm_l, _farm_l, _uarm_r, _farm_r)
BODY_NAMES = tuple(b.name for b in BODIES)

# 행동·관측 벡터에서 관절이 놓이는 순서. (접미사까지 붙인 이름)
JOINT_ORDER = tuple(f"{j.name}{b.name[b.name.rindex('_'):]}" for b in BODIES for j in b.joints)
JOINTS = {f"{j.name}{b.name[b.name.rindex('_'):]}": j for b in BODIES for j in b.joints}
N_JOINTS = len(JOINT_ORDER)

# 서 있을 때 몸통 원점(엉덩이)의 높이: 다리 길이 0.40 + 0.40 + 발 아래까지 0.04 = 0.84. 바닥에서 5mm 띄워 시작한다.
STAND_HEIGHT = 0.84
START_CLEARANCE = 0.005

TOTAL_MASS = sum(g.mass for b in BODIES for g in b.geoms)

assert N_JOINTS == 10, N_JOINTS
