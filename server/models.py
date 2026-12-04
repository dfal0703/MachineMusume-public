"""대표 모델 저장소 (sqlite3). 사용자마다 **칸 1~3** 에 하나씩, 같은 칸에 다시 올리면 그 칸만 덮어쓴다
(사용자 결정: 기획 원문의 "유저당 단 하나"에서 "최대 3개"로 바뀌었다. sim.rules.MAX_REPRESENTATIVE_MODELS 와 같다).

번들(zip 바이트)을 DB 의 BLOB 으로 저장한다. 파일로 두지 않는 이유: 덮어쓰기가 한 트랜잭션으로 원자적이고, 아이디를 파일 이름으로 쓰지
않아 경로 조작 문제가 없다. 서버는 번들을 **열지 않는다**(검증과 실행은 워커가 한다). 보관과 전달만 한다.

메타 정보(이름, 크기, 해시, 차원)와 전체 용량은 메모리에 캐시해서 has()/info()/slots()/total_bytes() 는 디스크를 건드리지 않는다.
이벤트 루프에서 불러도 된다. put/get_blob/read_chunk/delete 는 디스크를 건드리므로 스레드에서 부른다(스레드 안전).
"""
import hashlib
import os
import sqlite3
import threading

SLOTS = (1, 2, 3)


def check_slot(slot):
    if type(slot) is not int or slot not in SLOTS:
        raise ValueError(f"대표 모델 칸은 {SLOTS} 중 하나여야 한다 (받은 값: {slot!r})")
    return slot


class ModelStore:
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
                "CREATE TABLE IF NOT EXISTS models ("
                " user_id TEXT NOT NULL, slot INTEGER NOT NULL, blob BLOB NOT NULL, name TEXT NOT NULL, sha256 TEXT NOT NULL,"
                " size INTEGER NOT NULL, obs_dim INTEGER NOT NULL, act_dim INTEGER NOT NULL,"
                " max_fuel INTEGER NOT NULL, generation INTEGER NOT NULL, fingerprint TEXT NOT NULL, uploaded_at REAL NOT NULL,"
                " PRIMARY KEY (user_id, slot))")
            rows = self._db.execute("SELECT user_id, slot, name, sha256, size, obs_dim, act_dim, max_fuel, generation, fingerprint, uploaded_at"
                                    " FROM models").fetchall()
        self._cache = {(r[0], r[1]): self._info(*r[2:]) for r in rows}
        self._total = sum(info["size"] for info in self._cache.values())

    @staticmethod
    def _info(name, sha256, size, obs_dim, act_dim, max_fuel, generation, fingerprint, uploaded_at):
        return {"name": name, "sha256": sha256, "size": size, "obs_dim": obs_dim, "act_dim": act_dim,
                "max_fuel_per_step": max_fuel, "generation": generation, "fingerprint": fingerprint, "uploaded_at": uploaded_at}

    def close(self):
        with self._lock:
            self._db.close()

    # ---- 메모리 캐시 (디스크를 건드리지 않는다) ----

    def has(self, user_id, slot):
        return (user_id, slot) in self._cache

    def info(self, user_id, slot):
        """그 칸의 메타 정보 dict 의 복사본, 없으면 None."""
        info = self._cache.get((user_id, slot))
        return dict(info) if info is not None else None

    def slots(self, user_id):
        """그 사용자가 모델을 올려 둔 칸 번호들 (오름차순)."""
        return [s for s in SLOTS if (user_id, s) in self._cache]

    def infos(self, user_id):
        """그 사용자의 모든 칸의 메타 정보 (칸 번호가 들어 있다, 오름차순)."""
        return [{"slot": s, **self._cache[(user_id, s)]} for s in self.slots(user_id)]

    def count(self):
        """저장된 모델 수 (모든 사용자의 모든 칸)."""
        return len(self._cache)

    def total_bytes(self):
        """저장된 번들의 바이트 합."""
        return self._total

    # ---- 디스크 (스레드에서 부른다) ----

    def put(self, user_id, slot, blob, report, now):
        """그 칸의 대표 모델로 저장한다(있으면 그 칸만 덮어쓴다). report 는 워커의 검증 결과(name, obs_dim, act_dim, max_fuel_per_step,
        fingerprint(같은 모델인지 가르는 지문, 16진수), generation(번들에 적힌 세대 표시, 없으면 0)).
        sha256 은 번들 바이트 전체의 해시고 fingerprint 는 세대와 이름을 뺀 모델의 지문이다(세대가 오르면 sha256 은 달라지고 fingerprint 는 같다).
        돌려주는 값: 덮어썼으면 True."""
        check_slot(slot)
        blob = bytes(blob)
        info = self._info(report["name"], hashlib.sha256(blob).hexdigest(), len(blob), report["obs_dim"],
                          report["act_dim"], report["max_fuel_per_step"], report.get("generation", 0), report["fingerprint"], now)
        with self._lock:
            replaced = self._db.execute("SELECT 1 FROM models WHERE user_id = ? AND slot = ?", (user_id, slot)).fetchone() is not None
            with self._db:
                self._db.execute(
                    "INSERT OR REPLACE INTO models (user_id, slot, blob, name, sha256, size, obs_dim, act_dim, max_fuel, generation,"
                    " fingerprint, uploaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (user_id, slot, blob, info["name"], info["sha256"], info["size"], info["obs_dim"], info["act_dim"],
                     info["max_fuel_per_step"], info["generation"], info["fingerprint"], info["uploaded_at"]))
            old = self._cache.get((user_id, slot))
            self._cache[(user_id, slot)] = info  # 디스크에 쓴 뒤에 캐시를 바꾼다
            self._total += info["size"] - (old["size"] if old else 0)
        return replaced

    def get_blob(self, user_id, slot):
        with self._lock:
            row = self._db.execute("SELECT blob FROM models WHERE user_id = ? AND slot = ?", (user_id, slot)).fetchone()
        return bytes(row[0]) if row else None

    def read_chunk(self, user_id, slot, offset, length):
        """그 칸 번들의 [offset, offset+length) 구간을 읽는다. 블롭을 통째로 읽지 않는다(16MiB 모델을 32KiB 씩 512번 받아도 가볍다).
        돌려주는 값: (번들 전체 크기, 번들 전체의 sha256, 바이트), 칸이 비었으면 None. offset 이 크기 이상이면 바이트는 b"" 다.
        크기, 해시, 바이트는 한 번의 잠금 안에서 읽어서 같은 번들의 것이다(그 사이에 덮어쓰는 일이 없다)."""
        check_slot(slot)
        with self._lock:
            row = self._db.execute("SELECT rowid, size, sha256 FROM models WHERE user_id = ? AND slot = ?", (user_id, slot)).fetchone()
            if row is None:
                return None
            rowid, size, digest = row
            if offset >= size or offset < 0 or length <= 0:
                return size, digest, b""
            if hasattr(self._db, "blobopen"):  # 파이썬 3.11 부터
                with self._db.blobopen("models", "blob", rowid, readonly=True) as blob:
                    blob.seek(offset)
                    data = blob.read(length)
            else:
                data = self._db.execute("SELECT substr(blob, ?, ?) FROM models WHERE rowid = ?", (offset + 1, length, rowid)).fetchone()[0]
        return size, digest, bytes(data)

    def delete(self, user_id, slot):
        """지웠으면 True, 원래 없었으면 False."""
        with self._lock:
            with self._db:
                cur = self._db.execute("DELETE FROM models WHERE user_id = ? AND slot = ?", (user_id, slot))
            old = self._cache.pop((user_id, slot), None)
            if old:
                self._total -= old["size"]
        return cur.rowcount > 0
