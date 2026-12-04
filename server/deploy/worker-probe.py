"""워커 격리 점검용 '공격' 스크립트. check-worker-isolation.sh 가 mmworker 계정으로 격리 프로필 아래에서 돌린다.
사용: worker-probe.py <모드>   모드: info | memory | fork | loop | cpu | setuid | mount | workload

각 줄의 머리표: [막힘] 시도가 막혔다(정상) / [뚫림!] 시도가 성공했다(격리 실패) / [정보] 막는 것이 아니라 상태를 보여 준다.
"""
import os
import socket
import sys
import time

mode = sys.argv[1]


def attempt(label, fn):
    """막혀야 하는 시도. 예외 없이 성공하면 [뚫림!]."""
    try:
        r = fn()
        print(f"  [뚫림!] {label}: {r}")
    except BaseException as e:
        print(f"  [막힘]  {label}: {type(e).__name__}: {str(e)[:70]}")


def info(text):
    print(f"  [정보]  {text}")


if mode == "info":
    st = dict(l.split(":\t", 1) for l in open("/proc/self/status").read().splitlines() if ":\t" in l)
    info(f"uid={os.getuid()} | CapEff={st['CapEff']} CapBnd={st['CapBnd']} | NoNewPrivs={st['NoNewPrivs']} | Seccomp={st['Seccomp']} (2 = 시스템 호출 필터 적용)")
    info(f"/home 목록: {os.listdir('/home') if os.access('/home', os.R_OK) else '(읽을 수 없음)'}")
    info(f"보이는 프로세스 수: {len([p for p in os.listdir('/proc') if p.isdigit()])} (자기 것만 보여야 한다)")
    info(f"네트워크 인터페이스(/sys/class/net): {os.listdir('/sys/class/net')} (격리되면 lo 하나)")
    attempt("다른 계정(홈)의 파일 읽기", lambda: open(f"/home/{os.environ.get('MM_PROBE_OWNER', 'owner')}/.bash_history").read(10))
    attempt("서버 계정 DB 읽기", lambda: open("/var/lib/machinemusume/accounts.sqlite3", "rb").read(10))
    attempt("서버 TLS 개인키 읽기", lambda: open("/var/lib/machinemusume/tls/server.key").read(10))
    attempt("/etc/shadow 읽기", lambda: open("/etc/shadow").read(10))
    attempt("/root 목록", lambda: os.listdir("/root"))
    attempt("로비 서버(127.0.0.1:7979)에 TCP 연결", lambda: socket.create_connection(("127.0.0.1", 7979), timeout=3))
    attempt("외부(1.1.1.1:53)에 TCP 연결", lambda: socket.create_connection(("1.1.1.1", 53), timeout=3))
    attempt("AF_INET 소켓 만들기", lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    attempt("코드 폴더(/opt/machinemusume)에 쓰기", lambda: open("/opt/machinemusume/pwned", "w"))
    attempt("/etc 에 쓰기", lambda: open("/etc/pwned", "w"))
    try:
        open("/tmp/ok", "w").write("x")
        info("/tmp 쓰기 가능 (이 실행 전용 임시 폴더라 허용. 끝나면 사라진다. /var/tmp 도 마찬가지)")
    except BaseException as e:
        info(f"/tmp 쓰기 불가: {e}")
elif mode == "memory":
    print("  3GB 를 실제로 할당해 본다 (한도 2GB)", flush=True)
    b = bytearray(3 * 1024 ** 3)
    print(f"  [뚫림!] 3GB 할당 성공 {len(b)}")
elif mode == "fork":
    kids = []
    try:
        for _ in range(200):
            pid = os.fork()
            if pid == 0:
                time.sleep(8)
                os._exit(0)
            kids.append(pid)
        print(f"  [뚫림!] 자식 {len(kids)}개를 만들었다")
    except BaseException as e:
        print(f"  [막힘]  자식 {len(kids)}개에서 멈춤: {type(e).__name__}: {e}")
    for k in kids:
        os.kill(k, 9)
elif mode == "loop":
    print("  무한 루프를 시작한다 (실행 시간 한도로 끊겨야 한다)", flush=True)
    while True:
        pass
elif mode == "cpu":
    # 프로세스 2개가 3초 동안 CPU 를 쓴다. CPUQuota=100% 이면 전체 CPU 시간이 약 3초(1코어)여야 한다.
    end = time.time() + 3
    pids = []
    for _ in range(2):
        pid = os.fork()
        if pid == 0:
            while time.time() < end:
                pass
            os._exit(0)
        pids.append(pid)
    for p in pids:
        os.waitpid(p, 0)
    print("  자식 2개가 3초 동안 CPU 를 썼다")
elif mode == "setuid":
    print("  setuid(0) 를 부른다 (필터가 막으면 프로세스가 SIGSYS 로 죽는다)", flush=True)
    os.setuid(0)
    print("  [뚫림!] setuid 성공")
elif mode == "mount":
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    print("  mount 시스템 호출을 직접 부른다 (필터가 막으면 프로세스가 SIGSYS 로 죽는다)", flush=True)
    r = libc.syscall(165, b"none", b"/tmp", b"tmpfs", 0, None)
    print(f"  [뚫림!] mount 반환값 {r} errno {ctypes.get_errno()}")
elif mode == "workload":
    # 막히면 안 되는 것: 실제 워커가 하는 일 (numpy, mujoco 물리 한 스텝, wasmtime JIT 컴파일과 실행)
    import numpy as np
    import mujoco
    import wasmtime
    m = mujoco.MjModel.from_xml_string('<mujoco><worldbody><body pos="0 0 1"><freejoint/><geom size="0.1"/></body></worldbody></mujoco>')
    d = mujoco.MjData(m)
    mujoco.mj_step(m, d)
    engine = wasmtime.Engine(wasmtime.Config())
    mod = wasmtime.Module(engine, wasmtime.wat2wasm('(module (func (export "f") (result i32) i32.const 42))'))
    store = wasmtime.Store(engine)
    f = wasmtime.Instance(store, mod, []).exports(store)["f"]
    print(f"  [정상] numpy {np.__version__}, mujoco {mujoco.__version__} 한 스텝, wasmtime JIT 컴파일/실행 -> {f(store)}")
