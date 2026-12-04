"""훈련 랭킹의 기록 저장소 (sqlite3). 사용자가 **훈련장에서 세운 최고 기록**을 날씨마다 하나씩 받아서 순위표를 낸다(C-35).

서버는 판을 다시 달리지 않는다. 올라오는 기록은 **본인이 알리는 값**이라서 서버는 모양과 범위만 확인하고(validate) 순위만 낸다.
훈련장은 각자 PC에서 도는 파이썬 학습 프로그램이 직접 조종하므로 서버가 그 판을 재현할 수 없다. 거짓 기록을 판별하지 못한다는 한계는 docs/PROTOCOL.md 에 적혀 있다.

- 사용자마다 날씨마다 **기록 하나**. 더 좋을 때만 바뀐다(엄밀하게: 같거나 나쁘면 저장된 것을 그대로 둔다).
- 좋고 나쁨: 결승선을 넘은(finished) 기록이 먼저, 그중에는 time 이 작은 쪽이 낫다. 못 넘은 기록은 distance 가 큰 쪽이 낫다. 같으면 먼저 저장된 쪽이 낫다.
  순위는 겹치지 않고 1, 2, 3... 이다 (client/training/records.py 의 better 와 같은 규칙).
- 순위표는 메모리에 있다(날씨마다 정렬해 둔 튜플). ranking() 은 디스크를 건드리지 않으므로 이벤트 루프에서 불러도 된다.
  submit() 은 디스크에 쓰므로 스레드에서 부른다(스레드 안전). 디스크에 쓴 **뒤에** 순위표를 바꾼다.
"""
import math
import os
import sqlite3
import threading

# sim 이 정한 공식 조건: sim/arena.py 의 ArenaConfig 기본값과 같아야 한다 (sim 은 numpy/mujoco 가 필요해서 서버가 불러오지 못한다. test_protocol_doc 가 소스 글자로 대조한다).
OFFICIAL_TRACK_LENGTH = 50.0    # m
OFFICIAL_DURATION = 30.0        # 초
MAX_SEED = 2 ** 31 - 1
MAX_GENERATION = 10 ** 9
MAX_DISTANCE = 1000.0           # m
NAME_MAX = 64                   # 모델 이름의 글자 수
MAX_SPEED = 12.0                # m/s. 완주 기록의 평균 속도가 이보다 빠르면 물리적으로 말이 안 되는 기록이다 (어설픈 거짓 기록을 거르는 정도)
RANKING_LIMIT = 50              # ranking_get 이 한 번에 주는 최대 사람 수


def _num(v):
    """유한한 수(불리언 제외)인가. 아주 큰 정수도 안전하게 거른다 (math.isfinite 는 float 로 바꾸다 OverflowError 가 난다)."""
    if type(v) not in (int, float):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def _int_in(v, low, high):
    return type(v) is int and low <= v <= high


def validate(msg, weathers):
    """record_submit 메시지를 검사한다. 돌려주는 값: (기록 dict, None) 또는 (None, (에러 코드, 설명)). 어긋나면 아무것도 저장하지 않는다.
    기록 dict 의 값은 모두 형식이 확인된 것이다(time 은 못 넘었으면 -1)."""
    weather = msg.get("weather")
    if not isinstance(weather, str) or weather not in weathers:
        return None, ("bad_weather", f"weather 는 {list(weathers)} 중 하나여야 합니다.")
    track, duration = msg.get("track_length"), msg.get("duration")
    if not _num(track) or not _num(duration):
        return None, ("bad_record", "track_length 와 duration 은 유한한 수여야 합니다.")
    if abs(track - OFFICIAL_TRACK_LENGTH) > 1e-9 or abs(duration - OFFICIAL_DURATION) > 1e-9:
        return None, ("record_conditions", f"공식 조건(track_length {OFFICIAL_TRACK_LENGTH:g}, duration {OFFICIAL_DURATION:g})의 판만 기록으로 받습니다.")
    seed, finished = msg.get("seed"), msg.get("finished")
    if not _int_in(seed, 0, MAX_SEED):
        return None, ("bad_record", f"seed 는 0~{MAX_SEED} 의 정수여야 합니다.")
    if type(finished) is not bool:
        return None, ("bad_record", "finished 는 참/거짓이어야 합니다.")
    time_ = msg.get("time")
    if finished:
        if not _num(time_) or not (0 < time_ <= OFFICIAL_DURATION):
            return None, ("bad_record", f"완주한 기록의 time 은 0 보다 크고 {OFFICIAL_DURATION:g} 이하인 수여야 합니다.")
        if OFFICIAL_TRACK_LENGTH / time_ > MAX_SPEED:
            return None, ("bad_record", "완주 시각이 물리적으로 불가능한 속도입니다.")
        time_ = float(time_)
    else:
        if not _num(time_) or time_ != -1:
            return None, ("bad_record", "완주하지 못한 기록의 time 은 -1 이어야 합니다.")
        time_ = -1.0
    distance = msg.get("distance")
    if not _num(distance) or not (-MAX_DISTANCE <= distance <= MAX_DISTANCE):
        return None, ("bad_record", f"distance 는 {-MAX_DISTANCE:g}~{MAX_DISTANCE:g} 의 수여야 합니다.")
    generation = msg.get("generation")
    if not _int_in(generation, 0, MAX_GENERATION):
        return None, ("bad_record", f"generation 은 0~{MAX_GENERATION} 의 정수여야 합니다.")
    recorded_at = msg.get("recorded_at")
    if not _num(recorded_at) or recorded_at < 0:
        return None, ("bad_record", "recorded_at 은 0 이상의 수여야 합니다.")
    name = msg.get("model_name")
    if not isinstance(name, str) or not (1 <= len(name) <= NAME_MAX) or not name.isprintable():
        return None, ("bad_record", f"model_name 은 출력 가능한 글자로 된 1~{NAME_MAX}자 문자열이어야 합니다.")
    return {"weather": weather, "seed": seed, "finished": finished, "time": time_, "distance": float(distance),
            "generation": generation, "recorded_at": float(recorded_at), "model_name": name}, None


