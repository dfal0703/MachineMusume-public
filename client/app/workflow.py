"""로컬 모델 저장소(client/training)와 서버의 로비(client/net/lobby.py)를 잇는다. Qt 를 쓰지 않는다.

화면이 "내 모델" 탭에서 보여 줄 것과 하는 일을 정한다.
- **칸의 상태**: 칸 1~3마다 내 PC의 모델(로컬)과 서버의 대표 모델을 나란히 놓고 같은지 본다 (모델 지문 `sim.rules.model_fingerprint` 와 세대).
- **서버에 등록**: 칸에 둔 모델 중 서버와 다른 것만 올린다 (같은 것을 또 올리지 않는다). 올리기 전에 로컬에서 서버와 같은 검사를 하고
  (`ModelStore.prepare_uploads`: 인터페이스, 샌드박스 실행, 등록 기준 스텝당 연산량 1,000,000), **하나라도 문제가 있으면 아무것도 올리지 않는다**
  (고치기 쉽게 문제를 모두 알려 준다). 서버는 칸마다 따로 성공하거나 실패한다.
- 서버에 모델이 없는 칸의 로컬 모델은 "올리기 전", 로컬에는 없고 서버에만 있는 칸은 "서버에만 있음"이다.
- **훈련 랭킹**: 내 모델들의 훈련장 최고 기록(`client.training.records`)을 날씨마다 보여 주고, 날씨마다 가장 좋은 기록을 서버에 올린다(사용자가 눌렀을 때만).
  서버가 그 기록을 다시 달려 확인하지는 않는다(자기 보고). 순위표는 로비가 받는다(`Lobby.refresh_ranking`).
- **서버에서 불러오기**: 서버에 올린 내 대표 모델을 이 PC의 새 모델로 받는다(다른 PC에서 이어 작업하거나 지운 모델을 되찾을 때). 같은 모델(지문)이 이미
  이 PC에 있으면 새로 만들지 않고, 그 칸이 이 PC에서 비어 있을 때만 칸에 둔다(다른 모델이 놓인 칸은 건드리지 않는다).

numpy, sdk, sim 이 필요하다(로컬 저장소가 쓴다).
"""
import os

from sdk import bundle as _bundle
from sim import rules

from client.training import records as _records
from client.training.store import ModelStore, StoreError

MODEL_SUFFIX = ".mmb"

SYNCED, TO_UPLOAD, DIFFERENT, GENERATION, NO_BUNDLE, SERVER_ONLY, EMPTY = (
    "synced", "to_upload", "different", "generation", "no_bundle", "server_only", "empty")

_LABELS = {
    SYNCED: "서버에 올라가 있음",
    TO_UPLOAD: "서버에 없음 (올리기 전)",
    DIFFERENT: "서버의 모델과 다름 (올리면 덮어씁니다)",
    GENERATION: "내용은 같고 세대만 다름 (올리면 세대 표시가 갱신됩니다)",
    NO_BUNDLE: "번들이 없어서 올릴 수 없음 (학습 프로그램이 저장해야 합니다)",
    SERVER_ONLY: "서버에만 있음 (이 PC의 칸은 비어 있음)",
    EMPTY: "비어 있음",
}
UPLOADABLE = (TO_UPLOAD, DIFFERENT, GENERATION)


