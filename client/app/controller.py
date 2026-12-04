"""QML 화면과 접속 상태(client/net/session.py), 로비(client/net/lobby.py), 로컬 저장소를 잇는 얇은 껍데기.

판단은 모두 Session, Lobby, Workflow 가 하고, 여기서는 Qt 값으로 바꾸고 화면이 부르는 동작을 그쪽에 넘기기만 한다.
화면이 읽는 로비 값은 `lobby` 속성 하나(QVariant 객체)이고, **바뀌었을 때만 한 번 계산해서 둔다**(QML 은 한 번의 바인딩 평가에서 같은 속성을 여러 번 읽는다).
"""
import os
import subprocess
import sys

from PySide6.QtCore import Property, QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from client.app.rulesdoc import rules_example, split_rules_sections
from client.net.session import Session
from client.net.settings import DEFAULT_FINGERPRINT

POLL_MS = 50
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)     # 윈도우에서 python.exe(콘솔 프로그램)를 띄울 때 빈 명령 창이 생기지 않게
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # 저장소 루트

# 서버가 받는 범위 (docs/PROTOCOL.md "방 옵션", "경기 설정"). 서버가 최종 판단하고, 화면은 이 범위 안에서만 고르게 한다.
LIMITS = {"modelsPerPlayer": [1, 3], "lanes": [1, 16], "duration": [5, 60], "trackLength": [20, 500]}
DEFAULTS = {"modelsPerPlayer": 1, "lanes": 8, "duration": 30, "trackLength": 100, "weather": "clear"}


def _plain(v):
    """QML 에서 온 값을 파이썬 값으로: 정수로 딱 떨어지는 실수는 정수로 (JSON 으로 서버에 보내는 값이 5.0 이 되지 않게)."""
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, float) and v == int(v):
        return int(v)
    return v


def guide_info(app_dir, python, models_dir):
    """"모델 만들기" 탭이 보여 줄 이 PC의 실제 경로와 명령어. 명령은 프로그램 폴더(app_dir)에서 실행하는 것으로 쓴다
    (설치된 프로그램은 runtime 이 그 안에 있어서 `runtime\\python.exe` 처럼 짧게 적힌다. 폴더 밖의 파이썬이면 전체 경로를 따옴표로 감싼다).
    -E -s -B 는 런처가 클라이언트를 실행하는 것과 같은 격리 플래그다(설치 폴더에 __pycache__ 를 만들지 않는다)."""
    app_dir, python = os.path.abspath(app_dir), os.path.abspath(python)
    try:
        inside = os.path.commonpath([python, app_dir]) == app_dir
    except ValueError:                      # 다른 드라이브
        inside = False
    py = os.path.relpath(python, app_dir) if inside else f'"{python}"'
    base = f"{py} -E -s -B -m"
    return {"appFolder": app_dir, "modelsFolder": os.path.abspath(models_dir), "python": python,
            "commands": {"example": f"{base} client.training.example_learner --iterations 10 --duration 4",
                         "pack": f"{base} sdk pack-npz weights.npz model.mmb --name 내모델",
                         "check": f"{base} sdk check model.mmb",
                         "import": f"{base} client.training import model.mmb",
                         "list": f"{base} client.training list"}}


def _local_path(item):
    """끌어다 놓은 것(file:///C:/... 주소)이나 경로 글자를 파일 경로로."""
    text = str(item)
    return QUrl(text).toLocalFile() if text.startswith("file:") else text


def _bots():
    try:
        from sim import bots
        return [{"id": b["id"], "name": b["name"], "description": b.get("description", "")} for b in bots.list_bots()]
    except Exception:       # sim 을 못 불러오면(의존성이 없으면) 봇 선택을 비운다
        return []


def _weathers():
    try:
        from sim.arena import WEATHERS
        from client.viewer.viewmath import LOOKS
        return [{"id": w, "name": LOOKS.get(w, {}).get("label", w)} for w in WEATHERS]
    except Exception:
        return [{"id": "clear", "name": "맑음"}]


