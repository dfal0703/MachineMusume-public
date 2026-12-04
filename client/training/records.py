"""훈련 랭킹의 기록: 내 모델이 훈련장에서 세운 **최고 기록**. Qt 를 쓰지 않는다. 저장은 `ModelStore.update_record`, 서버에 올리는 것은 `client/net/lobby.py`.

- **무엇이 기록이 되나**: 훈련장 판이 끝날 때 출전한 모델마다 (결승선을 넘었는가, 넘은 시각, 달린 거리)를 잰다.
  **공식 조건**(트랙 길이와 제한 시간이 경기의 기본값과 같은 판)만 기록이 된다. 날씨마다 따로 겨룬다(미끄러운 비 속의 기록을 맑은 날과 섞지 않는다).
  봇과 라인 수는 조건이 아니다: 라인이 떨어져 있어서 내 모델의 기록에 영향을 주지 않는다(`client/training/test_ground.py`).
- **기록의 좋고 나쁨**(`better`): 결승선을 넘은 기록이 먼저이고, 그중에는 빠른 쪽이 낫다. 못 넘은 기록은 멀리 간 쪽이 낫다
  (경기의 순위 규칙과 같다. docs/PROTOCOL.md 의 `ranking`). **결승선을 넘었는지는 한 번이라도 넘었으면 넘은 것이다**(경기와 같다: `sim.race`).
- **모델마다, 날씨마다 하나만 남긴다.** 더 좋은 기록이 나올 때만 바뀐다. 시드는 판마다 달라서 장애물 배치가 다르므로 기록에는 운이 섞인다
  (사용자가 "훈련장 판의 최고 기록"으로 정했다. 같은 조건으로 공정하게 비교하는 표준 코스는 서버가 모델을 다시 달리게 해야 한다).
- **이 기록은 이 PC에서 달린 판을 본인이 알리는 것이고 서버가 다시 달려 확인하지 않는다.** 저장 파일을 고치면 거짓 기록도 만들 수 있다.
"""
import math

from sdk import bundle as _bundle

# 경기의 기본값과 같아야 한다(`sim.arena.ArenaConfig`, `WEATHERS`). 저장소가 물리 엔진(mujoco)을 불러오지 않도록 여기에 적고, 같은지는 `test_records.py` 가 본다.
OFFICIAL_TRACK_LENGTH = 50.0                            # m
OFFICIAL_DURATION = 30.0                                # 초
WEATHERS = ("clear", "rain", "dust")
MAX_DISTANCE = 1000.0                                   # m. 이보다 먼 값은 잘못된 기록이다 (결승선 50m + 뒤쪽 벽까지 합쳐도 훨씬 못 미친다)
MAX_SEED = 2 ** 31


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def is_official(weather, track_length, duration):
    """이 조건의 판이 랭킹 기록이 되는가."""
    return (weather in WEATHERS and _is_num(track_length) and _is_num(duration)
            and abs(track_length - OFFICIAL_TRACK_LENGTH) < 1e-9 and abs(duration - OFFICIAL_DURATION) < 1e-9)


def make(weather, seed, finished, finish_time, distance, generation, recorded_at):
    """기록 하나를 만든다 (공식 조건에서 달린 판이라고 여긴다). finish_time 은 넘은 시각(초), 못 넘었으면 무시한다."""
    return {"weather": weather, "track_length": OFFICIAL_TRACK_LENGTH, "duration": OFFICIAL_DURATION, "seed": int(seed),
            "finished": bool(finished), "time": round(float(finish_time), 2) if finished else -1.0, "distance": round(float(distance), 3),
            "generation": int(generation), "recorded_at": round(float(recorded_at), 3)}


def clean(record):
    """저장 파일이나 서버에서 읽은 값을 검사해서 기록 dict 로 돌려준다. 올바르지 않으면 None (고쳐 쓰지 않는다)."""
    if not isinstance(record, dict):
        return None
    try:
        weather, seed, finished = record["weather"], record["seed"], record["finished"]
        time_, distance, generation, at = record["time"], record["distance"], record["generation"], record["recorded_at"]
        track_length, duration = record["track_length"], record["duration"]
    except KeyError:
        return None
    if not is_official(weather, track_length, duration):
        return None
    if not _is_int(seed) or not 0 <= seed < MAX_SEED or not isinstance(finished, bool):
        return None
    if not _is_int(generation) or not 0 <= generation <= _bundle.MAX_GENERATION:
        return None
    if not _is_num(distance) or not -MAX_DISTANCE <= distance <= MAX_DISTANCE or not _is_num(at) or at < 0:
        return None
    if finished:
        if not _is_num(time_) or not 0 < time_ <= OFFICIAL_DURATION + 1e-6:
            return None
    elif time_ != -1:
        return None
    return {"weather": weather, "track_length": float(track_length), "duration": float(duration), "seed": seed, "finished": finished,
            "time": float(time_), "distance": float(distance), "generation": generation, "recorded_at": float(at)}


def sort_key(record):
    """작을수록 좋은 기록 (순위순 정렬 키)."""
    return (0, record["time"]) if record["finished"] else (1, -record["distance"])


def better(a, b):
    """기록 a 가 b 보다 **엄밀하게** 좋은가. b 가 없으면(None) 좋다. 같으면 먼저 세운 b 를 남긴다."""
    return b is None or sort_key(a) < sort_key(b)


def label(record):
    """사람이 읽는 한 줄: '완주 31.2초' 또는 '미완주 42.5m'."""
    if record["finished"]:
        return f"완주 {record['time']:.1f}초"
    return f"미완주 {record['distance']:.1f}m"
