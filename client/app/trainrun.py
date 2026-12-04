"""게임 화면의 훈련장 탭: 훈련장 실행기(`client.training.gui_worker`)를 별도 프로세스로 돌리고, 한 줄에 하나씩 오는 JSON 상황을 읽는다. Qt 를 쓰지 않는다.

계산은 실행기가 하고 판은 경기 화면(뷰어) 창이 따로 재생하므로 이 화면은 멈추지 않는다. `poll()` 을 주기적으로 부르면(컨트롤러의 타이머) 새 상황을 반영하고,
`view()` 가 화면이 그릴 값을 돌려준다.

상태: starting(띄우는 중) -> running(달리는 중) -> finished(할 일을 마쳤고 경기 화면이 열려 있음) -> ended(실행기가 끝남).
       멈추라고 하면 stopping, 오류면 failed.
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WORKER = [sys.executable, "-E", "-s", "-B", "-m", "client.training.gui_worker"]
GRACE = 20.0            # stop 을 보낸 뒤 이만큼 기다려도 안 끝나면 강제로 끝낸다(판 하나가 끝나기를 기다리는 시간)
KEEP_EPISODES = 12      # 화면에 보여 줄 최근 판 수
ACTIVE = ("starting", "running", "finished", "stopping")


class TrainingRun:
    def __init__(self, argv, command=None, grace=GRACE):
        """argv: 실행기에 줄 인자(subcommand 포함). command: 실행기를 띄우는 명령(시험에서 바꾼다)."""
        self.state, self.message = "starting", ""
        self.mode, self.models, self.bots, self.weather, self.duration = None, [], [], "", None
        self.episodes, self.count, self.learn, self.result, self.stopped = [], 0, None, None, False
        self.resume = None                  # 이어서 학습할 때: 시작할 때의 {id, name, generation}
        self._grace, self._stop_at = grace, None
        self._events, self._err = queue.Queue(), []
        self._proc = subprocess.Popen([*(command or WORKER), *argv], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    # ---------- 읽기 (다른 스레드) ----------

    def _read_out(self):
        for line in self._proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                self._events.put(event)
        code = self._proc.wait()
        self._close_pipes()
        self._events.put({"type": "_exit", "code": code})

    def _read_err(self):
        for line in self._proc.stderr:
            self._err.append(line)
            del self._err[:-30]
        try:
            self._proc.stderr.close()
        except (OSError, ValueError):
            pass

    def _close_pipes(self):
        for pipe in (self._proc.stdin, self._proc.stdout):
            try:
                pipe.close()
            except (OSError, ValueError):
                pass

    # ---------- 화면 쪽 ----------

    @property
    def active(self):
        return self.state in ACTIVE

    def poll(self):
        """새 상황을 반영한다. 바뀐 것이 있으면 True."""
        changed = False
        while True:
            try:
                e = self._events.get_nowait()
            except queue.Empty:
                break
            changed = True
            self._apply(e)
        if self._stop_at is not None and self._proc.poll() is None and time.time() > self._stop_at:
            self._kill()                                    # 멈추라고 했는데 안 끝난다: 강제로
            self._stop_at = None
        return changed

    def _apply(self, e):
        kind = e.get("type")
        if kind == "start":
            self.mode = e.get("mode")
            self.models, self.bots = e.get("models") or [], e.get("bots") or []
            self.weather, self.duration = e.get("weather") or "", e.get("duration")
            self.resume = e.get("resume")
            if self.state == "starting":
                self.state = "running"
        elif kind == "episode":
            self.count = e.get("n", self.count + 1)
            self.episodes = (self.episodes + [e])[-KEEP_EPISODES:]
        elif kind == "learn":
            self.learn = {"iteration": e.get("iteration", 0), "total": e.get("total", 0), "distance": e.get("distance", 0.0), "best": e.get("best", 0.0)}
        elif kind == "done":
            self.stopped = bool(e.get("stopped"))
            self.result = e.get("model")
            if self.state != "stopping":
                self.state = "finished"
        elif kind == "error":
            self.state, self.message = "failed", str(e.get("message") or "훈련장을 실행하지 못했습니다")
        elif kind == "_exit":
            code = e.get("code", 0)
            if self.state != "failed":
                if code in (0, None) or self.stopped or self.state == "stopping":
                    self.state = "ended"
                else:
                    tail = "".join(self._err)[-300:].strip()
                    self.state, self.message = "failed", "훈련장 실행기가 갑자기 끝났습니다" + (f": {tail}" if tail else "")

    def stop(self):
        """지금 판까지만 마치고 끝내라고 한다(경기 화면 창도 닫는다). 이미 끝났으면 아무 일도 없다."""
        if self._proc.poll() is not None or self.state == "stopping":
            return
        self.state = "stopping" if self.state in ("starting", "running", "finished") else self.state
        try:
            self._proc.stdin.write("stop\n")
            self._proc.stdin.flush()
        except (OSError, ValueError):
            self._kill()
            return
        self._stop_at = time.time() + self._grace

    def close(self):
        """게임 화면을 닫을 때: 기다리지 않고 끝낸다."""
        if self._proc.poll() is None:
            self._kill()

    def _kill(self):
        """실행기와 그가 띄운 경기 화면까지 끝낸다."""
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self._proc.pid)], capture_output=True, creationflags=NO_WINDOW)
        else:
            self._proc.kill()

    def view(self):
        """화면이 그릴 값."""
        best = [max([e["distance"][i] for e in self.episodes if i < len(e.get("distance", []))] or [0.0]) for i in range(len(self.models))]
        return {"state": self.state, "active": self.active, "mode": self.mode, "models": self.models, "bots": self.bots, "weather": self.weather,
                "duration": self.duration, "count": self.count, "episodes": list(reversed(self.episodes)), "learn": self.learn, "result": self.result,
                "message": self.message, "bestDistance": best, "stopped": self.stopped, "resume": self.resume}
