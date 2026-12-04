"""워커의 자식 프로세스: 작업 하나를 받아 실행하고 끝난다. 남이 올린 모델을 실제로 돌리는 곳이다.

워커 본체(worker_main.py)는 모델을 열지도 실행하지도 않고, 작업마다 이 프로세스를 새로 띄운다. 그래서 모델이 런타임의
버그를 건드려 프로세스가 망가지거나 메모리를 폭식해도 그 작업 하나로 끝난다.

    표준 입력   요청 메시지 1개 (wproto): {"kind": "validate_bundle" | "run_match", ...} + 번들 blob 들
    표준 출력   결과 메시지 1개 (wproto): {"type": "result", "ok": ..., ...} + (리플레이 blob)
    표준 오류   진단용 (워커가 앞부분만 읽는다)

방어 (모두 이 프로세스 안에서 건다):
  - 결과를 보낼 파일 디스크립터를 따로 복제해 두고 1번(표준 출력)은 2번(표준 오류)으로 돌린다. 라이브러리가 표준 출력에
    아무것이나 찍어도 결과 메시지가 깨지지 않는다.
  - RLIMIT_CPU: CPU 시간 한도. 넘으면 SIGXCPU 로 죽는다.
  - 코어 덤프 끔, OOM 점수를 최대로 올려 메모리가 모자랄 때 워커 본체보다 먼저 죽게 한다.
"""
import os
import resource
import sys
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
_SERVER = os.path.dirname(_HERE)
_ROOT = os.path.dirname(_SERVER)
for _p in (_HERE, _SERVER, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import wproto  # noqa: E402


def apply_limits(cpu_seconds):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass  # 못 해도 치명적이지 않다 (cgroup 한도가 있다)
    if cpu_seconds:
        used = resource.getrusage(resource.RUSAGE_SELF)
        total = int(used.ru_utime + used.ru_stime) + int(cpu_seconds) + 1
        resource.setrlimit(resource.RLIMIT_CPU, (total, total + 2))  # 소프트 한도 SIGXCPU, 2초 뒤 SIGKILL


def _error(code, message):
    return {"type": "result", "ok": False, "error": {"code": code, "message": str(message)[:300]}}, []


def handle(header, blobs):
    """요청 하나를 처리해 (결과 헤더, [blob...]) 를 돌려준다."""
    import jobs  # 무거운 의존성(numpy, mujoco, wasmtime)은 한도를 건 뒤에 불러온다
    from sdk import runner

    kind = header.get("kind")
    limits = header.get("limits") or {}
    lim = runner.Limits(step_fuel=int(limits.get("step_fuel", runner.Limits().step_fuel)))
    try:
        if kind == "validate_bundle":
            if len(blobs) != 1:
                raise jobs.JobError("bad_request", "번들 blob 이 정확히 하나여야 한다")
            payload, out = jobs.validate_bundle(blobs[0], sim_name=header.get("sim"), limits=lim)
        elif kind == "run_match":
            units = []
            for decl in header.get("units") or []:
                idx = decl.get("blob") if isinstance(decl, dict) else None
                if type(idx) is not int or not (0 <= idx < len(blobs)):
                    raise jobs.JobError("bad_request", "units 의 blob 번호가 잘못됐다")
                unit = {"user": decl.get("user"), "bundle": blobs[idx]}
                if decl.get("slot") is not None:
                    unit["slot"] = decl["slot"]
                units.append(unit)
            payload, out = jobs.run_match(header.get("spec"), units, wall_seconds=float(limits.get("wall_seconds", 60)), limits=lim)
        else:
            raise jobs.JobError("unknown_kind", f"알 수 없는 작업: {kind!r}")
    except jobs.JobError as e:
        return _error(e.code, e.message)
    return {"type": "result", **payload}, out


def main():
    out_fd = os.dup(1)
    os.dup2(2, 1)
    out = os.fdopen(out_fd, "wb")
    try:
        msg = wproto.read_message_file(sys.stdin.buffer)
        if msg is None:
            return 2
        header, blobs = msg
        limits = header.get("limits") or {}
        apply_limits(limits.get("cpu_seconds"))
        reply, out_blobs = handle(header, blobs)
    except wproto.ProtocolError as e:
        reply, out_blobs = _error("bad_request", e)
    except Exception:  # 우리 코드나 런타임의 예상 못 한 오류
        traceback.print_exc(file=sys.stderr)
        reply, out_blobs = _error("internal_error", "작업 처리 중 예상하지 못한 오류가 났다")
    wproto.write_message_file(out, reply, out_blobs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
