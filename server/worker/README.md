# server/worker/ - 경기 워커

남이 올린 모델(WASM)을 서버에서 실행해 **업로드를 검증**하고 **경기를 끝까지 계산**하는 서비스. 설계는 [docs/MODEL_INTERFACE.md](../../docs/MODEL_INTERFACE.md), 모델 실행 자체는 `sdk/runner.py`(클라이언트의 로컬 시험과 같은 코드)가 한다. 이 폴더는 그 바깥을 맡는다: **작업 수명주기, 자원 한도, 프로세스 격리, 로비와의 통신.**

> 상태: 워커 서비스와 로비용 클라이언트(`server/worker_client.py`)가 있고 시험했다. 경기는 클라이언트 PC 가 만든 **`sim/`(`sim.rules.run_room_race`: 방 규칙과 봇을 포함해 `sim.race.run_race` 를 부른다)** 를 그대로 부른다. **로비 서버가 이 워커를 부른다**: 대표 모델 업로드의 검증(`validate_bundle`)과 사설 방의 경기(`run_match`). 로비 쪽 규칙은 `server/lobby.py`, 호출은 `server/machine_server.py`.

## 구성

| 파일 | 내용 |
|---|---|
| `worker_main.py` | 서비스 본체. Unix 소켓에서 요청을 받고, 작업마다 자식 프로세스를 띄워 감시한다. **모델을 열지도 실행하지도 않는다** |
| `job_child.py` | 자식 프로세스. 작업 하나를 실행하고 끝난다 (여기서 모델이 실제로 돈다) |
| `jobs.py` | 작업 로직(순수 함수): `validate_bundle`, `run_match`. 경기 규칙은 `sim/`, 모델 실행은 `sdk/` 에 맡기고 요청 검증, 설정 변환, 벽시계 한도, 사용자 이름 붙이기를 한다 |
| `testbundles.py` | 시험용 모델 번들(정상, 무한 루프, NaN, 트랩...) |
| `requirements.txt` | 워커 환경의 고정 의존성 (클라이언트의 `sdk/`, `tools/bench/` 와 같은 버전이어야 한다. 시험이 대조한다) |
| `../wproto.py` | 로비 <-> 워커 통신 틀 (JSON 헤더 + 이진 blob). 표준 라이브러리만 |
| `../worker_client.py` | 로비가 워커를 부르는 클라이언트. 표준 라이브러리만 |

## 요청과 응답

한 연결에서 요청 -> 응답을 이어서 보낼 수 있다. 메시지 형식은 `wproto.py` 머리말.

| 요청 | 내용 | 응답 |
|---|---|---|
| `validate_bundle` | blob 1개(번들), 선택 `sim` | `{"type":"result","ok":true,"report":{name, obs_dim, act_dim, steps, max_fuel_per_step, violations, bundle_bytes, fingerprint, generation}}` 또는 `ok:false` + `error:{source, code, message}` |
| `run_match` | `spec:{seed, config, replay_hz, options:{kind, models_per_player, bots}}`(모두 선택), `units:[{user, slot, blob}]`(`slot` 은 선택, 기본 1) + 번들 blob 들 | 결과 요약 + blob 1개(리플레이). 요약은 아래 |
| `status` / `ping` | | 동시 실행/대기 수 / `pong` |

`spec.config` 는 `sim.arena.ArenaConfig` 의 항목(`duration`, `track_length`, `weather`, `lane_width`, `first_obstacle_x`, `obstacle_gap/height/depth`)이다. 알 수 없는 항목과 `sim` 이 정한 상한(시간 120초, 트랙 1000m)을 넘는 값은 `bad_request`. `spec.options` 는 `sim.rules.RoomOptions` 의 방 옵션이다(봇은 `units` 가 아니라 여기에 있고 **사람의 모델 뒤에** 붙는다). 유닛(사람의 모델)은 0~32개(봇만 있는 방), 사람과 봇을 합해 1~32개이고, **요청 순서가 라인 번호**다.

`run_match` 결과 요약은 `sim.race.RaceResult.to_dict()` 에 방 규칙의 정보를 붙인 것이다: `units[i]` = `{lane, name, user, slot, bot_id, distance, finished, finish_time, dq, dq_message, dq_time, violations, max_fuel}`(`name` 은 라인 이름: 사람은 아이디, 한 사람이 둘 이상 내면 `아이디#칸`, 봇은 봇 이름. `user`/`slot` 은 주인과 대표 모델 칸이고 봇이면 `""`/`0`, `bot_id` 는 사람이면 `""`), `ranking`(순위대로 라인 번호), `time_used`, `config`, `options`, `seed`, 그리고 워커가 더하는 `replay_bytes`, `wall_seconds`. 필드의 뜻과 실격·순위 규칙(**임시**)은 `sim/README.md`.

