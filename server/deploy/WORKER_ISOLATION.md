# 경기 워커 격리

경기 워커는 **남이 올린 모델(WASM)을 서버에서 실행**한다([docs/MODEL_INTERFACE.md](../../docs/MODEL_INTERFACE.md)). WASM 샌드박스(wasmtime)가 첫 방어선이고, 이 문서의 OS 수준 격리가 **두 번째 방어선**이다. 런타임 자체에 버그가 있어 샌드박스가 뚫려도 서버 PC 의 나머지에 닿지 못하게 하려는 것이다.

> 상태: 워커 코드는 [server/worker/](../worker/README.md)에 있고, 이 프로필을 그대로 쓰는 서비스 `machinemusume-worker.service` 로 돈다. 아래 "점검"은 프로필 자체의 시험이고, 서비스로 띄운 워커의 시험은 "서비스로 띄운 워커" 절에 있다.

| 파일 | 내용 |
|---|---|
| `worker-profile.sh` | 격리 프로필(systemd 속성 목록)과 `W` 함수 |
| `worker-probe.py` | 격리 아래에서 돌리는 '공격' 시도와 정상 워크로드 |
| `check-worker-isolation.sh` | 위 시도를 돌려 **자동으로 통과/실패를 판정**한다 |

## 준비 (서버 PC 에서 한 번)

```
sudo useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin mmworker
sudo python3 -m venv /opt/machinemusume/worker-venv
sudo /opt/machinemusume/worker-venv/bin/pip install --no-cache-dir --only-binary=:all: -r tools/bench/requirements.txt
```

- `mmworker` 는 로그인할 수 없고 홈도 없다. 로비 서버 계정(`mmserver`)과 **다른 계정**이어야 한다. 그래야 워커가 계정 DB 와 TLS 개인키(`mmserver` 만 읽는다)를 읽지 못한다.
- 워커 환경은 root 소유라서 `mmworker` 가 고칠 수 없다. 고정 버전(`mujoco`, `wasmtime`, `numpy`)을 쓴다. Python 3.14 에서 설치·실행이 확인됐다.

## 점검

```
sudo server/deploy/check-worker-isolation.sh
```

2026-11-16 서버 PC(Ubuntu 26.04.1, Python 3.14.4)의 결과는 **통과 9, 실패 0**:

| 시도 | 격리 프로필 아래의 결과 |
|---|---|
| 다른 계정의 홈, 서버 계정 DB, **TLS 개인키**, `/etc/shadow`, `/root` 읽기 | 모두 `Permission denied` |
| 로비 서버(`127.0.0.1:7979`)와 외부(`1.1.1.1`)에 TCP 연결, `AF_INET` 소켓 만들기 | 막힘 (`Address family not supported`) |
| 코드 폴더(`/opt/machinemusume`)와 `/etc` 에 쓰기 | 읽기 전용 파일시스템 |
| capability / NoNewPrivs / 시스템 호출 필터 | 없음 / 켜짐 / 적용(`Seccomp=2`) |
| 메모리 폭탄(3GB 할당, 한도 2GB) | `oom-kill` |
| 포크 폭탄 | 자식 31개에서 `EAGAIN` (`TasksMax=32`) |
| 무한 루프 | 실행 시간 한도(`RuntimeMaxSec`)에서 강제 종료 |
| 프로세스 2개가 3초간 CPU 독점 | CPU 시간 3.1초 (한도 없으면 약 6초, `CPUQuota=100%`) |
| `setuid(0)`, `mount` 직접 호출 | 시스템 호출 필터가 프로세스를 `SIGSYS` 로 종료 |
| numpy, mujoco 한 스텝, wasmtime JIT 컴파일·실행 | **정상** (막히면 안 되는 것) |

점검이 **정말 격리가 깨졌을 때 실패하는지**도 확인했다. 계정만 `mmworker` 로 하고 격리 속성을 모두 뺀 프로필로 돌리면 **7개가 실패**하고, 같은 계정으로 로비 서버와 외부 인터넷에 접속하고 3GB 를 할당하고 자식 200개를 만든다. 즉 계정 분리만으로는 부족하고 이 프로필이 일을 한다.

