"""경기장: 바닥, 라인, 장애물, 날씨와 유닛들. MJCF 를 만들고, 관측을 계산하고, 행동을 적용한다.

Arena 하나는 **한 번의 경기(또는 한 번의 훈련 에피소드)** 다. 장애물이 시드에 따라 달라서 모델을 새로 컴파일하므로,
다시 시작하려면 새 Arena 를 만든다. 같은 (n_units, config, seed)는 같은 장면을 만든다.

관측·행동 형식(INTERFACE_VERSION 1)은 OBS_LAYOUT 와 sim/README.md. 값은 SI 단위다 (m, rad, N·m).
트랙 길이, 장애물, 날씨의 세기는 모두 **임시(제안)** 값이다.
"""
from dataclasses import dataclass

import mujoco
import numpy as np

from . import ACT_DIM, CONTROL_HZ, OBS_DIM, PHYSICS_DT, SUBSTEPS, unit

# 관측 벡터의 구성: (이름, 시작, 끝)
OBS_LAYOUT = (
    ("gravity_body", 0, 3),        # 몸통 좌표계에서 본 중력 방향 단위 벡터. 서 있으면 (0, 0, -1)
    ("lin_vel_body", 3, 6),        # 몸통 좌표계의 선속도 (m/s). x 가 앞쪽
    ("ang_vel_body", 6, 9),        # 몸통 좌표계의 각속도 (rad/s)
    ("height", 9, 10),             # 몸통(엉덩이) 높이 (m). 서 있으면 약 0.84
    ("joint_pos", 10, 20),         # 관절 각도 (rad), JOINT_ORDER 순서
    ("joint_vel", 20, 30),         # 관절 각속도 (rad/s)
    ("foot_contact", 30, 32),      # 왼발, 오른발이 바닥에 닿으면 1.0
    ("progress", 32, 33),          # 출발선에서 앞으로 간 거리 (m)
    ("lane_offset", 33, 34),       # 내 라인 중심에서 옆으로 벗어난 거리 (m). 라인을 지켜야 하는 제한은 없다
    ("next_obstacles", 34, 38),    # 앞쪽 가장 가까운 장애물 2개: (거리1, 높이1, 거리2, 높이2). 없으면 (SENSOR_RANGE, 0)
)
SENSOR_RANGE = 10.0                # 장애물 센서가 보는 최대 거리 (m)
FOOT_TOUCH_THRESHOLD = 1.0         # 이 힘(N) 이상이면 닿은 것

assert OBS_LAYOUT[-1][2] == OBS_DIM


@dataclass(frozen=True)
class Weather:
    friction: float       # 바닥과 장애물의 마찰 계수
    wind_x: float         # 몸통에 계속 가해지는 힘 (N). 음수가 맞바람
    sensor_noise: float   # 장애물 센서 거리에 더하는 잡음의 표준편차 (m)


# 날씨는 "변화를 주되, 처음 배우는 유닛이 서 있을 수는 있게" 순하게 정했다. 맑음이 기준이고, 비는 미끄럽고, 황사는 맞바람과 센서 잡음이 있다.
# 황사의 맞바람 3N 은 측정으로 정했다: 직접 설계한 PD 서기 모델은 맞바람 5N 까지 버티고 7N 부터 넘어졌다(뒷바람은 20N 까지 버팀).
# 즉 한계의 약 60% 다. 세기는 학습이 어느 정도 되는지 알게 되면 다시 조정한다.
WEATHERS = {
    "clear": Weather(friction=1.0, wind_x=0.0, sensor_noise=0.0),
    "rain": Weather(friction=0.6, wind_x=0.0, sensor_noise=0.0),
    "dust": Weather(friction=0.9, wind_x=-3.0, sensor_noise=0.3),
}


