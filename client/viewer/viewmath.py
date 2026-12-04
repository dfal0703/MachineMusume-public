"""뷰어의 좌표 변환과 장면 계산. **Qt 를 쓰지 않아서** 단위 테스트할 수 있다.

좌표계: sim(MuJoCo)은 Z 가 위이고 달리는 방향이 +X, 왼쪽이 +Y 다. Qt Quick 3D 는 Y 가 위이고 오른손 좌표계다.
    (x, y, z)_mujoco  ->  (x, z, -y)_qt
이 변환은 x 축으로 -90도 회전이라서 쿼터니언도 같은 회전으로 바꿔 줘야 한다: q_qt = qC * q * conj(qC).
길이는 cm 로 쓴다 (Qt Quick 3D 의 기본 도형 #Cube, #Sphere, #Cylinder 가 지름/한 변 100 단위라서 1m = 100 단위로 맞추면 편하다).
"""
import math

import numpy as np

from sim import unit

SCALE = 100.0                                  # m -> 화면 단위(cm)
_H = math.sqrt(0.5)
QC = np.array([_H, -_H, 0.0, 0.0])             # (w, x, y, z): x 축으로 -90도. MuJoCo -> Qt 기저 변환

# 장면 색 (날씨별)
LOOKS = {
    "clear": {"sky": "#8fc5ee", "ground": "#5f9a4c", "fog_near": 6000.0, "fog_far": 20000.0, "light": 1.0, "label": "맑음"},
    "rain": {"sky": "#7d8794", "ground": "#486f43", "fog_near": 2500.0, "fog_far": 9000.0, "light": 0.75, "label": "비"},
    "dust": {"sky": "#d9b97f", "ground": "#a8915a", "fog_near": 1800.0, "fog_far": 7000.0, "light": 0.9, "label": "황사"},
}

# 유닛 색 (최대 10개 구분. 그 이상은 되풀이)
PALETTE = ("#e6492d", "#2d7de6", "#2fb36a", "#f2b92a", "#9b4fd1", "#ee7fb5", "#27b7c7", "#8a5a2b", "#5b6b7a", "#c9d12e")
SKIN = "#f2c9a0"


def unit_color(i):
    return PALETTE[i % len(PALETTE)]


# ---------- 쿼터니언과 좌표 ----------

def quat_mul(a, b):
    """쿼터니언 곱 (w, x, y, z). 마지막 축이 4 인 배열이면 앞의 축은 브로드캐스트된다."""
    a, b = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    aw, ax, ay, az = a[..., 0], a[..., 1], a[..., 2], a[..., 3]
    bw, bx, by, bz = b[..., 0], b[..., 1], b[..., 2], b[..., 3]
    return np.stack([aw * bw - ax * bx - ay * by - az * bz,
                     aw * bx + ax * bw + ay * bz - az * by,
                     aw * by - ax * bz + ay * bw + az * bx,
                     aw * bz + ax * by - ay * bx + az * bw], axis=-1)


def quat_conj(q):
    q = np.asarray(q, dtype=np.float64)
    return q * np.array([1.0, -1.0, -1.0, -1.0])


def quat_rotate(q, v):
    """쿼터니언 q 로 벡터 v 를 돌린다."""
    v = np.asarray(v, dtype=np.float64)
    vq = np.concatenate([np.zeros(v.shape[:-1] + (1,)), v], axis=-1)
    return quat_mul(quat_mul(q, vq), quat_conj(q))[..., 1:]


def mj_to_qt(v):
    """위치/방향 벡터 (x, y, z) -> (x, z, -y). 마지막 축이 3 인 배열."""
    v = np.asarray(v, dtype=np.float64)
    return np.stack([v[..., 0], v[..., 2], -v[..., 1]], axis=-1)


def quat_to_qt(q):
    """MuJoCo 좌표계의 회전을 Qt 좌표계의 회전으로 바꾼다 (기저 변환: qC * q * conj(qC))."""
    return quat_mul(quat_mul(QC, q), quat_conj(QC))