class AppController(QObject):
    changed = Signal()
    lobbyChanged = Signal()         # 로비의 값이 바뀌었을 때만 (ping 지연 같은 것이 바뀐 것으로는 목록을 다시 만들지 않는다)
    trainingChanged = Signal()      # 훈련장 실행기의 상황이 바뀌었을 때

    def __init__(self, session=None, store=None, parent=None, training_args=()):
        """training_args: 훈련장 실행기에 더 줄 인자(시험에서 `--no-show --no-pace` 로 경기 화면을 띄우지 않고 쉬지 않게 한다)."""
        super().__init__(parent)
        self._run = None                    # 훈련장 실행기 (trainrun.TrainingRun)
        self._training_args = tuple(training_args)
        self._s = session if session is not None else Session()
        self._flow = None
        self._store = store
        self._lobby_cache = None
        self._open_after = None             # 리플레이를 다 받으면 바로 열 경기 번호
        self._bots, self._weathers = _bots(), _weathers()
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    @property
    def flow(self):
        if self._flow is None:
            from .workflow import Workflow
            self._flow = Workflow(self._s, self._store)
        return self._flow

    def _changed(self):
        """동작을 한 뒤에: 접속 쪽과 로비 쪽 모두 다시 읽게 한다."""
        self._lobby_cache = None
        self.changed.emit()
        self.lobbyChanged.emit()

    def _poll(self):
        if self._run is not None and self._run.poll():
            self.trainingChanged.emit()
            self._lobby_cache = None                # 판마다 모델의 세대가 오르고 새 모델이 생기므로 목록을 다시 읽는다
            self.lobbyChanged.emit()
        if self._s.poll():
            self.changed.emit()
        if self._s.take_lobby_changed():
            self._lobby_cache = None
            self.lobbyChanged.emit()
        if self._open_after:
            rep = self._s.lobby.replay
            if rep and rep["match_id"] == self._open_after and rep["state"] in ("done", "failed"):
                match_id, self._open_after = self._open_after, None
                if rep["state"] == "done":
                    self._launch_viewer(match_id)
                    self._changed()

    # ---------- 화면이 읽는 값 (접속) ----------

    @Property(str, notify=changed)
    def state(self):
        return self._s.state

    @Property(bool, notify=changed)
    def busy(self):
        return self._s.busy

    @Property(bool, notify=changed)
    def online(self):
        """로그인한 상태(끊겨서 다시 접속하는 중도 포함): 로그인 후 화면을 보여 줄지."""
        return self._s.state in ("online", "reconnecting")

    @Property(str, notify=changed)
    def message(self):
        return self._s.message

    @Property(str, notify=changed)
    def messageKind(self):
        return self._s.message_kind

    @Property(str, notify=changed)
    def userId(self):
        return self._s.user_id

    @Property(int, notify=changed)
    def latencyMs(self):
        """마지막 ping 의 왕복 시간(ms). 아직 없으면 -1."""
        return -1 if self._s.latency_ms is None else self._s.latency_ms

    @Property(int, notify=changed)
    def retryRemaining(self):
        return self._s.retry_remaining

    @Property(bool, notify=changed)
    def serverHidden(self):
        """저장된(또는 런처가 넘긴) 서버 주소가 있고 화면에 보이지 않는가. 그러면 로그인 화면은 주소 입력란 대신 안내를 보여 주고,
        주소를 비워서 로그인하면 그 서버로 접속한다."""
        return self._s.server.hidden

    @Property(str, notify=changed)
    def serverAddress(self):
        """입력란을 미리 채울 주소. **화면에 드러내면 안 되는 주소(`serverHidden`)는 빈 글자**다: 주소는 파이썬 쪽에만 있고 QML 로 넘기지 않는다."""
        s = self._s.server
        return "" if s.hidden else s.address

    @Property(str, notify=changed)
    def lastId(self):
        return self._s.last_id

    @Property(str, notify=changed)
    def fingerprint(self):
        """'고급' 입력란을 미리 채울 지문. **화면에 드러내면 안 되는 서버(`fingerprintHidden`)의 지문은 빈 글자**다: 지문도 주소처럼 파이썬 쪽에만 있고 QML 로 넘기지 않는다.
        비워서 로그인하면 저장된 지문으로 접속한다."""
        s = self._s.server
        return "" if s.hidden else s.fingerprint

    @Property(bool, notify=changed)
    def fingerprintHidden(self):
        """저장된(또는 런처가 넘긴) 지문이 있고 화면에 보이지 않는가(서버 주소와 같은 기준)."""
        return self._s.server.hidden

    @Property(str, constant=True)
    def defaultFingerprint(self):
        return DEFAULT_FINGERPRINT

    @Property(str, notify=changed)
    def problems(self):
        """설정 파일을 읽다가 무시한 것들 (줄바꿈으로 이은 문자열)."""
        return "\n".join(self._s.problems)

    @Property("QVariant", notify=trainingChanged)
    def training(self):
        """훈련장 탭이 그릴 값 (trainrun.TrainingRun.view). 아직 한 번도 안 했으면 {state: "idle"}."""
        if self._run is not None:
            return self._run.view()
        return {"state": "idle", "active": False, "mode": "", "models": [], "bots": [], "weather": "", "duration": None, "count": 0, "episodes": [],
                "learn": None, "result": None, "message": "", "bestDistance": [], "stopped": False, "resume": None}

    @Property(str, constant=True)
    def logoUrl(self):
        """화면 머리글에 제목 옆에 넣는 머신무스메 달리기 아이콘(client/assets/app_run.png)의 주소. 파일이 없으면 빈 글(그림 없이 제목만)."""
        path = os.path.join(ROOT, "client", "assets", "app_run.png")
        return QUrl.fromLocalFile(path).toString() if os.path.isfile(path) else ""

    @Property("QVariant", constant=True)
    def exampleInfo(self):
        """예제 학습기 코드(client/training/example_learner.py)의 경로 정보: path(파일), folder(폴더), managed(런처가 관리하는 설치본인가).
        설치본은 런처가 서명과 맞지 않는 파일을 되돌리므로 고치지 말고 복사해서 쓰게 안내한다."""
        path = os.path.join(ROOT, "client", "training", "example_learner.py")
        return {"path": path, "folder": os.path.dirname(path), "managed": os.path.isfile(os.path.join(ROOT, "manifest.json"))}

    @Property("QVariant", constant=True)
    def guide(self):
        """"모델 만들기" 탭이 보여 줄 경로와 명령어 (guide_info)."""
        return guide_info(ROOT, sys.executable, self.flow.store.root)

    # ---------- 화면이 읽는 값 (로비) ----------

    @Property("QVariant", notify=lobbyChanged)
    def lobby(self):
        """로비 화면이 그릴 값 전부: 서버에서 받은 것(Lobby.snapshot)과 이 PC의 모델, 칸, 선택지."""
        if self._lobby_cache is None:
            lobby = self._s.lobby
            view = lobby.snapshot()
            try:
                view["slotsView"] = self.flow.slots_view()
                view["localModels"] = self.flow.local_models()
                view["registeredSlots"] = self.flow.registered_slots()
                view["records"], view["recordRules"] = self.flow.records_view(), self.flow.record_rules()
            except Exception as e:      # 로컬 저장소를 못 읽어도 화면은 떠야 한다
                view["slotsView"], view["localModels"], view["registeredSlots"] = [], [], []
                view["records"], view["recordRules"] = {}, {}
                view["storeError"] = f"{type(e).__name__}: {e}"
            matches = view.get("matches") or []
            view["matchFiles"] = {m.get("match_id"): {"hasResult": lobby.has_result(m.get("match_id")), "hasReplay": lobby.has_replay(m.get("match_id"))}
                                  for m in matches if isinstance(m.get("match_id"), str)}
            res = (view.get("match") or {}).get("result")
            if res:
                view["currentFiles"] = {"hasResult": lobby.has_result(res.get("match_id")), "hasReplay": lobby.has_replay(res.get("match_id"))}
            view.update(me=self._s.user_id, bots=self._bots, weathers=self._weathers, limits=LIMITS, defaults=DEFAULTS,
                        uploading=lobby.uploading, downloading=lobby.downloading, fetching=lobby.fetching, submitting=lobby.submitting)
            self._lobby_cache = view
        return self._lobby_cache

    # ---------- 화면이 부르는 것 (접속) ----------

    @Slot(str, str, str, str, result=bool)
    def login(self, address, userId, password, fingerprint):
        ok = self._s.login(address, userId, password, fingerprint)
        self._changed()
        return ok

    @Slot()
    def logout(self):
        self._open_after = None
        self._s.logout()
        self._changed()

    @Slot()
    def clearMessage(self):
        self._s.clear_message()
        self.changed.emit()

    @Slot()
    def shutdown(self):
        """창을 닫을 때: 연결을 끊는다 (스레드가 남아 프로세스가 안 끝나는 일이 없게)."""
        self._timer.stop()
        if self._run is not None:
            self._run.close()                       # 훈련장 실행기와 경기 화면이 남지 않게
        self._s.logout()

    # ---------- 화면이 부르는 것 (내 모델) ----------

    def _guarded(self, fn, *args):
        """로컬 저장소의 오류(StoreError 등)는 화면의 알림으로 보인다."""
        from client.training.store import StoreError
        try:
            return fn(*args)
        except StoreError as e:
            self._s.lobby._notify(e.message, "error")
        finally:
            self._changed()
        return None

    @Slot(int, str)
    def assignSlot(self, slot, modelId):
        self._guarded(self.flow.assign, slot, modelId)

    @Slot(int)
    def clearSlot(self, slot):
        self._guarded(self.flow.clear, slot)

    @Slot()
    def registerAll(self):
        self._guarded(self.flow.register)

    @Slot(int)
    def fetchFromServer(self, slot):
        """서버에 올린 대표 모델 한 칸을 이 PC로 불러온다."""
        self._guarded(self.flow.fetch, [slot])

    @Slot()
    def fetchAllFromServer(self):
        """서버에 올린 대표 모델을 모두 이 PC로 불러온다."""
        self._guarded(self.flow.fetch)

    @Slot(int)
    def deleteServerSlot(self, slot):
        self._guarded(self.flow.delete_on_server, slot)

    # ---------- 화면이 부르는 것 (훈련 랭킹) ----------

    @Slot(str)
    def loadRanking(self, weather):
        """랭킹 탭을 열 때: 이 날씨의 순위표를 아직 받은 적이 없으면 받는다 (오류는 순위표 자리에만 보인다)."""
        board = self._s.lobby.ranking.get(weather)
        if self._s.lobby.ranking_supported and (board is None or board["state"] == "idle"):
            self._s.lobby.refresh_ranking(weather, quiet=True)
        self._changed()

    @Slot(str)
    def refreshRanking(self, weather):
        self._s.lobby.refresh_ranking(weather)
        self._changed()

    @Slot()
    def submitRecords(self):
        """날씨마다 내 최고 기록을 서버에 올린다."""
        self._guarded(self.flow.submit_records)

    @Slot()
    def cancelUpload(self):
        self._s.lobby.cancel_upload()
        self._changed()

    @Slot()
    def refreshModels(self):
        self._s.lobby.refresh_models()
        self._changed()

    # ---------- 화면이 부르는 것 (모델 만들기 안내) ----------

    @Slot("QVariantList")
    def importModelFiles(self, items):
        """끌어다 놓거나 고른 모델 파일(.mmb)들을 가져온다. 결과는 화면의 알림으로 보인다 (성공은 안내, 하나라도 실패하면 오류)."""
        paths = [_local_path(i) for i in items]
        if not paths:
            return
        try:
            done, problems = self.flow.import_model_files(paths)
        except Exception as e:      # 예상 못 한 오류도 알림으로 (화면이 멈추지 않게)
            done, problems = [], [f"가져오지 못했습니다: {type(e).__name__}: {e}"]
        lines = []
        if done:
            names = ", ".join(f"{m.id} '{m.name}'" for m in done)
            lines.append(f"모델 {len(done)}개를 가져왔습니다: {names}. '내 모델'의 대표 모델 칸에 두고 서버에 등록하면 겨룰 수 있습니다.")
        lines += problems
        self._s.lobby._notify("\n".join(lines), "error" if problems else "info")
        self._changed()

    # ---------- 화면이 부르는 것 (훈련장) ----------

    @Slot("QVariantMap")
    def startTraining(self, options):
        """훈련장을 시작한다. options: {mode: "play"|"example", models, bots, weather, duration, episodes | iterations}. 이유가 있으면 알림으로."""
        from client.training.store import StoreError
        from .trainrun import TrainingRun
        if self._run is not None and self._run.active:
            self._s.lobby._notify("이미 훈련장이 돌고 있습니다. 끝나거나 멈춘 뒤에 다시 시작해 주세요", "error")
            self._changed()
            return
        try:
            argv = self.flow.training_argv(_plain(options), [b["id"] for b in self._bots], [w["id"] for w in self._weathers], LIMITS, self._training_args)
            self._run = TrainingRun(argv)
        except StoreError as e:
            self._s.lobby._notify(e.message, "error")
        except OSError as e:
            self._s.lobby._notify(f"훈련장을 실행할 수 없습니다: {e}", "error")
        self.trainingChanged.emit()
        self._changed()

    @Slot()
    def stopTraining(self):
        """지금 판까지만 마치고 멈춘다(경기 화면 창도 닫는다)."""
        if self._run is not None:
            self._run.stop()
            self.trainingChanged.emit()

    @Property("QVariant", constant=True)
    def rulesInfo(self):
        """모델 파이썬 코드 작성 규칙(client/training/model_code_rules.txt)의 경로 정보: path(파일), folder(폴더).
        업데이트에서 .md 파일은 빠지므로(launcher/manifest.py) 설치본에 있는 것은 이 .txt 뿐이다."""
        path = os.path.join(ROOT, "client", "training", "model_code_rules.txt")
        return {"path": path, "folder": os.path.dirname(path)}

    def _rules_raw(self):
        try:
            with open(self.rulesInfo["path"], "r", encoding="utf-8") as f:
                return f.read(400_000), ""
        except (OSError, UnicodeDecodeError) as e:
            return "", f"모델 코드 작성 규칙을 읽을 수 없습니다: {e}"

    @Property("QVariant", constant=True)
    def rulesSections(self):
        """코드 규칙 탭이 그릴 절 목록 [{title, body(마크다운)}]. 읽지 못하면 이유를 담은 한 절."""
        raw, why = self._rules_raw()
        return split_rules_sections(raw) if raw else [{"title": "규칙을 읽을 수 없습니다", "body": why or "파일이 비어 있습니다"}]

    @Slot(result=str)
    def rulesExample(self):
        """규칙 문서의 완성된 예(파이썬 코드). 복사 단추가 쓴다. 없으면 빈 글."""
        return rules_example(self._rules_raw()[0])

    @Slot()
    def openRulesFile(self):
        """모델 파이썬 코드 작성 규칙 파일을 기본 프로그램(메모장 등)으로 연다."""
        path = self.rulesInfo["path"]
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            self._s.lobby._notify(f"파일을 열 수 없습니다: {path}", "error")
            self._changed()

    @Slot(result=str)
    def exampleSource(self):
        """예제 학습기 코드의 전문(읽기용). 읽지 못하면 그 이유를 한 줄 주석으로 돌려준다."""
        try:
            with open(self.exampleInfo["path"], "r", encoding="utf-8") as f:
                return f.read(200_000)
        except (OSError, UnicodeDecodeError) as e:
            return f"# 예제 학습기 코드를 읽을 수 없습니다: {e}"

    @Slot()
    def openExampleFolder(self):
        """예제 학습기 코드가 있는 폴더를 탐색기로 연다."""
        folder = self.exampleInfo["folder"]
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(folder)):
            self._s.lobby._notify(f"폴더를 열 수 없습니다: {folder}", "error")
            self._changed()

    @Slot()
    def openModelsFolder(self):
        """이 PC의 모델 폴더를 탐색기로 연다."""
        root = self.flow.store.root
        try:
            os.makedirs(root, exist_ok=True)
        except OSError as e:
            self._s.lobby._notify(f"모델 폴더를 만들 수 없습니다: {e}", "error")
        else:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(root)):
                self._s.lobby._notify(f"모델 폴더를 열 수 없습니다: {root}", "error")
        self._changed()

    @Slot()
    def openCommandWindow(self):
        """프로그램 폴더에서 명령 창(cmd)을 연다: 안내의 명령어를 그대로 붙여 넣어 실행할 수 있다. 윈도우만."""
        try:
            if os.name != "nt":
                raise OSError("윈도우에서만 쓸 수 있습니다. 터미널에서 이 프로그램 폴더로 가서 명령을 실행해 주세요")
            subprocess.Popen(["cmd.exe", "/k"], cwd=ROOT, creationflags=subprocess.CREATE_NEW_CONSOLE)
        except OSError as e:
            self._s.lobby._notify(f"명령 창을 열 수 없습니다: {e}", "error")
            self._changed()

    @Slot(str)
    def copyText(self, text):
        QGuiApplication.clipboard().setText(text)

    # ---------- 화면이 부르는 것 (사설방, 경기) ----------

    @Slot("QVariantMap", "QVariantMap")
    def createRoom(self, options, config):
        self._s.lobby.create_room(_plain(options), _plain(config))
        self._changed()

    @Slot(str)
    def joinRoom(self, code):
        self._s.lobby.join_room(code)
        self._changed()

    @Slot()
    def listRooms(self):
        self._s.lobby.list_rooms()
        self._changed()

    @Slot()
    def leaveRoom(self):
        self._s.lobby.leave_room()
        self._changed()

    @Slot("QVariantMap")
    def setRoomConfig(self, config):
        self._s.lobby.set_config(_plain(config))
        self._changed()

    @Slot("QVariantList")
    def setEntry(self, slots):
        self._s.lobby.set_entry(_plain(slots))
        self._changed()

    @Slot()
    def startMatch(self):
        self._s.lobby.start_match()
        self._changed()

    @Slot()
    def listMatches(self):
        self._s.lobby.list_matches()
        self._changed()

    @Slot()
    def clearNotice(self):
        self._s.lobby.clear_notice()
        self._changed()

    # ---------- 리플레이 ----------

    @Slot(str)
    def downloadReplay(self, matchId):
        self._s.lobby.download_replay(matchId)
        self._changed()

    @Slot(str, result=bool)
    def openReplay(self, matchId):
        """받아 둔 리플레이를 경기 화면(뷰어)으로 연다. 열었으면 True."""
        return self._launch_viewer(matchId)

    @Slot(str)
    def watchReplay(self, matchId):
        """리플레이를 보여 준다: 이미 받았으면 바로 열고, 아니면 받은 뒤에 연다."""
        lobby = self._s.lobby
        if lobby.has_replay(matchId):
            self._launch_viewer(matchId)
        elif lobby.download_replay(matchId):               # 결과 정보가 없는 경기는 download_replay 가 서버에서 먼저 받는다(match_info)
            self._open_after = matchId
        self._changed()

    def _launch_viewer(self, match_id):
        lobby = self._s.lobby
        if not lobby.has_replay(match_id):
            return False
        replay, meta = lobby.replay_paths(match_id)
        try:
            # 런처가 클라이언트를 실행하는 것과 같은 플래그: 환경변수와 사용자 site-packages 에 기대지 않고, 설치 폴더에 __pycache__ 를 만들지 않는다
            # (docs/collab/server-to-client.md S-10: 관리하는 폴더 안에 쓰면 변조로 보고 되돌린다)
            subprocess.Popen([sys.executable, "-E", "-s", "-B", "-m", "client.viewer", "--meta", meta, "--replay", replay], cwd=ROOT,
                             creationflags=NO_WINDOW)
        except OSError as e:
            lobby._notify(f"경기 화면을 열 수 없습니다: {e}", "error")
            return False
        return True