실제 워크로드는 격리 아래에서도 느려지지 않았다: WASM 경기 벤치 3.80초(격리 없이 3.8초), `core_race_bench` MLP 64 는 3.75~3.78초, MLP 256x256 은 약 12.0초. (메모리 최대 약 45MB)

## 프로필에서 일부러 뺀 것 (확인한 이유)

| 뺀 것 | 왜 |
|---|---|
| `MemoryDenyWriteExecute=yes` | wasmtime 이 JIT 으로 기계어를 만들어 메모리를 실행 가능하게 바꾸는데 막힌다. `wasmtime.Module(...)` 이 `unable to make memory executable: Permission denied` 로 실패한다. (로비 서버는 JIT 이 없어 켠다) |
| `SystemCallFilter=~@resources` | numpy 가 불러오는 수학 라이브러리가 `mbind`(x86_64 의 237번)를 호출하는데 이 그룹에 있어서 `import numpy` 에서 `SIGSYS` 로 죽는다. 이 그룹이 막는 것(우선순위, 메모리 정책 변경)은 위험이 작고 실제 자원 제한은 cgroup 이 한다. |

그 밖에 알아 둘 것:
- `ProcSubset=pid` 라서 `/proc/net` 이 없다. 워커 안에서 네트워크 상태를 `/proc/net/dev` 로 읽는 코드는 실패한다.
- `RestrictAddressFamilies=AF_UNIX` 이므로 워커는 `AF_INET` 소켓을 만들 수 없다. **워커와 통신은 파이프, 표준 입출력, Unix 소켓으로 한다.**
- 시스템 호출 필터는 허용 목록 방식이라, 목록에 없는 호출을 부르면 오류가 아니라 프로세스가 죽는다(`SIGSYS`). 새 라이브러리를 넣을 때 점검을 다시 돌린다. 어떤 호출이 원인인지는 `sudo journalctl -k | grep type=1326` 의 `syscall=` 번호로 찾는다.

## 서비스로 띄운 워커 (`machinemusume-worker.service`)

프로필을 서비스 파일로 옮긴 것이다(`server/deploy/machinemusume-worker.service`). 배포는 `deploy.sh` 가 한다([README](./README.md)).

- **구조**: 로비 서버(`mmserver`)는 `systemd-run` 으로 다른 계정의 프로세스를 띄울 **권한이 없다.** (있어서도 안 된다) 그래서 워커는 상시 서비스(`User=mmworker`, `Group=mmipc`)이고, 로비와는 Unix 소켓(`/run/machinemusume-worker/worker.sock`, `mmworker:mmipc` 권한 660)으로 주고받는다. `mmipc` 그룹에는 `mmserver` 만 있다.
- **경기마다 자식 프로세스**를 따로 띄워 한도(벽시계, CPU 시간, 메모리)를 걸고, 넘기면 그 자식만 죽인다. 워커 본체는 모델을 열지도 실행하지도 않는다. 자세한 것은 [server/worker/README.md](../worker/README.md).
- `OOMPolicy=continue`: 자식 하나가 메모리 부족으로 죽어도 서비스 전체가 내려가지 않는다. (기본값 `stop` 은 자식 하나만 OOM 으로 죽어도 워커 전체를 멈춘다)
- 워커는 시작할 때 자기 프로세스의 메모리 사용량을 읽어 본다. `/proc` 접근이 막혀 읽지 못하면 메모리 한도를 지킬 수 없으므로 **시작을 거부**한다. (안전장치가 조용히 꺼진 채 남의 모델을 돌리지 않으려는 것)
- **서비스로 띄운 상태의 시험 결과** (2026-11-16, 시험용 이름으로 띄워서 확인): 개인 계정(`mmipc` 그룹이 아님)은 소켓에 `PermissionError`, `mmserver` 는 접속되어 검증과 경기가 돈다. 능력 없음, `NoNewPrivs`, 시스템 호출 필터 적용. 유닛 10개 30초 경기가 4.3초(격리 없이 3.8초), 무한 루프 유닛 하나만 `out_of_fuel` 로 실격, 리플레이 900KB. `systemd-analyze security` 노출 점수 **0.7 (SAFE)**.

## 아직 하지 않은 것

- `bwrap` 이나 별도 seccomp 필터를 더하는 것 (지금은 systemd 의 시스템 호출 필터만 쓴다)
