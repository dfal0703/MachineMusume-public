"""훈련 중인 판을 별도 창(뷰어)으로 넘기는 폴더. Qt 를 쓰지 않는다.

학습 프로그램(client/training 의 훈련장)이 **판이 끝날 때마다** 그 판의 리플레이와 결과 정보를 이 폴더에 쓰고(`LiveFeed.publish`),
뷰어(`python -m client.viewer --live 폴더`)가 폴더를 살피다가 새 판이 오면 처음부터 재생한다(`latest`).

폴더로 주고받는 이유: 학습 프로그램과 뷰어는 서로 다른 프로세스이고(화면 이벤트 루프가 학습 루프를 막으면 안 된다), 폴더는 연결 절차도 서로의
속도 맞추기도 필요 없다. 학습은 화면을 기다리지 않고, 화면은 가장 최근의 판을 본다(재생 중에 지나간 판은 건너뛴다).

    ep000012.mmrp   리플레이 (sim.replay 형식)
    ep000012.json   {"n": 12, "label": "화면에 보일 이름", "meta": RaceResult.to_dict() 와 같은 모양(config, seed, units, ranking)}

json 이 **나중에** 쓰이고(둘 다 임시 파일에 쓴 뒤 바꿔치기) 읽는 쪽은 json 이 있는 판만 본다. 그래서 쓰다 만 판을 읽는 일이 없다.
최근 KEEP 개만 남기고 지운다.
"""
import json
import os
import re
import tempfile

KEEP = 3
_JSON = re.compile(r"ep([0-9]{6})\.json")


def _atomic_write(path, data):
    folder = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _numbers(folder):
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted(int(m.group(1)) for m in (_JSON.fullmatch(n) for n in names) if m)


class LiveFeed:
    """쓰는 쪽. folder 를 생략하면 임시 폴더를 만든다(`cleanup()`으로 지운다)."""

    def __init__(self, folder=None):
        self._own = folder is None
        self.folder = os.path.abspath(folder) if folder else tempfile.mkdtemp(prefix="mm-live-")
        os.makedirs(self.folder, exist_ok=True)
        nums = _numbers(self.folder)
        self.n = nums[-1] if nums else 0

    def publish(self, replay_bytes, meta, label=""):
        """한 판을 내놓는다. 판 번호를 돌려준다."""
        self.n += 1
        base = os.path.join(self.folder, f"ep{self.n:06d}")
        _atomic_write(base + ".mmrp", bytes(replay_bytes))
        _atomic_write(base + ".json", json.dumps({"n": self.n, "label": str(label), "meta": meta}, ensure_ascii=False).encode("utf-8"))
        self._prune()
        return self.n

    def _prune(self):
        for old in _numbers(self.folder)[:-KEEP]:
            for ext in (".json", ".mmrp"):                      # json 을 먼저 지워서 읽는 쪽이 짝 없는 판을 보지 않게 한다
                try:
                    os.unlink(os.path.join(self.folder, f"ep{old:06d}{ext}"))
                except OSError:
                    pass

    def cleanup(self):
        """만든 임시 폴더를 지운다 (folder 를 직접 준 경우에는 지우지 않는다)."""
        if self._own:
            import shutil
            shutil.rmtree(self.folder, ignore_errors=True)


def latest(folder, after=0):
    """읽는 쪽. 판 번호가 after 보다 큰 가장 최근의 온전한 판 (번호, 리플레이 바이트, meta, label). 없으면 None. 읽을 수 없는 판은 건너뛴다."""
    for n in reversed(_numbers(folder)):
        if n <= after:
            return None
        base = os.path.join(folder, f"ep{n:06d}")
        try:
            with open(base + ".json", "r", encoding="utf-8") as f:
                doc = json.load(f)
            with open(base + ".mmrp", "rb") as f:
                blob = f.read()
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict) or not isinstance(doc.get("meta"), dict) or not blob:
            continue
        return n, blob, doc["meta"], str(doc.get("label", ""))
    return None
