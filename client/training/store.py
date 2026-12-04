"""로컬 모델 저장소: 내 모델들, 세대, 대표 모델 3칸, 훈련 데이터. Qt 를 쓰지 않는다.

훈련장은 각자 PC 에서 돌고(사용자 결정), 훈련 데이터와 모델은 **로컬에 저장**했다가 **대표 모델로 등록할 때 한 번에 서버에 올린다.**
이 저장소가 그 "로컬"이다. 서버로 올리는 통신은 여기 없다(서버의 2단계). 올리기 전의 검사와 묶음(`prepare_uploads`)까지 맡는다.

폴더 구조 (기본 위치: 사용자 설정 폴더의 `models/`, client/net/settings.py 의 config_dir):

    models/
      slots.json                  {"1": "m3", "2": null, "3": "m1"}      대표 모델 칸 1~3 에 둔 로컬 모델
      m1/
        meta.json                 {"id", "name", "generation", "created", "updated"}
        bundle.mmb                모델 번들 (없을 수 있다: 아직 학습 중이라 포장하지 않은 모델)
        episodes/g000012.npz      세대 12 가 된 판의 훈련 데이터 (관측, 행동, 이동 거리)
        records.json              {"clear": {기록}, "rain": {기록}}  날씨마다의 최고 기록 (훈련 랭킹, records.py). 없을 수 있다

- **세대**는 `meta.json` 이 기준이고, 번들의 `manifest.generation`에도 같이 적는다(서버에 올라가는 것이 번들이라서).
  둘이 어긋나면(저장 도중에 꺼진 경우) 큰 쪽을 따른다. 세대는 줄지 않는다.
- 모든 파일은 임시 파일에 쓴 뒤 바꿔치기해서 쓰다가 끊겨도 옛 파일이 남는다. 상태를 메모리에 들고 있지 않고 매번 디스크에서 읽으므로
  학습 프로그램과 화면이 서로 다른 프로세스여도 어긋나지 않는다.
- 훈련 데이터 파일은 numpy `.npz` 이고 pickle 을 쓰지 않는다(읽다가 코드가 실행되지 않는다).
"""
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass

import numpy as np

from sdk import bundle as _bundle
from sdk import runner as _runner
from sim import ACT_DIM, INTERFACE_VERSION, OBS_DIM
from sim import rules as _rules

from client.net.settings import config_dir

from . import records as _records

MAX_MODELS = 100                # 한 저장소에 둘 수 있는 모델 수 (디스크가 끝없이 늘지 않게)
MAX_NAME_CHARS = 64
DEFAULT_KEEP_EPISODES = 200     # 모델마다 남기는 훈련 데이터 판 수 (오래된 것부터 지운다)
_ID = re.compile(r"m[1-9][0-9]{0,5}")
_EPISODE_FILE = re.compile(r"g([0-9]{6,})\.npz")