@dataclass(frozen=True)
class ArenaConfig:
    # 트랙과 장애물의 값은 design 실험(진화 전략으로 몇 분 훈련한 모델이 8초에 약 3~6m)에서 정했다. 잘 훈련된 모델의 속도는 아직 모른다.
    track_length: float = 50.0    # 결승선 (m). 처음 훈련한 모델은 못 넘고, 어느 정도 학습한 모델이 30초 안에 넘는 길이를 목표로 했다 (약 1.7m/s)
    lane_width: float = 2.0
    duration: float = 30.0        # 경기/에피소드 제한 시간 (초)
    weather: str = "clear"
    first_obstacle_x: float = 8.0
    obstacle_gap: tuple = (6.0, 12.0)       # 장애물 사이 간격의 범위 (m)
    obstacle_height: tuple = (0.03, 0.08)   # 장애물 높이의 범위 (m). 다리 길이 0.8m 의 유닛이 넘을 수 있는 낮은 턱
    obstacle_depth: tuple = (0.15, 0.40)    # 달리는 방향 두께의 범위 (m)
    # 경기장 벽: 유닛은 경기장 밖으로 나갈 수 없다. 양옆은 가장자리 라인 바로 바깥, 뒤는 출발선 뒤, 앞은 결승선 뒤다.
    wall_height: float = 2.0      # 서 있는 유닛의 머리 끝(약 1.5m)보다 높게
    start_margin: float = 3.0     # 출발선에서 뒤쪽 벽 안쪽 면까지 (m)
    end_margin: float = 8.0       # 결승선에서 앞쪽 벽 안쪽 면까지 (m). 완주한 유닛이 달려 나갈 여유


WALL_THICKNESS = 0.5   # m
WALL_FRICTION = 0.3


@dataclass(frozen=True)
class Obstacle:
    x: float        # 중심
    depth: float
    height: float

    @property
    def front(self):
        return self.x - self.depth / 2


def make_obstacles(seed, config):
    """시드로 장애물 배치를 만든다. **모든 라인에 똑같이** 놓인다 (기획: 장애물은 모든 라인에 동일하게 랜덤 생성)."""
    rng = np.random.default_rng([int(seed), 1])
    out, x = [], config.first_obstacle_x
    while x < config.track_length - 5.0:
        out.append(Obstacle(x=round(float(x), 3),
                            depth=round(float(rng.uniform(*config.obstacle_depth)), 3),
                            height=round(float(rng.uniform(*config.obstacle_height)), 3)))
        x += float(rng.uniform(*config.obstacle_gap))
    return tuple(out)


def lane_center(i, n_units, config):
    return (i - (n_units - 1) / 2) * config.lane_width


def arena_bounds(n_units, config):
    """유닛이 있을 수 있는 영역의 안쪽 경계: (x_min, x_max, y_min, y_max) (m)."""
    half = n_units * config.lane_width / 2
    return (-config.start_margin, config.track_length + config.end_margin, -half, half)


def wall_boxes(n_units, config):
    """경기장의 네 벽: [(이름, 중심 (x, y, z), 반 크기 (x, y, z))] (m). 물리 모델과 화면이 같은 정의를 쓴다."""
    x0, x1, y0, y1 = arena_bounds(n_units, config)
    t, h = WALL_THICKNESS / 2, config.wall_height / 2
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    lx, ly = (x1 - x0) / 2 + WALL_THICKNESS, (y1 - y0) / 2
    return [("wall_left", (cx, y1 + t, h), (lx, t, h)),
            ("wall_right", (cx, y0 - t, h), (lx, t, h)),
            ("wall_back", (x0 - t, cy, h), (t, ly, h)),
            ("wall_front", (x1 + t, cy, h), (t, ly, h))]


# ---------- MJCF 생성 ----------

def _f(*xs):
    return " ".join(f"{x:.6g}" for x in xs)


