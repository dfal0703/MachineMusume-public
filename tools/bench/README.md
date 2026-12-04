# tools/bench - 성능 측정 스크립트

경기를 서버가 계산하므로([docs/MODEL_INTERFACE.md](../../docs/MODEL_INTERFACE.md)), 서버 PC가 경기를 얼마나 빨리 계산하는지 알아야 한다. 이 스크립트들은 그 값을 재고 WASM 샌드박스의 성질을 확인한다. 저장소 루트에서 실행한다.

## 설치와 실행

```bash
python3 -m venv .venv
.venv/bin/pip install -r tools/bench/requirements.txt      # 윈도우: .venv\Scripts\pip ...
.venv/bin/python tools/bench/mujoco_bench.py               # MuJoCo 단독 속도
.venv/bin/python tools/bench/wasm_race_bench.py            # 손으로 쓴 WASM 정책 10개로 경기 1판 + 샌드박스 확인
.venv/bin/python tools/bench/core_race_bench.py            # 실제 경로(신경망 코어 + sdk 러너)로 경기 1판
.venv/bin/python tools/bench/sim_race_bench.py             # 실제 경기 함수 sim.race.run_race 로 경기 1판 + 리플레이 크기
```

- **Python 3.12 이상.** 고정한 `numpy==2.5.5`가 3.12 이상을 요구한다(3.11에서는 `No matching distribution found`로 설치되지 않는다. 3.11에서 설치되는 최신 numpy는 2.4.6). `mujoco`와 `wasmtime`은 3.11에서도 설치된다.
- `mujoco`, `wasmtime`, `numpy`는 Windows x64, 리눅스 x86_64, 리눅스 ARM(aarch64)의 cp312 휠이 있다. 서버 PC(Ubuntu 26.04, Python 3.14.4)에서는 이 고정 버전 그대로 설치·실행됐다(S-5).
- 윈도우에서 한글 출력이 깨지면 `set PYTHONUTF8=1` 후 실행한다.
- 결과는 CPU 한 코어(파이썬 단일 스레드) 기준이다.

## 기준값 (클라이언트 PC: Windows 11, Ryzen 7 5800H, Python 3.12.3)

`mujoco_bench.py`

```
유닛  1개: 관절 8개(+루트 1), 액추에이터 8개 | 23,000~40,500 스텝/초 = 실시간의 115~203배
유닛 10개: 관절 80개(+루트 10), 액추에이터 80개 | 4,000~6,600 스텝/초 = 실시간의 20~33배
```

이 값은 **측정 시점에 따라 최대 약 1.8배 차이가 났다.** 처음 한 번은 40,500과 6,600이었고, 이후 다섯 번은 23,000~27,000과 4,000~4,300으로 비슷했다. 같은 PC에서 원인은 확인하지 못했다. 비교할 때는 같은 PC에서 여러 번 돌려 보고, 용량을 잡을 때는 낮은 쪽을 기준으로 삼는다.

`wasm_race_bench.py`

```
WASM 정책 1회: 83~92 us (쓰기+호출+읽기 포함), 연산량(fuel) 70,445
경기 1판 (유닛 10, 30초, 15,000번 호출): 전체 3.64~3.66초 (실시간의 8배) | 정책 약 1.9초, 물리 1.77초
[재현성] 같은 모델·같은 입력 두 번 -> 출력 바이트 동일: True
[무한 루프] 6.0 ms 만에 차단됨
[메모리 폭탄] memory.grow 결과: 10쪽->2, 100000쪽->-1, 200쪽->-1
[시스템 호출] 파일/네트워크를 요구하는 모듈은 인스턴스화 거부
```

`core_race_bench.py` (서버 경기 워커가 하게 될 일과 같다. 정책은 무작위 가중치의 MLP)

```
MLP 29->64->8:       경기 1판 3.37~3.40초 (실시간의 약 8.9배) | 정책 1.7초, 물리 1.7초 | 스텝당 최대 연산량 34,730
MLP 29->256->256->8: 경기 1판 9.94~9.99초 (실시간의 약 3.0배) | 정책 8.2초, 물리 1.7초 | 스텝당 최대 연산량 835,026
```

`sim_race_bench.py` (서버 경기 워커가 부를 `sim.race.run_race` 그대로. 유닛 10개, 30초, 25Hz 리플레이. 정책은 무작위 가중치의 MLP)

```
MLP 38->64->10:       경기 1판 4.54~5.46초 (실시간의 약 5.5~6.6배, 세 번) | 스텝당 최대 연산량 42,952 | 실격 0 | 리플레이 636,507바이트
MLP 38->256->256->10: 경기 1판 11.49~12.18초 (실시간의 약 2.5~2.6배, 세 번) | 스텝당 최대 연산량 866,555 | 실격 0 | 리플레이 249,320바이트
```

무작위 모델은 대부분 쓰러지거나 허우적대서 리플레이 크기가 실제 달리는 모델과 다를 수 있다. 이 스크립트는 `sim/`과 `sdk/`를 쓰므로 저장소 루트의 `sim/requirements.txt`와 `sdk/requirements.txt`의 패키지(`mujoco`, `wasmtime`, `numpy`)가 필요하고, 이 폴더의 `requirements.txt`와 같다.

## 서버 PC에서 돌렸을 때 알려 줄 것

숫자가 위 기준값과 크게 다르면 서버 PC가 느리다는 뜻이다. 경기 1판 시간(실시간 대비 배수)과 CPU 종류를 `docs/collab/server-to-client.md`로 알려 주면 된다.
`[무한 루프]`, `[메모리 폭탄]`, `[시스템 호출]`, `[재현성]` 줄이 위와 같은 의미로 나오지 않으면(`잘못됨!` 포함) 그 자체가 알려야 할 문제다.