def rotation_from_y(d):
    """+Y 축을 방향 d(Qt 좌표)로 돌리는 쿼터니언 (w, x, y, z). 원기둥의 축이 Y 라서 필요하다."""
    d = np.asarray(d, dtype=np.float64)
    n = np.linalg.norm(d)
    if n < 1e-12:
        return np.array([1.0, 0.0, 0.0, 0.0])
    d = d / n
    y = np.array([0.0, 1.0, 0.0])
    c = float(np.dot(y, d))
    if c > 1 - 1e-9:
        return np.array([1.0, 0.0, 0.0, 0.0])
    if c < -1 + 1e-9:
        return np.array([0.0, 1.0, 0.0, 0.0])      # 반대 방향: x 축으로 180도
    axis = np.cross(y, d)
    axis /= np.linalg.norm(axis)
    half = math.acos(c) / 2
    return np.concatenate([[math.cos(half)], axis * math.sin(half)])


# ---------- 유닛 도형 ----------

def _part(src, pos_m, scale, rot, role):
    p = mj_to_qt(pos_m) * SCALE
    return {"src": src, "px": float(p[0]), "py": float(p[1]), "pz": float(p[2]),
            "sx": float(scale[0]), "sy": float(scale[1]), "sz": float(scale[2]),
            "rw": float(rot[0]), "rx": float(rot[1]), "ry": float(rot[2]), "rz": float(rot[3]), "role": role}


def body_parts(body):
    """몸체 하나의 도형(원기둥, 구, 상자)들. 좌표는 몸체 로컬 프레임을 Qt 축으로 바꾼 값(cm)이다.

    캡슐은 원기둥 하나와 양 끝의 구 둘로 그린다. 단위(sim.unit)의 정의를 그대로 읽으므로 물리와 화면이 어긋나지 않는다.
    """
    parts = []
    ident = (1.0, 0.0, 0.0, 0.0)
    for g in body.geoms:
        role = "head" if (g.kind == "sphere") else ("torso" if body.parent is None else "limb")
        if g.kind == "capsule":
            r = g.size[0]
            p1, p2 = np.array(g.fromto[:3]), np.array(g.fromto[3:])
            d = mj_to_qt(p2 - p1)
            length = float(np.linalg.norm(p2 - p1))
            mid = (p1 + p2) / 2
            parts.append(_part("#Cylinder", mid, (2 * r * SCALE / 100, length * SCALE / 100, 2 * r * SCALE / 100), rotation_from_y(d), role))
            for end in (p1, p2):
                parts.append(_part("#Sphere", end, (2 * r * SCALE / 100,) * 3, ident, role))
        elif g.kind == "sphere":
            r = g.size[0]
            parts.append(_part("#Sphere", g.pos, (2 * r * SCALE / 100,) * 3, ident, role))
        else:   # box: 반길이 (x, y, z) 를 Qt 축 (x, z, y) 로 바꾼다
            hx, hy, hz = g.size
            parts.append(_part("#Cube", g.pos, (2 * hx * SCALE / 100, 2 * hz * SCALE / 100, 2 * hy * SCALE / 100), ident, "foot"))
    return parts


def all_body_parts():
    """sim.unit.BODIES 순서대로의 도형 목록 (리플레이의 몸체 순서와 같다)."""
    return [body_parts(b) for b in unit.BODIES]


# ---------- 리플레이 재생 ----------

def interpolate(replay, t):
    """시각 t(초)의 자세: (위치 (유닛, 몸체, 3) m, 쿼터니언 (유닛, 몸체, 4)). 프레임 사이는 선형 보간한다."""
    pos, quat = replay.positions, replay.quaternions
    f = min(max(t * replay.hz, 0.0), replay.n_frames - 1.0)
    i0 = int(math.floor(f))
    i1 = min(i0 + 1, replay.n_frames - 1)
    a = f - i0
    p = pos[i0] * (1 - a) + pos[i1] * a
    q0, q1 = quat[i0].astype(np.float64), quat[i1].astype(np.float64)
    q1 = np.where((q0 * q1).sum(-1, keepdims=True) < 0, -q1, q1)        # 같은 쪽 반구로 맞춘다
    q = q0 * (1 - a) + q1 * a
    q /= np.maximum(np.linalg.norm(q, axis=-1, keepdims=True), 1e-12)
    return p, q


def to_qt_poses(pos_m, quat):
    """(유닛, 몸체, 3), (유닛, 몸체, 4) -> 화면용 (유닛*몸체, 3) cm 와 (유닛*몸체, 4) 쿼터니언."""
    p = mj_to_qt(pos_m) * SCALE
    q = quat_to_qt(quat)
    return p.reshape(-1, 3), q.reshape(-1, 4)