def _quality(rec):
    """작을수록 좋은 기록."""
    return (0, rec["time"]) if rec["finished"] else (1, -rec["distance"])


def better(new, old):
    """기록 new 가 old 보다 **엄밀하게** 좋은가. old 가 없으면(None) 좋다. 같으면 먼저 저장된 old 를 남긴다."""
    return old is None or _quality(new) < _quality(old)


def _order(rec):
    return (*_quality(rec), rec["stored_at"], rec["user"])


def entry(rank, rec):
    """순위표 항목 (다른 사용자에게 보이는 것: 아이디, 모델 이름, 세대, 결과뿐이다). 못 넘었으면 time 은 -1."""
    return {"rank": rank, "user": rec["user"], "model_name": rec["model_name"], "generation": rec["generation"],
            "finished": rec["finished"], "time": rec["time"] if rec["finished"] else -1, "distance": rec["distance"],
            "recorded_at": rec["recorded_at"]}


class RecordStore:
    def __init__(self, path):
        self._lock = threading.Lock()
        old = os.umask(0o077)  # 만들어지는 순간부터 소유자만 읽도록
        try:
            self._db = sqlite3.connect(path, check_same_thread=False)
        finally:
            os.umask(old)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        with self._lock, self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS records ("
                " user_id TEXT NOT NULL, weather TEXT NOT NULL, seed INTEGER NOT NULL, finished INTEGER NOT NULL, time REAL NOT NULL,"
                " distance REAL NOT NULL, generation INTEGER NOT NULL, recorded_at REAL NOT NULL, model_name TEXT NOT NULL,"
                " stored_at REAL NOT NULL, PRIMARY KEY (user_id, weather))")
            rows = self._db.execute("SELECT user_id, weather, seed, finished, time, distance, generation, recorded_at, model_name, stored_at"
                                    " FROM records").fetchall()
        self._records = {}   # (사용자, 날씨) -> 기록
        for r in rows:
            self._records[(r[0], r[1])] = {"user": r[0], "weather": r[1], "seed": r[2], "finished": bool(r[3]), "time": r[4], "distance": r[5],
                                           "generation": r[6], "recorded_at": r[7], "model_name": r[8], "stored_at": r[9]}
        self._boards = {}    # 날씨 -> 순위순으로 정렬한 기록의 튜플. 통째로 바꿔 끼우므로 읽는 쪽은 잠금이 필요 없다
        for weather in {w for _, w in self._records}:
            self._rebuild(weather)

    def close(self):
        with self._lock:
            self._db.close()

    def _rebuild(self, weather):
        self._boards[weather] = tuple(sorted((r for (_, w), r in self._records.items() if w == weather), key=_order))

    def count(self):
        """저장된 기록 수 (모든 사용자의 모든 날씨)."""
        return len(self._records)

    # ---- 순위표 (디스크를 건드리지 않는다) ----

    def ranking(self, weather, user, limit=RANKING_LIMIT):
        """한 날씨의 순위표. 돌려주는 값: {"entries": 상위 limit 개(1등부터), "total": 그 날씨에 기록이 있는 사용자 수, "me": user 의 항목 또는 None}."""
        board = self._boards.get(weather, ())
        me = next((entry(i + 1, r) for i, r in enumerate(board) if r["user"] == user), None)
        return {"entries": [entry(i + 1, r) for i, r in enumerate(board[:limit])], "total": len(board), "me": me}

    # ---- 디스크 (스레드에서 부른다) ----

    def submit(self, user, record, stored_at):
        """user 의 기록(validate 를 통과한 것)을 올린다. 그 사용자의 그 날씨에 저장된 기록보다 엄밀하게 좋을 때만 바꾼다.
        돌려주는 값: {"improved": 바꿨는가, "rank": 저장된(바뀐 뒤의) 기록의 순위, "total": 그 날씨의 사용자 수, "best": 저장된 기록의 항목}."""
        weather = record["weather"]
        new = {**record, "user": user, "stored_at": stored_at}
        with self._lock:
            old = self._records.get((user, weather))
            improved = better(new, old)
            if improved:
                with self._db:
                    self._db.execute(
                        "INSERT OR REPLACE INTO records (user_id, weather, seed, finished, time, distance, generation, recorded_at, model_name, stored_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (user, weather, new["seed"], int(new["finished"]), new["time"], new["distance"], new["generation"],
                         new["recorded_at"], new["model_name"], stored_at))
                self._records[(user, weather)] = new  # 디스크에 쓴 뒤에 메모리를 바꾼다
                self._rebuild(weather)
            stored = new if improved else old
            board = self._boards[weather]
            rank = next(i + 1 for i, r in enumerate(board) if r["user"] == user)
            return {"improved": improved, "rank": rank, "total": len(board), "best": entry(rank, stored)}