**번들이 규칙에 어긋나거나 모델이 트랩하는 것은 오류가 아니라 결과다.** 검증은 `ok:false` 와 이유, 경기는 그 유닛의 실격(`dq` 에 `out_of_fuel` 같은 사유 코드, 경기는 계속된다)이다. 사용자에게 이유를 보여 줘야 하기 때문이다. `error` 만 있는 실패는 작업 자체가 못 돈 경우다.

| 오류 코드 | 의미 |
|---|---|
| `bad_request`, `unknown_type`, `unknown_sim` | 요청이 잘못됐다 |
| `queue_full` | 동시 실행 수와 대기열이 모두 찼다 |
| `match_timeout` | 경기 계산이 벽시계 한도를 넘었다 (자식이 스스로 알렸다. 결과를 내지 않는다) |
| `worker_timeout` | 자식이 응답하지 않아 한도 + 여유 시간 뒤에 강제로 종료했다 |
| `memory_limit` | 자식의 메모리(RSS)가 한도를 넘어 강제로 종료했다 |
| `cpu_limit`, `worker_killed`, `worker_crashed` | 자식이 CPU 시간 한도를 넘었거나, 강제로 종료됐거나, 비정상 종료했다 |
| `result_too_large` | 결과가 한도를 넘었다 |
| `forbidden` | 허용되지 않은 계정의 접속 |
| `bad_frame`, `bad_json`, `bad_blobs`, `too_large`, `closed` | 통신 규칙 위반 |
| `internal_error` | 자식이 예상하지 못한 오류로 끝났다 (진단은 워커 로그) |

## 한도 (기본값, 시험하며 조정)

| 한도 | 기본값 | 근거 |
|---|---|---|
| 동시에 도는 작업 | 2 | 이 PC 는 물리 코어 2개. 3판부터 판당 시간이 늘기 시작한다 (S-5) |
| 대기열 | 8 | |
| 경기 한 판의 벽시계 | 60초 | 정상 최대급 모델(MLP 256x256)이 이 PC 에서 12초. 악의적 최악은 100초 이상(추정) |
| 업로드 검증의 벽시계 | 30초 | |
| 자식의 메모리(RSS) | 768MB | 정상 경기는 약 45MB |
| 자식의 CPU 시간 | 벽시계 한도 + 10초 | |
| 스텝당 연산량 | 5,000,000 | `sdk.runner.Limits` 의 제안값 |
| 요청/결과 크기 | 64MiB, 번들 16MiB | |

한도는 `worker_main.py` 의 옵션이다 (`--max-concurrent`, `--queue-max`, `--match-wall`, `--validate-wall`, `--rss-mb`, `--grace`).

## 방어가 겹치는 구조

1. **WASM 샌드박스** (`sdk.runner`): 가져오기 없음, 연산량 한도, 메모리 한도.
2. **경기 안의 확인** (`jobs.py`): 제어 스텝마다 `should_stop` 으로 벽시계를 확인하고(넘으면 `run_race` 가 스스로 `RaceCancelled`), 모델이 트랩하면 그 유닛만 실격.
3. **자식 프로세스**: 작업마다 새로 띄운다. CPU 시간 한도(`RLIMIT_CPU`), 코어 덤프 끔, OOM 점수를 올려 메모리가 모자랄 때 본체보다 먼저 죽게 한다. 결과 전용 파일 디스크립터를 따로 복제해 라이브러리가 표준 출력에 찍는 잡음이 결과를 깨지 못하게 한다.
4. **워커 본체의 감시**: 벽시계 한도 + 여유를 넘기면 강제 종료, 메모리(RSS)를 0.25초마다 확인, 요청한 쪽이 연결을 끊으면 자식 종료, 소켓에 접속한 계정 확인.
5. **OS 수준 격리** (systemd): 전용 계정, 네트워크 없음, 읽기 전용 파일시스템, 시스템 호출 필터, cgroup 한도. [server/deploy/WORKER_ISOLATION.md](../deploy/WORKER_ISOLATION.md).

## 경기 규칙은 `sim/` 의 것이다