class StoreError(Exception):
    """저장소가 할 수 없는 일. code 는 짧은 영문 식별자, message 는 사용자에게 보여 줄 한국어 설명이다."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def default_root():
    return os.path.join(config_dir(), "models")


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    generation: int
    has_bundle: bool
    created: float
    updated: float


@dataclass(frozen=True)
class EpisodeInfo:
    generation: int             # 이 판으로 모델이 된 세대
    path: str
    size: int                   # 바이트
    meta: dict


@dataclass(frozen=True)
class Episode:
    generation: int
    obs: np.ndarray             # (T, OBS_DIM) float32: 각 스텝에서 행동을 고르기 전의 관측
    act: np.ndarray             # (T, ACT_DIM) float32: 그 스텝에 적용한 행동 ([-1, 1]로 잘리고 NaN 은 0)
    distance: np.ndarray        # (T,) float32: 그 스텝을 마친 뒤 앞으로 간 거리 (m)
    meta: dict


@dataclass(frozen=True)
class Upload:
    """서버에 올릴 준비가 끝난 대표 모델 하나."""
    slot: int
    model_id: str
    name: str
    generation: int
    bundle: bytes
    fuel_per_step: int          # 업로드 시험에서 잰 스텝당 최대 연산량 (등록 기준 1,000,000 이하)
    warnings: tuple = ()


@dataclass(frozen=True)
class UploadProblem:
    slot: int
    model_id: str
    code: str
    message: str


@dataclass(frozen=True)
class UploadPlan:
    """대표 모델 칸 전체를 한 번에 올리기 위한 검사 결과. problems 가 비어 있어야 올릴 수 있다."""
    uploads: tuple = ()
    problems: tuple = ()
    empty_slots: tuple = ()     # 비어 있는 칸 (문제가 아니다: 칸을 모두 채울 필요는 없다)

    @property
    def ok(self):
        return not self.problems


def _now():
    return time.time()


def _atomic_write(path, data):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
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


def _check_name(name):
    if not isinstance(name, str):
        raise StoreError("bad_name", "모델 이름은 문자열이어야 한다")
    name = name.strip()
    if not (1 <= len(name) <= MAX_NAME_CHARS) or not name.isprintable():
        raise StoreError("bad_name", f"모델 이름은 1~{MAX_NAME_CHARS}자의 출력 가능한 문자여야 한다")
    return name


def _read_bundle(blob):
    if not isinstance(blob, (bytes, bytearray)):
        raise StoreError("bad_bundle", "모델 번들은 바이트여야 한다")
    try:
        return _bundle.read_bundle(bytes(blob))
    except _bundle.BundleError as e:
        raise StoreError("bad_bundle", e.message) from None


class ModelStore:
    def __init__(self, root=None):
        self.root = os.path.abspath(root or default_root())

    # ---------- 경로 ----------

    def _dir(self, model_id):
        if not isinstance(model_id, str) or not _ID.fullmatch(model_id):
            raise StoreError("no_such_model", f"모델 번호가 올바르지 않다: {model_id!r}")
        return os.path.join(self.root, model_id)

    def path(self, model_id):
        """모델 폴더 경로 (읽기용. 직접 고치지 않는다)."""
        return self._dir(model_id)

    def _bundle_path(self, model_id):
        return os.path.join(self._dir(model_id), "bundle.mmb")

    def _episodes_dir(self, model_id):
        return os.path.join(self._dir(model_id), "episodes")

    # ---------- 모델 ----------

    def _read_meta(self, model_id):
        folder = self._dir(model_id)
        try:
            with open(os.path.join(folder, "meta.json"), "r", encoding="utf-8") as f:
                m = json.load(f)
        except FileNotFoundError:
            raise StoreError("no_such_model", f"그런 모델이 없다: {model_id}") from None
        except (OSError, ValueError):
            raise StoreError("corrupt_model", f"{model_id} 의 meta.json 을 읽을 수 없다") from None
        try:
            assert m["id"] == model_id and isinstance(m["name"], str)
            gen = m["generation"]
            assert isinstance(gen, int) and not isinstance(gen, bool) and 0 <= gen <= _bundle.MAX_GENERATION
            created, updated = float(m["created"]), float(m["updated"])
        except (AssertionError, KeyError, TypeError, ValueError):
            raise StoreError("corrupt_model", f"{model_id} 의 meta.json 형식이 올바르지 않다") from None
        return m["name"], gen, created, updated

    def _model(self, model_id):
        name, gen, created, updated = self._read_meta(model_id)
        return Model(model_id, name, gen, os.path.isfile(self._bundle_path(model_id)), created, updated)

    def _write_meta(self, model_id, name, generation, created, updated):
        meta = {"id": model_id, "name": name, "generation": generation, "created": created, "updated": updated}
        _atomic_write(os.path.join(self._dir(model_id), "meta.json"), (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def _ids(self):
        try:
            names = os.listdir(self.root)
        except FileNotFoundError:
            return []
        ids = [n for n in names if _ID.fullmatch(n) and os.path.isdir(os.path.join(self.root, n))]
        return sorted(ids, key=lambda s: int(s[1:]))

    def models(self):
        """저장된 모델들 (번호순). 읽을 수 없는 모델은 건너뛴다."""
        out = []
        for model_id in self._ids():
            try:
                out.append(self._model(model_id))
            except StoreError:
                continue
        return out

    def get(self, model_id):
        return self._model(model_id)

    def create(self, name, bundle=None):
        """새 모델을 만든다. bundle 을 주면 그 번들을 현재 모델로 둔다(세대는 번들에 적힌 값). 없으면 번들 없는 모델이다
        (학습 프로그램이 나중에 `save_bundle` 로 포장해 넣는다)."""
        name = _check_name(name)
        generation = 0
        if bundle is not None:
            generation = _bundle.generation_of(_read_bundle(bundle).manifest)
        os.makedirs(self.root, exist_ok=True)
        ids = self._ids()
        if len(ids) >= MAX_MODELS:
            raise StoreError("too_many_models", f"모델은 {MAX_MODELS}개까지 둘 수 있다. 안 쓰는 모델을 지워 주세요")
        n = int(ids[-1][1:]) + 1 if ids else 1
        while True:
            model_id = f"m{n}"
            try:
                os.mkdir(os.path.join(self.root, model_id))       # 폴더를 만드는 것이 번호를 차지하는 것이다 (다른 프로세스와 겹치지 않게)
                break
            except FileExistsError:
                n += 1
        try:
            if bundle is not None:
                _atomic_write(self._bundle_path(model_id), bytes(bundle))
            now = _now()
            self._write_meta(model_id, name, generation, now, now)
        except BaseException:
            shutil.rmtree(os.path.join(self.root, model_id), ignore_errors=True)
            raise
        return self._model(model_id)

    def import_bundle(self, blob, name=None):
        """번들 바이트로 새 모델을 만든다. 이름을 생략하면 번들 안의 이름을 쓴다."""
        b = _read_bundle(blob)
        return self.create(name if name is not None else b.manifest["name"], bundle=blob)

    def rename(self, model_id, new_name):
        name, gen, created, _ = self._read_meta(model_id)
        self._write_meta(model_id, _check_name(new_name), gen, created, _now())
        return self._model(model_id)

    def delete(self, model_id):
        """모델과 그 훈련 데이터를 지운다 (되돌릴 수 없다). 대표 모델 칸에 있었으면 칸도 비운다."""
        folder = self._dir(model_id)
        self._read_meta(model_id)                           # 없으면 no_such_model
        slots = self._read_slots()
        for s, mid in list(slots.items()):
            if mid == model_id:
                slots[s] = None
        self._write_slots(slots)
        shutil.rmtree(folder)

    def bundle(self, model_id):
        """모델의 현재 번들 바이트. 번들이 없으면 StoreError("no_bundle")."""
        self._read_meta(model_id)
        try:
            with open(self._bundle_path(model_id), "rb") as f:
                return f.read(_bundle.MAX_BUNDLE_BYTES + 1)
        except FileNotFoundError:
            raise StoreError("no_bundle", f"{model_id} 는 아직 번들이 없다 (학습 프로그램이 save_bundle 로 넣어야 한다)") from None

    def _bundle_generation(self, model_id):
        """현재 번들에 적힌 세대 (번들이 없으면 0)."""
        try:
            return _bundle.generation_of(_read_bundle(self.bundle(model_id)).manifest)
        except StoreError as e:
            if e.code == "no_bundle":
                return 0
            raise

    def save_bundle(self, model_id, blob):
        """학습한 모델(번들)을 이 모델의 현재 번들로 저장한다. 이전 번들은 덮어쓴다.

        세대는 줄지 않는다: 번들에 적힌 세대가 저장소의 세대보다 작으면 저장소의 세대로 올려서 저장하고,
        더 크면 그 값을 따른다(저장소의 세대도 그만큼 오른다).
        """
        name, gen, created, _ = self._read_meta(model_id)
        b = _read_bundle(blob)
        mgen = _bundle.generation_of(b.manifest)
        data = bytes(blob)
        if mgen < gen:
            data = _bundle.bump_generation(data, by=gen - mgen)
        new_gen = max(gen, mgen)
        _atomic_write(self._bundle_path(model_id), data)
        self._write_meta(model_id, name, new_gen, created, _now())
        return self._model(model_id)

    def bump_generation(self, model_id, by=1):
        """세대를 by 만큼 올린다 (훈련장에서 한 판을 거칠 때마다 1). 번들이 있으면 번들의 세대도 올린다(모델 본체는 그대로)."""
        if isinstance(by, bool) or not isinstance(by, int) or by < 0:
            raise StoreError("bad_generation", f"올리는 세대는 0 이상의 정수여야 한다 (받은 값: {by!r})")
        name, gen, created, _ = self._read_meta(model_id)
        bgen = self._bundle_generation(model_id)
        new_gen = max(gen, bgen) + by
        if new_gen > _bundle.MAX_GENERATION:
            raise StoreError("bad_generation", f"세대가 상한({_bundle.MAX_GENERATION})을 넘는다")
        if os.path.isfile(self._bundle_path(model_id)):
            data = _bundle.bump_generation(self.bundle(model_id), by=new_gen - bgen)
            _atomic_write(self._bundle_path(model_id), data)       # 번들을 먼저, 그다음 meta (중간에 꺼져도 큰 쪽을 따른다)
        self._write_meta(model_id, name, new_gen, created, _now())
        return self._model(model_id)

    # ---------- 대표 모델 칸 ----------

    def _read_slots(self):
        slots = {s: None for s in range(1, _rules.MAX_REPRESENTATIVE_MODELS + 1)}
        try:
            with open(os.path.join(self.root, "slots.json"), "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (FileNotFoundError, ValueError, OSError):
            return slots
        if isinstance(raw, dict):
            for s in slots:
                mid = raw.get(str(s))
                if isinstance(mid, str) and _ID.fullmatch(mid):
                    slots[s] = mid
        return slots

    def _write_slots(self, slots):
        _atomic_write(os.path.join(self.root, "slots.json"),
                      (json.dumps({str(s): m for s, m in slots.items()}, indent=2) + "\n").encode("utf-8"))

    def slots(self):
        """대표 모델 칸 1~3: {1: Model 또는 None, ...}. 지워졌거나 읽을 수 없는 모델이 적혀 있으면 빈 칸으로 본다."""
        out = {}
        for s, mid in self._read_slots().items():
            try:
                out[s] = self._model(mid) if mid else None
            except StoreError:
                out[s] = None
        return out

    def slots_of(self, model_id):
        """모델이 놓인 대표 모델 칸 번호들 (작은 수부터). 같은 모델을 여러 칸에 둘 수 있다. 없으면 빈 목록."""
        return [s for s, mid in self._read_slots().items() if mid == model_id]

    def slot_of(self, model_id):
        """모델이 놓인 대표 모델 칸 중 가장 작은 번호. 없으면 None. (여러 칸이면 `slots_of`)"""
        found = self.slots_of(model_id)
        return found[0] if found else None

    def assign_slot(self, slot, model_id):
        """모델을 대표 모델 칸에 둔다. 그 칸에 있던 모델은 빠진다(덮어쓰기). **같은 모델을 여러 칸에 둘 수 있다**(사설방에서 같은 모델을
        여러 번 내려면 서로 다른 칸에 둔다. 사용자 결정 2026-11-17). 서버에 올리는 것은 아니다."""
        try:
            _rules.check_slot(slot)
        except _rules.RulesError as e:
            raise StoreError(e.code, e.message) from None
        self._read_meta(model_id)
        slots = self._read_slots()
        slots[slot] = model_id
        os.makedirs(self.root, exist_ok=True)
        self._write_slots(slots)

    def clear_slot(self, slot):
        try:
            _rules.check_slot(slot)
        except _rules.RulesError as e:
            raise StoreError(e.code, e.message) from None
        slots = self._read_slots()
        slots[slot] = None
        os.makedirs(self.root, exist_ok=True)
        self._write_slots(slots)

    def prepare_uploads(self):
        """대표 모델 칸에 둔 모델 전부를 서버에 올릴 수 있는지 검사하고, 올릴 것을 묶어서 돌려준다 (**서버로 보내지는 않는다**).

        칸마다 확인한다: 번들이 있는가, 읽히는가, 인터페이스(버전과 관측·행동 길이)가 경기와 같은가, 샌드박스에서 실제로 돌아가는가,
        **스텝당 연산량이 등록 기준(sdk.runner.UPLOAD_MAX_FUEL_PER_STEP, 1,000,000) 이하인가**. (내용이 같은 모델이 여러 칸에 있어도 문제가 아니다:
        사설방은 같은 모델을 여러 번 낼 수 있다.) 하나라도 문제가 있으면 `plan.ok` 가 거짓이고 문제마다 칸 번호와 이유가 있다. 비어 있는 칸은 문제가 아니다.
        """
        uploads, problems, empty = [], [], []
        for slot, model in self.slots().items():
            if model is None:
                empty.append(slot)
                continue

            def problem(code, message):
                problems.append(UploadProblem(slot, model.id, code, f"{slot}번 칸 '{model.name}': {message}"))

            try:
                blob = self.bundle(model.id)
            except StoreError as e:
                problem(e.code, e.message)
                continue
            try:
                manifest = _bundle.read_bundle(blob).manifest
                if manifest["interface"] != INTERFACE_VERSION or manifest["obs_dim"] != OBS_DIM or manifest["act_dim"] != ACT_DIM:
                    problem("bad_interface", f"이 게임의 모델이 아니다 (interface {manifest['interface']}, 관측 {manifest['obs_dim']}, 행동 {manifest['act_dim']}. "
                                             f"필요한 것: interface {INTERFACE_VERSION}, 관측 {OBS_DIM}, 행동 {ACT_DIM})")
                    continue
                report = _runner.trial_run(_runner.load(blob))
                _runner.check_upload(report)
            except _bundle.BundleError as e:
                problem(e.code, e.message)
                continue
            except _runner.PolicyError as e:
                problem(e.code, e.message)
                continue
            warnings = []
            if report.violations:
                warnings.append(f"무작위 관측 {report.steps}스텝 중 {report.violations}번 행동에 NaN/무한대가 나왔다 (경기에서는 0으로 바뀌고 위반으로 기록된다)")
            uploads.append(Upload(slot=slot, model_id=model.id, name=model.name, generation=model.generation, bundle=blob,
                                  fuel_per_step=report.max_fuel_per_step, warnings=tuple(warnings)))
        return UploadPlan(uploads=tuple(uploads), problems=tuple(problems), empty_slots=tuple(empty))

    # ---------- 훈련 랭킹의 기록 (records.py) ----------

    def _records_path(self, model_id):
        return os.path.join(self._dir(model_id), "records.json")

    def records(self, model_id):
        """모델의 최고 기록들 {날씨: 기록}. 없으면 {}. 읽을 수 없거나 형식이 틀린 항목은 건너뛴다(저장 파일을 사람이 고쳐도 죽지 않는다)."""
        self._read_meta(model_id)                           # 없으면 no_such_model
        try:
            with open(self._records_path(model_id), "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        out = {}
        for weather, raw in data.items():
            rec = _records.clean(raw)
            if rec is not None and rec["weather"] == weather:
                out[weather] = rec
        return out

    def update_record(self, model_id, record):
        """기록이 이 모델의 그 날씨 기록보다 **엄밀하게** 좋으면 바꾸고 True, 아니면 False (훈련장이 판마다 부른다).
        기록의 모양이 올바르지 않으면 StoreError("bad_record")."""
        rec = _records.clean(record)
        if rec is None:
            raise StoreError("bad_record", f"기록의 모양이 올바르지 않다: {record!r}")
        current = self.records(model_id)
        if not _records.better(rec, current.get(rec["weather"])):
            return False
        current[rec["weather"]] = rec
        _atomic_write(self._records_path(model_id), (json.dumps(current, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        return True

    def best_records(self):
        """모든 모델을 통틀어 날씨마다 가장 좋은 기록 {날씨: (모델, 기록)}. 같으면 번호가 앞선 모델."""
        best = {}
        for model in self.models():
            for weather, rec in self.records(model.id).items():
                if weather not in best or _records.better(rec, best[weather][1]):
                    best[weather] = (model, rec)
        return best

    # ---------- 훈련 데이터 ----------

    def record_episode(self, model_id, generation, obs, act, distance, meta=None):
        """한 판의 훈련 데이터를 저장한다 (훈련장이 부른다). 세대가 같은 파일이 있으면 덮어쓴다. 경로를 돌려준다."""
        self._read_meta(model_id)
        obs, act, distance = np.asarray(obs, np.float32), np.asarray(act, np.float32), np.asarray(distance, np.float32)
        if obs.ndim != 2 or obs.shape[1] != OBS_DIM or act.shape != (obs.shape[0], ACT_DIM) or distance.shape != (obs.shape[0],):
            raise StoreError("bad_episode", f"훈련 데이터의 모양이 올바르지 않다 (관측 {obs.shape}, 행동 {act.shape}, 거리 {distance.shape})")
        folder = self._episodes_dir(model_id)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"g{int(generation):06d}.npz")
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-", suffix=".npz")
        os.close(fd)
        try:
            meta = dict(meta or {}, generation=int(generation), steps=int(obs.shape[0]))
            np.savez_compressed(tmp, obs=obs, act=act, distance=distance, meta=np.array(json.dumps(meta, ensure_ascii=False)))
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return path

    def _episode_files(self, model_id):
        folder = self._episodes_dir(model_id)
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            return []
        found = []
        for n in names:
            m = _EPISODE_FILE.fullmatch(n)
            if m:
                found.append((int(m.group(1)), os.path.join(folder, n)))
        return sorted(found)

    @staticmethod
    def _read_meta_of_episode(path):
        with np.load(path, allow_pickle=False) as z:
            return json.loads(str(z["meta"]))

    def episodes(self, model_id):
        """저장된 훈련 데이터 목록 (세대순). 읽을 수 없는 파일은 건너뛴다."""
        self._read_meta(model_id)
        out = []
        for gen, path in self._episode_files(model_id):
            try:
                out.append(EpisodeInfo(gen, path, os.path.getsize(path), self._read_meta_of_episode(path)))
            except (OSError, ValueError, KeyError):
                continue
        return out

    def load_episode(self, model_id, generation):
        """세대 generation 이 된 판의 훈련 데이터를 읽는다."""
        self._read_meta(model_id)
        path = os.path.join(self._episodes_dir(model_id), f"g{int(generation):06d}.npz")
        try:
            with np.load(path, allow_pickle=False) as z:
                return Episode(int(generation), z["obs"], z["act"], z["distance"], json.loads(str(z["meta"])))
        except FileNotFoundError:
            raise StoreError("no_such_episode", f"{model_id} 의 세대 {generation} 훈련 데이터가 없다") from None
        except (OSError, ValueError, KeyError):
            raise StoreError("corrupt_episode", f"{model_id} 의 세대 {generation} 훈련 데이터를 읽을 수 없다") from None

    def prune_episodes(self, model_id, keep):
        """훈련 데이터를 가장 최근 keep 개만 남기고 지운다. 지운 개수를 돌려준다."""
        self._read_meta(model_id)
        if isinstance(keep, bool) or not isinstance(keep, int) or keep < 0:
            raise StoreError("bad_keep", "남길 개수는 0 이상의 정수여야 한다")
        files = self._episode_files(model_id)
        extra = files[:-keep] if keep else files
        for _, path in extra:
            try:
                os.unlink(path)
            except OSError:
                pass
        return len(extra)

    def episodes_size(self, model_id):
        """훈련 데이터가 차지하는 바이트 수."""
        self._read_meta(model_id)
        total = 0
        for _, path in self._episode_files(model_id):
            try:
                total += os.path.getsize(path)
            except OSError:
                pass
        return total