def duration(replay):
    return (replay.n_frames - 1) / replay.hz


# ---------- 카메라 ----------

def camera_for(leader_x, n_units, lane_width):
    """선두 뒤에서 무리 전체를 내려다보는 카메라: (위치(cm, Qt), pitch(도), yaw(도)). 달리는 방향(+X)을 본다."""
    extent = n_units * lane_width / 2
    behind = 5.0 + 1.2 * extent
    height = 2.5 + 0.6 * extent
    ahead = 4.0
    pos = np.array([leader_x - behind, height, 0.0]) * SCALE
    pitch = -math.degrees(math.atan2(height - 0.5, behind + ahead))
    return pos, pitch, -90.0


# ---------- 순위판 ----------

def ranking(xs, units, t, track_length):
    """시각 t 의 순위판. xs: 각 유닛의 앞으로 간 거리. units: RaceResult.to_dict()["units"].

    완주한 유닛(결승선을 넘은 시각 <= t)이 먼저(빠른 순), 그다음 멀리 간 순, 실격(실격 시각 <= t)은 맨 뒤다.
    """
    rows = []
    for i, u in enumerate(units):
        finished = bool(u["finished"]) and u["finish_time"] <= t + 1e-9
        dq = bool(u["dq"]) and u["dq_time"] <= t + 1e-9
        rows.append({"lane": i, "name": u["name"] or f"라인 {i + 1}", "x": float(xs[i]), "finished": finished,
                     "finish_time": u["finish_time"] if finished else None, "dq": dq, "dq_code": u["dq"] if dq else ""})
    rows.sort(key=lambda r: (r["dq"], not r["finished"], r["finish_time"] if r["finished"] else 0.0, -r["x"], r["lane"]))
    for k, r in enumerate(rows):
        r["rank"] = k + 1
    return rows


# ---------- 고정 장면 (바닥, 라인, 출발선/결승선, 장애물) ----------

WALL_COLOR = "#cfe0f2"
WALL_OPACITY = 0.28      # 반투명: 벽 뒤에서 보는 카메라가 유닛을 가리지 않게 한다


def _box(cx, cy, cz, sx, sy, sz, color, opacity=1.0):
    """미터 단위의 상자 -> 화면 단위(cm) dict. 중심은 MuJoCo 좌표, 크기는 (x, y, z) 전체 길이."""
    c = mj_to_qt((cx, cy, cz)) * SCALE
    return {"x": float(c[0]), "y": float(c[1]), "z": float(c[2]),
            "sx": sx * SCALE / 100, "sy": sz * SCALE / 100, "sz": sy * SCALE / 100, "color": color, "opacity": float(opacity)}


def static_boxes(config, n_units, obstacles, lane_center):
    """라인 경계선, 출발선, 결승선, 장애물을 얇은 상자들로 만든다. lane_center(i): 라인 i 의 중심 y (m)."""
    boxes = []
    w, L = config.lane_width, config.track_length
    for i in range(n_units + 1):
        y = lane_center(0) - w / 2 + i * w
        boxes.append(_box(L / 2, y, 0.005, L + 6.0, 0.06, 0.01, "#f2f2f2"))
    mid = (lane_center(0) + lane_center(n_units - 1)) / 2
    span = n_units * w
    boxes.append(_box(0.0, mid, 0.006, 0.20, span, 0.012, "#ffffff"))                  # 출발선
    for k in range(int(span / 0.5)):                                                  # 결승선: 체커
        color = "#202020" if k % 2 == 0 else "#ffffff"
        boxes.append(_box(L, lane_center(0) - w / 2 + 0.25 + k * 0.5, 0.006, 0.40, 0.5, 0.012, color))
    for i in range(n_units):
        for o in obstacles:
            boxes.append(_box(o.x, lane_center(i), o.height / 2, o.depth, w - 0.2, o.height, "#e8742a"))
    # 경기장 벽: 물리 모델과 같은 정의(sim.arena.wall_boxes)를 읽는다. 반투명이다.
    from sim import arena as arena_mod
    for _name, c, half in arena_mod.wall_boxes(n_units, config):
        boxes.append(_box(c[0], c[1], c[2], 2 * half[0], 2 * half[1], 2 * half[2], WALL_COLOR, opacity=WALL_OPACITY))
    return boxes