관측·행동 형식(관측 38, 행동 10, 50Hz), 실격 기준, 순위, 리플레이 형식(`sim.replay`)은 클라이언트 PC 가 만든 `sim/` 이 정하고, 모두 **임시**다(`sim/README.md`). 워커는 `sim.rules.run_room_race`(방 규칙: 개인당 출전 모델 수, 봇. 안에서 `sim.race.run_race` 를 부른다)를 부르고 그 결과를 그대로 돌려줄 뿐 규칙을 알지 못한다. 방 규칙을 어기면 규칙의 오류 코드(`too_many_models`, `unknown_bot`, `bad_slot`...)를 요청 오류(`error.code`)로 돌려준다. `sim` 의 계약 상수(`sim.INTERFACE_VERSION`, `OBS_DIM`, `ACT_DIM`)가 바뀌면 업로드 검증(`validate_bundle`)도 같이 달라진다.

- 업로드 검증은 번들의 `interface`, `obs_dim`, `act_dim` 이 경기와 같은지 본다(다르면 `ok:false`, `interface_mismatch` / `dim_mismatch`). 시험 실행에서 잰 **스텝당 연산량이 1,000,000 을 넘으면 `too_heavy` 로 거절**한다(`sdk.runner.check_upload`, 사용자 결정. 경기 중의 한도 5,000,000 과는 별개의 등록 기준). 보고서의 `fingerprint` 는 `sim.rules.model_fingerprint`(모델 본체와 데이터의 해시, 이름과 세대는 안 봄)의 16진수이고 로비가 같은 모델의 중복 출전을 막는 데 쓴다. `generation` 은 번들에 적힌 세대 표시(검증하지 않는다)다. 경기 중에도 `run_race` 가 같은 확인으로 그 유닛을 시작할 때 실격시킨다.
- **경기 전체의 벽시계 한도는 `run_race` 의 `should_stop`** 으로 건다(`lambda: time.monotonic() > deadline`, 제어 스텝마다 = 경기 시간 0.02초마다 확인): 넘으면 `run_race` 가 자기 반복문에서 `RaceCancelled` 를 올리고 워커는 `match_timeout` 을 돌려준다. 결과는 내지 않는다.
  이 방식은 이전의 `SIGALRM` 방식(v0.2.0)이 겪은 문제가 구조적으로 없다: 예외가 모델 실행 안(`sdk.runner` 의 `except Exception`)을 지나지 않으므로 유닛 실격으로 둔갑하지 않고, `wasmtime` 소멸자(`__del__`)에서 삼켜지지 않고, 주 스레드가 아니어도 되고, 신호를 쓰지 않는다. 지연은 최대 한 제어 스텝의 계산 시간(유닛 10개가 연산량 한도를 끝까지 써도 약 80ms)이다. 번들 읽기와 인스턴스화는 확인 전에 끝나지만 크기(16MiB)와 `init` 연산량으로 묶여 있다. 그래도 **본체의 강제 종료(`worker_timeout`)는 마지막 방어선으로 그대로 둔다.**

## 리플레이

`sim.replay.Replay` 형식이다(`Replay.from_bytes`). 유닛 10개, 30초, 25Hz 경기가 약 64만 바이트라서 클라이언트 <-> 로비의 프레임 한도(64KiB)를 넘는다. 로비는 이것을 **보관했다가 구간 요청(`replay_get`)에 32KiB 씩 나눠 보낸다**([docs/PROTOCOL.md](../../docs/PROTOCOL.md)의 "경기와 리플레이"). 로비는 내용을 보지 않고, 크기 한도(16MiB)만 확인한다.

## 시험

워커 환경(`mujoco`, `wasmtime`, `numpy`)이 있어야 한다. 서버 PC 에서는:

```
/opt/machinemusume/worker-venv/bin/python -I -m unittest discover -s server/worker      # 작업 로직 + 서비스 (49개)
python3 -m unittest discover -s server                                                  # 통신 틀, 로비 클라이언트, 의존성 고정 대조 (표준 환경)
```

서비스 시험(`test_worker_service.py`)은 실제로 `worker_main.py` 를 띄우고, 자식을 가짜로 바꿔(`--child-script`, 시험용) 응답 없는 자식, 메모리를 먹는 자식, 죽는 자식, 느린 자식을 만든다. 한도, 대기열, 접속 끊김, 종료 신호, 계정 확인, 소켓 파일 처리를 확인한다.
의존성이 없는 환경(클라이언트 PC 의 Windows 등)에서는 `server/worker/` 시험이 건너뛰어진다. 워커는 리눅스 전용이다 (`/proc`, Unix 소켓, 프로세스 그룹).