def _geom_xml(g, name, mu):
    group = (unit.CONTYPE_LIGHT, unit.CONAFFINITY_LIGHT) if g.light else (unit.CONTYPE_BODY, unit.CONAFFINITY_BODY)
    common = f'name="{name}" mass="{g.mass}" contype="{group[0]}" conaffinity="{group[1]}" friction="{mu} 0.005 0.0001"'
    if g.kind == "capsule":
        return f'<geom type="capsule" fromto="{_f(*g.fromto)}" size="{_f(*g.size)}" {common}/>'
    if g.kind == "sphere":
        return f'<geom type="sphere" pos="{_f(*g.pos)}" size="{_f(*g.size)}" {common}/>'
    return f'<geom type="box" pos="{_f(*g.pos)}" size="{_f(*g.size)}" {common}/>'


def _body_xml(body, prefix, children, root_pos=None):
    name = prefix + body.name
    pos = root_pos if root_pos is not None else body.pos
    parts = [f'<body name="{name}" pos="{_f(*pos)}">']
    if body.parent is None:
        parts.append(f'<freejoint name="{prefix}root"/>')
    suffix = body.name[body.name.rindex("_"):] if "_" in body.name else ""
    for j in body.joints:
        lo, hi = j.range_deg
        # solreflimit/solimplimit: 관절 한계를 단단하게 한다. 기본값에서는 임의 토크에 무릎이 최대 15도 넘었고,
        # 이 값으로 7도, 위반 스텝 비율 12% -> 1~2% 로 줄었다. (solreflimit 의 첫 값은 timestep 의 2배가 MuJoCo 의 허용 최소)
        stiff = f' stiffness="{j.stiffness:g}"' if j.stiffness else ""
        parts.append(f'<joint name="{prefix}{j.name}{suffix}" type="hinge" axis="{_f(*j.axis)}" '
                     f'range="{lo} {hi}" damping="{j.damping:g}" armature="{j.armature:g}"{stiff} '
                     f'solreflimit="{2 * PHYSICS_DT:g} 1" solimplimit="0.95 0.99 0.001"/>')
    for k, g in enumerate(body.geoms):
        parts.append(_geom_xml(g, f"{name}_g{k}", unit.FOOT_FRICTION))
    for sname, spos, ssize in body.sites:
        parts.append(f'<site name="{prefix}{sname}" type="box" pos="{_f(*spos)}" size="{_f(*ssize)}"/>')
    for child in children.get(body.name, ()):
        parts.append(_body_xml(child, prefix, children))
    parts.append("</body>")
    return "\n".join(parts)


def build_mjcf(n_units, config, obstacles):
    weather = WEATHERS[config.weather]
    children = {}
    for b in unit.BODIES:
        if b.parent is not None:
            children.setdefault(b.parent, []).append(b)
    half_len = config.track_length / 2 + 30
    half_wid = n_units * config.lane_width / 2 + 5
    world = [f'<geom name="floor" type="plane" pos="{config.track_length / 2:g} 0 0" size="{half_len:g} {half_wid:g} 0.1" '
             f'contype="{unit.CONTYPE_WORLD}" conaffinity="{unit.CONAFFINITY_WORLD}" friction="{weather.friction} 0.005 0.0001"/>']
    for i in range(n_units):
        cy = lane_center(i, n_units, config)
        for k, o in enumerate(obstacles):
            world.append(f'<geom name="obs_{i}_{k}" type="box" pos="{_f(o.x, cy, o.height / 2)}" '
                         f'size="{_f(o.depth / 2, config.lane_width / 2 - 0.1, o.height / 2)}" '
                         f'contype="{unit.CONTYPE_WORLD}" conaffinity="{unit.CONAFFINITY_WORLD}" friction="{weather.friction} 0.005 0.0001"/>')
    for wname, wpos, whalf in wall_boxes(n_units, config):
        world.append(f'<geom name="{wname}" type="box" pos="{_f(*wpos)}" size="{_f(*whalf)}" '
                     f'contype="{unit.CONTYPE_WORLD}" conaffinity="{unit.CONAFFINITY_WORLD}" friction="{WALL_FRICTION} 0.005 0.0001"/>')
    bodies, motors, sensors = [], [], []
    root = unit.BODIES[0]
    for i in range(n_units):
        prefix = f"u{i}_"
        cy = lane_center(i, n_units, config)
        bodies.append(_body_xml(root, prefix, children, root_pos=(0.0, cy, unit.STAND_HEIGHT + unit.START_CLEARANCE)))
        for jname in unit.JOINT_ORDER:
            motors.append(f'<motor name="{prefix}{jname}" joint="{prefix}{jname}" gear="{unit.JOINTS[jname].gear:g}" '
                          f'ctrllimited="true" ctrlrange="-1 1"/>')
        for side in ("l", "r"):
            sensors.append(f'<touch name="{prefix}touch_{side}" site="{prefix}foot_{side}"/>')
    return (f'<mujoco model="mm_arena">\n<option timestep="{PHYSICS_DT}" gravity="0 0 -9.81"/>\n<worldbody>\n'
            + "\n".join(world) + "\n" + "\n".join(bodies) + "\n</worldbody>\n<actuator>\n" + "\n".join(motors)
            + "\n</actuator>\n<sensor>\n" + "\n".join(sensors) + "\n</sensor>\n</mujoco>")


