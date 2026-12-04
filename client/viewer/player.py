"""Qt 쪽: 리플레이를 재생하는 Player. QML 장면(Scene.qml)이 읽는 값들을 만든다.

계산은 viewmath.py(Qt 없음)가 하고, 여기서는 그 결과를 Qt 값(QVector3D, QQuaternion)으로 바꿔 QML 에 넘기기만 한다.
"""
import math

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtGui import QQuaternion, QVector3D

from sim import arena as arena_mod
from sim import unit

from . import viewmath as vm


def _config_from_meta(meta):
    cfg = {k: (tuple(v) if isinstance(v, list) else v) for k, v in meta["config"].items()}
    return arena_mod.ArenaConfig(**cfg)


class Player(QObject):
    changed = Signal()
    playingChanged = Signal()

    def __init__(self, replay, meta, parent=None):
        super().__init__(parent)
        self._replay = replay
        self._meta = meta
        self._config = _config_from_meta(meta)
        self._n = replay.pos_cm.shape[1]
        self._b = replay.pos_cm.shape[2]
        if self._b != len(unit.BODIES):
            raise ValueError(f"리플레이의 몸체 수 {self._b} 가 유닛 정의 {len(unit.BODIES)} 와 다르다")
        self._duration = vm.duration(replay)
        self._look = vm.LOOKS[self._config.weather]
        obstacles = arena_mod.make_obstacles(meta["seed"], self._config)
        n, cfg = self._n, self._config
        self._statics = vm.static_boxes(cfg, n, obstacles, lambda i: arena_mod.lane_center(i, n, cfg))
        self._parts = vm.all_body_parts()
        self._colors = [vm.unit_color(i) for i in range(n)]
        self._t = 0.0
        self._playing = False
        self._speed = 1.0
        self._cam_x = None
        self._positions, self._rotations, self._hud = [], [], []
        self._cam_pos, self._cam_pitch = QVector3D(), -20.0
        self._update(snap=True)

    # ----- 재생 -----

    def _update(self, snap=False, dt=0.0):
        p, q = vm.interpolate(self._replay, self._t)
        xs = p[:, 0, 0]
        pq, qq = vm.to_qt_poses(p, q)
        self._positions = [QVector3D(float(a), float(b), float(c)) for a, b, c in pq]
        self._rotations = [QQuaternion(float(w), float(x), float(y), float(z)) for w, x, y, z in qq]
        leader = float(xs.max())
        if self._cam_x is None or snap:
            self._cam_x = leader
        else:
            self._cam_x += (leader - self._cam_x) * (1.0 - math.exp(-4.0 * dt))     # 선두를 부드럽게 따라간다
        pos, pitch, _ = vm.camera_for(self._cam_x, self._n, self._config.lane_width)
        self._cam_pos, self._cam_pitch = QVector3D(*[float(v) for v in pos]), float(pitch)
        rows = vm.ranking(xs, self._meta["units"], self._t, self._config.track_length)
        self._hud = [self._hud_row(r) for r in rows]
        self.changed.emit()

    def _hud_row(self, r):
        if r["dq"]:
            text = f"실격 ({r['dq_code']})"
        elif r["finished"]:
            text = f"완주 {r['finish_time']:.1f}초"
        else:
            text = f"{max(r['x'], 0.0):.1f} m"
        return {"rank": r["rank"], "name": r["name"], "text": text, "color": self._colors[r["lane"]], "dim": bool(r["dq"])}

    @Slot(float)
    def tick(self, dt):
        """화면 갱신 때마다 부른다 (dt: 지난 시간, 초)."""
        if not self._playing:
            return
        self._t = min(self._t + dt * self._speed, self._duration)
        if self._t >= self._duration:
            self._set_playing(False)
        self._update(dt=dt)

    def _set_playing(self, value):
        if value != self._playing:
            self._playing = value
            self.playingChanged.emit()

    @Slot()
    def toggle(self):
        if not self._playing and self._t >= self._duration:
            self._t = 0.0
            self._update(snap=True)
        self._set_playing(not self._playing)

    @Slot(float)
    def seek(self, t):
        self._t = min(max(float(t), 0.0), self._duration)
        self._update(snap=True)

    @Slot(int)
    def step(self, frames):
        """프레임 단위로 앞뒤로 움직인다 (일시 정지한 채)."""
        self._set_playing(False)
        self.seek(self._t + frames / self._replay.hz)

    @Slot(float)
    def setSpeed(self, speed):
        self._speed = float(speed)
        self.changed.emit()

    # ----- QML 에 보이는 값 (바뀌는 것) -----

    def _get_positions(self):
        return self._positions

    def _get_rotations(self):
        return self._rotations

    def _get_hud(self):
        return self._hud

    def _get_cam_pos(self):
        return self._cam_pos

    def _get_cam_pitch(self):
        return self._cam_pitch

    def _get_time(self):
        return self._t

    def _get_playing(self):
        return self._playing

    def _get_speed(self):
        return self._speed

    positions = Property("QVariantList", _get_positions, notify=changed)
    rotations = Property("QVariantList", _get_rotations, notify=changed)
    hud = Property("QVariantList", _get_hud, notify=changed)
    camPos = Property(QVector3D, _get_cam_pos, notify=changed)
    camPitch = Property(float, _get_cam_pitch, notify=changed)
    time = Property(float, _get_time, notify=changed)
    playing = Property(bool, _get_playing, notify=playingChanged)
    speed = Property(float, _get_speed, notify=changed)

    # ----- QML 에 보이는 값 (고정) -----

    duration = Property(float, lambda self: self._duration, constant=True)
    bodiesPerUnit = Property(int, lambda self: self._b, constant=True)
    bodyCount = Property(int, lambda self: self._n * self._b, constant=True)
    parts = Property("QVariantList", lambda self: self._parts, constant=True)
    statics = Property("QVariantList", lambda self: self._statics, constant=True)
    unitColors = Property("QVariantList", lambda self: self._colors, constant=True)
    skinColor = Property(str, lambda self: vm.SKIN, constant=True)
    skyColor = Property(str, lambda self: self._look["sky"], constant=True)
    groundColor = Property(str, lambda self: self._look["ground"], constant=True)
    lightBrightness = Property(float, lambda self: self._look["light"], constant=True)
    fogNear = Property(float, lambda self: self._look["fog_near"], constant=True)
    fogFar = Property(float, lambda self: self._look["fog_far"], constant=True)
    weatherLabel = Property(str, lambda self: self._look["label"], constant=True)
    trackLength = Property(float, lambda self: self._config.track_length * vm.SCALE, constant=True)
    # 바닥은 경기장보다 훨씬 넓게 깔아서 멀리 지평선의 끝이 보이지 않게 한다 (유닛이 갈 수 있는 곳은 벽 안쪽뿐이다)
    groundLength = Property(float, lambda self: (self._config.track_length + 400.0) * vm.SCALE, constant=True)
    groundWidth = Property(float, lambda self: (self._n * self._config.lane_width + 400.0) * vm.SCALE, constant=True)
    groundCenterX = Property(float, lambda self: (self._config.track_length / 2 + 150.0) * vm.SCALE, constant=True)