class Workflow:
    def __init__(self, session, store=None):
        self.session = session
        self.store = store if store is not None else ModelStore()
        self._fp_cache = {}                 # (모델 번호, 번들 파일 크기, 수정 시각) -> 지문
        self.session.lobby.fetch_sink = self._store_fetched      # 서버에서 받은 모델을 저장소에 넣는 쪽

    @property
    def lobby(self):
        return self.session.lobby

    # ---------- 이 PC의 모델 ----------

    def local_models(self):
        """이 PC의 모델들 (번호순). 화면용 dict 목록."""
        placed = {}
        for s, m in self.store.slots().items():
            if m:
                placed.setdefault(m.id, []).append(s)
        return [{"id": m.id, "name": m.name, "generation": m.generation, "hasBundle": m.has_bundle, "slot": min(placed.get(m.id, [0])),
                 "slots": placed.get(m.id, []), "episodes": len(self.store.episodes(m.id))} for m in self.store.models()]

    def import_model_files(self, paths):
        """끌어다 놓거나 고른 파일들을 새 모델로 가져온다. 파일마다 하나씩 시도해서 (성공한 모델들, 실패 안내들)을 돌려준다.

        번들 파일(`.mmb`)만 받는다. 폴더나 다른 파일, 읽을 수 없는 파일, 번들 검사에 걸린 파일은 한 줄 이유로 알린다(나머지는 계속한다).
        모델의 이름은 번들 안의 이름이다(`ModelStore.import_bundle`)."""
        done, problems = [], []
        for path in paths:
            name = os.path.basename(str(path).rstrip("\\/")) or str(path)
            if os.path.isdir(path):
                problems.append(f"{name}: 폴더입니다. 모델 파일(.mmb)을 놓아 주세요")
                continue
            if not str(path).lower().endswith(MODEL_SUFFIX):
                problems.append(f"{name}: 모델 파일(.mmb)이 아닙니다")
                continue
            try:
                with open(path, "rb") as f:
                    blob = f.read(_bundle.MAX_BUNDLE_BYTES + 1)
            except OSError as e:
                problems.append(f"{name}: 파일을 읽을 수 없습니다 ({e.strerror or e})")
                continue
            if len(blob) > _bundle.MAX_BUNDLE_BYTES:
                problems.append(f"{name}: 파일이 너무 큽니다 ({_bundle.MAX_BUNDLE_BYTES // (1024 * 1024)}MiB까지)")
                continue
            try:
                done.append(self.store.import_bundle(blob))
            except StoreError as e:
                problems.append(f"{name}: {e.message}")
            except OSError as e:
                problems.append(f"{name}: 모델 저장소에 쓸 수 없습니다 ({e.strerror or e})")
        return done, problems

    # ---------- 훈련장 ----------

    def training_argv(self, options, bots, weathers, limits, extra=()):
        """훈련장 탭의 선택(options)을 실행기(`client.training.gui_worker`)의 인자로 바꾼다. 문제가 있으면 StoreError(이유).
        bots, weathers: 고를 수 있는 id 들. limits: 화면의 범위(`duration`)."""
        def is_int(v):
            return isinstance(v, int) and not isinstance(v, bool)

        lo, hi = limits["duration"]
        duration = options.get("duration")
        if not is_int(duration) or not lo <= duration <= hi:
            raise StoreError("bad_duration", f"한 판의 제한 시간은 {lo}~{hi}초로 골라 주세요")
        head = ["--root", self.store.root, *extra]
        mode = options.get("mode")
        if mode == "example":
            n = options.get("iterations")
            if not is_int(n) or not 1 <= n <= 100:
                raise StoreError("bad_iterations", "학습 횟수는 1~100판으로 골라 주세요")
            args = ["example", "--iterations", str(n), "--duration", str(duration)]
            resume = options.get("model")
            if resume:                                             # 이어서 학습: 번들이 있고 신경망(MLP)이어야 한다
                resume = str(resume)
                model = self.store.get(resume)                     # 없으면 StoreError
                if not model.has_bundle:
                    raise StoreError("no_bundle", f"{resume} '{model.name}' 는 모델 파일이 없어서 이어서 학습할 수 없습니다")
                try:
                    _bundle.read_mlp(self.store.bundle(resume))
                except _bundle.BundleError as e:
                    raise StoreError("not_mlp", f"{resume} '{model.name}' 는 이어서 학습할 수 없습니다: {e.message}") from None
                args += ["--model", resume]
            return head + args
        if mode != "play":
            raise StoreError("bad_mode", "무엇을 할지 알 수 없습니다")
        ids = [str(i) for i in (options.get("models") or [])]
        if not ids:
            raise StoreError("no_model", "달릴 모델을 하나 이상 골라 주세요")
        if len(ids) > 3:
            raise StoreError("too_many_models", "모델은 3개까지 함께 낼 수 있습니다")
        for model_id in ids:
            model = self.store.get(model_id)                       # 없으면 StoreError
            if not model.has_bundle:
                raise StoreError("no_bundle", f"{model_id} '{model.name}' 는 모델 파일이 없어서 달릴 수 없습니다. 학습한 뒤 모델 파일로 포장해 가져와 주세요")
        chosen = [str(b) for b in (options.get("bots") or [])]
        unknown = [b for b in chosen if b not in bots]
        if unknown:
            raise StoreError("bad_bot", f"알 수 없는 봇입니다: {', '.join(unknown)}")
        weather = options.get("weather") or "clear"
        if weather not in weathers:
            raise StoreError("bad_weather", f"알 수 없는 날씨입니다: {weather}")
        episodes = options.get("episodes", 1)
        if not is_int(episodes) or not 0 <= episodes <= 1000:
            raise StoreError("bad_episodes", "판 수는 0(멈출 때까지)~1000으로 골라 주세요")
        return head + ["play", "--models", ",".join(ids), "--bots", ",".join(chosen), "--weather", weather, "--duration", str(duration), "--episodes", str(episodes)]

    def _fingerprint(self, model_id):
        """로컬 모델의 지문. 번들이 없으면 None. 번들이 안 바뀌었으면 다시 읽지 않는다."""
        path = os.path.join(self.store.path(model_id), "bundle.mmb")
        try:
            st = os.stat(path)
        except OSError:
            return None
        key = (model_id, st.st_size, st.st_mtime_ns)
        if key not in self._fp_cache:
            try:
                self._fp_cache = {k: v for k, v in self._fp_cache.items() if k[0] != model_id}
                self._fp_cache[key] = rules.model_fingerprint(self.store.bundle(model_id)).hex()
            except StoreError:
                return None
        return self._fp_cache[key]

    # ---------- 칸 ----------

    def slots_view(self):
        """대표 모델 칸 1~3: [{slot, local, server, status, label, uploadable}]. local/server 는 dict 또는 None."""
        server = {m.get("slot"): m for m in self.lobby.models}
        out = []
        for slot, model in self.store.slots().items():
            local = None
            if model is not None:
                local = {"id": model.id, "name": model.name, "generation": model.generation, "hasBundle": model.has_bundle}
            srv = server.get(slot)
            srv_view = None
            if srv is not None:
                srv_view = {"name": srv.get("name", ""), "generation": srv.get("generation", 0), "uploadedAt": srv.get("uploaded_at", 0),
                            "size": srv.get("size", 0), "fingerprint": srv.get("fingerprint", ""), "fuel": srv.get("max_fuel_per_step", 0)}
            out.append({"slot": slot, "local": local, "server": srv_view, **self._status(local, srv_view)})
        return out

    def _status(self, local, srv):
        if local is None and srv is None:
            status = EMPTY
        elif local is None:
            status = SERVER_ONLY
        elif not local["hasBundle"]:
            status = NO_BUNDLE
        elif srv is None:
            status = TO_UPLOAD
        else:
            same = self._fingerprint(local["id"]) == srv["fingerprint"]
            status = SYNCED if same and local["generation"] == srv["generation"] else GENERATION if same else DIFFERENT
        return {"status": status, "label": _LABELS[status], "uploadable": status in UPLOADABLE}

    def assign(self, slot, model_id):
        self.store.assign_slot(slot, model_id)

    def clear(self, slot):
        self.store.clear_slot(slot)

    # ---------- 서버에 등록 ----------

    def register(self):
        """칸에 둔 모델 중 서버와 다른 것을 올린다. 시작했으면 True. 시작하지 않았으면 이유가 로비의 알림에 있다."""
        lobby = self.lobby
        view = {v["slot"]: v for v in self.slots_view()}
        plan = self.store.prepare_uploads()
        if not plan.ok:
            lobby._notify("서버에 올리기 전에 고칠 것이 있어서 아무것도 올리지 않았습니다:\n" + "\n".join(p.message for p in plan.problems), "error")
            return False
        items = [(u.slot, u.bundle) for u in plan.uploads if view[u.slot]["uploadable"]]
        if not items:
            lobby._notify("올릴 것이 없습니다. " + ("대표 모델 칸이 모두 비어 있습니다" if not plan.uploads else "칸에 둔 모델이 모두 서버에 올라가 있습니다"), "info")
            return False
        return lobby.upload_many(items)

    def delete_on_server(self, slot):
        return self.lobby.delete_model(slot)

    # ---------- 서버에서 불러오기 ----------

    def fetch(self, slots=None):
        """서버의 대표 모델을 이 PC로 불러온다 (slots 를 생략하면 서버에 있는 칸 전부). 시작했으면 True. 결과는 로비의 fetch 에 칸마다 있다."""
        return self.lobby.fetch_models(self.registered_slots() if slots is None else list(slots))

    def _find_local(self, fingerprint):
        """내용(지문)이 같은 이 PC의 모델 하나. 번들이 없는 모델은 건너뛴다."""
        for m in self.store.models():
            if m.has_bundle and self._fingerprint(m.id) == fingerprint:
                return m
        return None

    def _store_fetched(self, slot, blob, info):
        """서버에서 받은 번들 하나를 저장소에 넣는다 (Lobby 가 칸마다 부른다). {"ok", "message", "model_id", "imported", "assigned"} 를 돌려준다."""
        try:
            b = _bundle.read_bundle(blob)
        except _bundle.BundleError as e:
            return {"ok": False, "message": f"서버에서 받은 모델 파일이 올바르지 않습니다: {e.message}"}
        fp = rules.model_fingerprint(blob).hex()
        try:
            existing = self._find_local(fp)
            if existing is not None:
                model, imported = existing, False
            else:
                model, imported = self.store.import_bundle(blob), True
            holder = self.store.slots()[slot]                     # 이 PC의 그 칸에 놓인 모델
            assigned = holder is None                             # 비어 있을 때만 둔다
            if assigned:
                self.store.assign_slot(slot, model.id)
        except StoreError as e:
            return {"ok": False, "message": e.message}
        name = b.manifest.get("name", "")
        if imported:
            text = f"{slot}번 칸의 '{name}' 을(를) 이 PC의 {model.id} 로 불러왔습니다 (세대 {model.generation})"
        else:
            text = f"{slot}번 칸의 '{name}' 은(는) 이 PC에 이미 {model.id} '{model.name}' 로 있어서 새로 만들지 않았습니다"
        if assigned:
            text += f". 이 PC의 대표 모델 {slot}번 칸에 두었습니다"
        elif holder.id == model.id:
            text += f". 이 PC의 {slot}번 칸에 이미 놓여 있습니다"
        else:
            text += f". 이 PC의 {slot}번 칸에는 다른 모델({holder.id})이 있어서 칸은 그대로 두었습니다 (칸에서 골라 바꿀 수 있습니다)"
        return {"ok": True, "message": text, "model_id": model.id, "imported": imported, "assigned": assigned}

    # ---------- 훈련 랭킹 ----------

    def records_view(self):
        """내 모델들의 훈련장 최고 기록 {날씨: [행...]} (좋은 기록이 먼저, 첫 행이 이 PC의 날씨별 최고). 행: modelId, modelName, generation(기록을 세운 때의 세대),
        finished, time, distance, label, recordedAt, best."""
        rows = {}
        for m in self.store.models():
            try:
                found = self.store.records(m.id)
            except StoreError:
                continue
            for weather, r in found.items():
                rows.setdefault(weather, []).append({"modelId": m.id, "modelName": m.name, "generation": r["generation"], "finished": r["finished"],
                                                     "time": r["time"], "distance": r["distance"], "label": _records.label(r), "recordedAt": r["recorded_at"],
                                                     "weather": weather, "best": False})
        for weather, lst in rows.items():
            lst.sort(key=_records.sort_key)
            lst[0]["best"] = True
        return rows

    def record_rules(self):
        """기록이 되는 판의 조건 (화면에 알린다)."""
        return {"trackLength": _records.OFFICIAL_TRACK_LENGTH, "duration": _records.OFFICIAL_DURATION}

    def weather_names(self):
        try:
            from client.viewer.viewmath import LOOKS
            return {w: LOOKS[w]["label"] for w in LOOKS if "label" in LOOKS[w]}
        except Exception:
            return {}

    def submit_records(self):
        """날씨마다 내 모델 중 가장 좋은 기록을 서버에 올린다. 시작했으면 True. 올릴 기록이 없으면 이유를 로비의 알림에 적는다."""
        best = self.store.best_records()
        items = [{**rec, "model_name": model.name} for _, (model, rec) in sorted(best.items())]
        if not items:
            self.lobby._notify(f"올릴 기록이 없습니다. 훈련장에서 모델을 달리게 하면 기록이 쌓입니다 (트랙 {_records.OFFICIAL_TRACK_LENGTH:g}m, "
                               f"제한 시간 {_records.OFFICIAL_DURATION:g}초인 판만 기록됩니다)", "info")
            return False
        return self.lobby.submit_records(items, names=self.weather_names())

    def registered_slots(self):
        """서버에 대표 모델이 있는 칸들 (방에 낼 수 있는 칸)."""
        return sorted(m.get("slot") for m in self.lobby.models if isinstance(m.get("slot"), int))