# ---------- Arena ----------

class Arena:
    def __init__(self, n_units, config=ArenaConfig(), seed=0):
        if config.weather not in WEATHERS:
            raise ValueError(f"알 수 없는 날씨 {config.weather!r} (가능: {sorted(WEATHERS)})")
        if not (1 <= n_units <= 32):
            raise ValueError("유닛은 1~32개")
        self.n, self.config, self.seed = n_units, config, int(seed)
        self.weather = WEATHERS[config.weather]
        self.obstacles = make_obstacles(seed, config)
        self.bounds = arena_bounds(n_units, config)      # (x_min, x_max, y_min, y_max): 이 안쪽에만 있을 수 있다
        self.model = mujoco.MjModel.from_xml_string(build_mjcf(n_units, config, self.obstacles))
        self.data = mujoco.MjData(self.model)
        self._rng = np.random.default_rng([self.seed, 2])   # 센서 잡음 전용
        self.time = 0.0

        m = self.model
        nm = lambda kind, name: mujoco.mj_name2id(m, kind, name)   # noqa: E731
        B, J, A, S = mujoco.mjtObj.mjOBJ_BODY, mujoco.mjtObj.mjOBJ_JOINT, mujoco.mjtObj.mjOBJ_ACTUATOR, mujoco.mjtObj.mjOBJ_SENSOR
        self._torso = np.array([nm(B, f"u{i}_torso") for i in range(n_units)])
        self._bodies = np.array([[nm(B, f"u{i}_{b}") for b in unit.BODY_NAMES] for i in range(n_units)])
        root_j = [nm(J, f"u{i}_root") for i in range(n_units)]
        self._root_q = np.array([m.jnt_qposadr[j] for j in root_j])
        self._root_v = np.array([m.jnt_dofadr[j] for j in root_j])
        jj = [[nm(J, f"u{i}_{n}") for n in unit.JOINT_ORDER] for i in range(n_units)]
        self._jq = np.array([[m.jnt_qposadr[j] for j in row] for row in jj])
        self._jv = np.array([[m.jnt_dofadr[j] for j in row] for row in jj])
        self._act = np.array([[nm(A, f"u{i}_{n}") for n in unit.JOINT_ORDER] for i in range(n_units)])
        self._touch = np.array([[m.sensor_adr[nm(S, f"u{i}_touch_{s}")] for s in ("l", "r")] for i in range(n_units)])
        self._lane_y = np.array([lane_center(i, n_units, config) for i in range(n_units)])
        # 장애물 센서용 (앞쪽 가장자리 기준으로 정렬되어 있다)
        fronts = np.array([o.front for o in self.obstacles] + [np.inf, np.inf])
        heights = np.array([o.height for o in self.obstacles] + [0.0, 0.0])
        self._fronts, self._heights = fronts, heights
        mujoco.mj_forward(m, self.data)

    # ----- 상태 읽기 -----

    def _torso_x(self):
        return self.data.xpos[self._torso, 0]

    def progress(self):
        """각 유닛이 출발선에서 앞으로 간 거리 (m)."""
        return self._torso_x().copy()

    def observe(self):
        """모든 유닛의 관측: (n_units, OBS_DIM) float32."""
        d = self.data
        out = np.empty((self.n, OBS_DIM), dtype=np.float64)
        R = d.xmat[self._torso].reshape(self.n, 3, 3)          # 몸통 -> 월드 회전
        out[:, 0:3] = -R[:, 2, :]                              # R^T @ (0, 0, -1)
        v_world = d.qvel[self._root_v[:, None] + np.arange(3)]
        out[:, 3:6] = np.einsum("nji,nj->ni", R, v_world)      # R^T @ v
        out[:, 6:9] = d.qvel[self._root_v[:, None] + 3 + np.arange(3)]   # 자유 관절의 각속도는 이미 몸통 좌표계다
        out[:, 9] = d.xpos[self._torso, 2]
        out[:, 10:20] = d.qpos[self._jq]
        out[:, 20:30] = d.qvel[self._jv]
        out[:, 30:32] = (d.sensordata[self._touch] > FOOT_TOUCH_THRESHOLD)
        xs = self._torso_x()
        out[:, 32] = xs
        out[:, 33] = d.xpos[self._torso, 1] - self._lane_y
        idx = np.searchsorted(self._fronts, xs, side="right")   # 내 앞쪽 첫 장애물의 위치
        dist = np.stack([self._fronts[idx] - xs, self._fronts[idx + 1] - xs], axis=1)
        hts = np.stack([self._heights[idx], self._heights[idx + 1]], axis=1)
        dist = np.where(np.isfinite(dist), dist, SENSOR_RANGE)
        if self.weather.sensor_noise > 0:
            dist = dist + self._rng.normal(0.0, self.weather.sensor_noise, dist.shape)
        dist = np.clip(dist, 0.0, SENSOR_RANGE)
        hts = np.where(dist >= SENSOR_RANGE, 0.0, hts)
        out[:, 34] = dist[:, 0]
        out[:, 35] = hts[:, 0]
        out[:, 36] = dist[:, 1]
        out[:, 37] = hts[:, 1]
        return out.astype(np.float32)

    def poses(self):
        """리플레이용 몸체 자세: (n_units, len(BODY_NAMES), 7) float32 = 위치(3) + 쿼터니언(w, x, y, z)."""
        d = self.data
        return np.concatenate([d.xpos[self._bodies], d.xquat[self._bodies]], axis=2).astype(np.float32)

    def fallen(self):
        """몸통이 바닥에 가깝거나 크게 기울어 있으면 True. 규칙이 아니라 참고용 표시다."""
        z = self.data.xpos[self._torso, 2]
        R = self.data.xmat[self._torso].reshape(self.n, 3, 3)
        upright = R[:, 2, 2]      # 몸통 z 축이 월드 z 축과 이루는 각의 코사인 (서 있으면 1, 누우면 0)
        return (z < 0.45) | (upright < 0.3)

    # ----- 진행 -----

    def step(self, actions):
        """제어 한 번(1/CONTROL_HZ 초). actions: (n_units, ACT_DIM), [-1, 1] 로 자르고 NaN 은 0 으로 쓴다."""
        a = np.nan_to_num(np.asarray(actions, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
        if a.shape != (self.n, ACT_DIM):
            raise ValueError(f"행동은 ({self.n}, {ACT_DIM}) 모양이어야 한다 (받은 모양: {a.shape})")
        self.data.ctrl[self._act] = np.clip(a, -1.0, 1.0)
        wind = self.weather.wind_x
        for _ in range(SUBSTEPS):
            if wind:
                self.data.xfrc_applied[self._torso, 0] = wind
            mujoco.mj_step(self.model, self.data)
        self.time += 1.0 / CONTROL_HZ

    @property
    def time_up(self):
        return self.time >= self.config.duration - 1e-9
