# sdk/ - 모델 번들과 샌드박스 러너

참가자가 만든 모델을 **번들**로 포장하고, 서버와 같은 샌드박스에서 시험하고, 서버의 경기 워커가 같은 코드로 실행한다. 설계와 결정은 [docs/MODEL_INTERFACE.md](../docs/MODEL_INTERFACE.md).

담당은 클라이언트 PC다. **서버 PC가 `sdk.runner`를 가져다 쓰므로** ABI, 한도, 번들 형식을 바꾸면 `docs/collab/`으로 알린다.

## 구성

| 파일 | 역할 |
|---|---|
| `bundle.py` | 번들(zip) 읽기·쓰기. 남이 올린 파일을 안전하게 읽는다. manifest 검사, MLP → `data.bin`, 모델 세대 표시(`generation`, `bump_generation`) |
| `runner.py` | wasmtime 샌드박스 실행: `PolicyRunner`, `Limits`, `load`, `trial_run` |
| `cli.py` | `python -m sdk pack-npz` / `check` |
| `core.wasm` | 미리 빌드한 신경망 실행 코어 (2.4KB). 소스는 `nn_core/`. `core.wasm.sha256`이 같이 있다 |
| `nn_core/` | 코어의 Rust 소스 (`no_std`, 의존성 없음) |
| `test_*.py` | 단위 테스트 |

## 사용법 (참가자)

저장소 루트에서 한다. **Python 3.12 이상**(고정한 `numpy==2.5.5`가 3.12 이상을 요구해서 3.11에서는 설치되지 않는다). 시험은 이 PC의 3.12.3에서 했고, 서버 PC의 Python 3.14.4에서도 `sdk` 단위 테스트 102개가 모두 통과했다(S-6). 읽기 전용으로 배포된 폴더에서도 돌 수 있어야 하므로 시험은 저장소 파일을 고치지 않는다.

```
py -3.12 -m venv .venv                                   # 리눅스는 python3 -m venv .venv
.venv\Scripts\python -m pip install -r sdk\requirements.txt

.venv\Scripts\python -m sdk pack-npz weights.npz model.mmb --name 내모델   # 가중치 -> 번들
.venv\Scripts\python -m sdk check model.mmb                                # 서버와 같은 샌드박스에서 시험
```

`weights.npz`에는 이 이름으로 numpy 배열을 담는다.

| 이름 | 내용 |
|---|---|
| `W0`, `b0`, `W1`, `b1`, ... | 레이어 k의 가중치 `Wk`(**(출력, 입력)** 모양)와 편향 `bk` |
| `activations` | 레이어별 활성화 문자열 배열. `identity`, `tanh`, `relu`, `sigmoid` 중에서 |
| `obs_mean`, `obs_std` | (선택) 관측 정규화. 코어가 `(obs - mean) / std`를 먼저 계산한다. 둘 다 있어야 한다 |

```python
import numpy as np
np.savez("weights.npz",
         W0=w0, b0=b0, W1=w1, b1=b1,                       # 예: 관측 29 -> 은닉 64 -> 행동 8
         activations=np.array(["tanh", "tanh"]))
```

PyTorch의 `nn.Linear`는 `weight`가 `(출력, 입력)` 모양이라 그대로 `Wk`로 쓰면 된다. 다만 **이 PC에 PyTorch가 없어서 PyTorch에서 내보내는 예시는 시험하지 않았다.**

`check`는 무작위 관측으로 200스텝을 돌려 스텝당 최대 연산량(경기 한도 대비 %, 등록 기준 대비 %)과 NaN/무한대 여부를 알려 준다. 통과하지 못하면 이유를 알려 준다. (업로드는 아직 없다)

**대표 모델 등록 기준** (사용자 결정, 서버 PC의 제안을 따름): 이 시험에서 스텝당 연산량이 **1,000,000을 넘으면** 대표 모델로 등록할 수 없다(`runner.check_upload`가 `too_heavy`를 올리고, `check`도 같은 기준으로 거부한다). 경기 중 한도(5,000,000)보다 엄격해서 무거운 모델을 등록 단계에서 거른다. 실측(이 PC): 입력 38, 출력 10의 MLP에서 64×64는 약 9만, **256×256은 약 86만으로 통과**, 280×280은 약 101만이고, 300×300은 약 115만으로 거부된다. 즉 은닉층 두 개 기준으로 약 275×275가 경계다.

## 신경망 코어 (`data.bin` 형식)

모두 little-endian, 4바이트 정렬. 이 형식은 `bundle.mlp_data`가 만들고 `nn_core/src/lib.rs`가 읽는다.

```
헤더 32바이트  magic "MMN1", version(=1), total_len, obs_dim, act_dim, n_layers, flags, reserved(=0)
               flags bit0 = 관측 정규화 있음 -> f32 mean[obs_dim], f32 inv_std[obs_dim] 가 헤더 바로 뒤
레이어 x n     u32 type(=0 dense), u32 in, u32 out, u32 activation, f32 W[out][in] (행 우선), f32 b[out]
               activation: 0 identity, 1 tanh, 2 relu, 3 sigmoid
```

한계: 차원 1024, 레이어 16개, `data.bin` 8 MiB. 코어는 `init`에서 구조를 전부 검사하고 오류 코드를 돌려준다(1 magic, 2 version, 3 길이, 4 차원/개수, 5 레이어 연결, 6 지원하지 않는 종류, 7 잘림, 8 남는 바이트).
`exp`/`tanh`를 직접 구현해서(표준 라이브러리 없음) 어느 PC에서든 결과가 같다. numpy와 대조한 오차는 `tanh`/`sigmoid` 2e-6 미만이다.

## 샌드박스가 보장하는 것과 보장하지 않는 것

`runner.py`가 보장하는 것 (모두 `test_runner.py`로 시험함):

- 가져오기(import)를 요구하는 모듈은 실행하지 않는다. 모델은 파일, 네트워크, 시계, 난수에 닿을 수 없다.
- 호출마다 연산량(fuel)을 채워 주고 다 쓰면 트랩. 인스턴스화와 `init`, `start` 함수의 무한 루프도 끊긴다.
- 메모리는 한도(64 MiB)까지만. 한도를 넘게 선언한 모듈은 거부하고, 증가 요청은 거부된다.
- 스레드, relaxed-SIMD, memory64 등은 꺼져 있다. NaN은 정규화한다.
- 모델이 낸 행동은 믿지 않는다. NaN/무한대는 0으로(위반 횟수 기록), 범위는 [-1, 1]로 자른다.
- ABI 검사: 필수 내보내기와 시그니처, 차원이 manifest와 같은지, 포인터가 메모리 안이고 정렬됐는지.

**보장하지 않는 것**:

- **OS 수준 격리는 이 코드의 일이 아니다.** 서버에서는 이 러너를 별도 워커 프로세스에서, 일반 권한·네트워크 없음·메모리/CPU/시간 한도를 걸고 돌려야 한다 (런타임 자체의 버그에 대비).
- 벽시계 시간 한도는 이 코드에 없다. 연산량이 시간을 충분히 묶는다는 측정이 있지만(5,000,000을 다 쓰는 데 약 0.1~8ms), 악의적인 모델 하나가 경기 1판에 약 8~12초를 더 쓸 수는 있다. **경기 한 판의 벽시계 한도는 워커가 건다: 60초**(사용자 결정, 워커의 기본값 `--match-wall`). 넘으면 그 경기는 결과 없이 중단한다(`run_race(should_stop=...)`). 자세한 것은 [MODEL_INTERFACE.md](../docs/MODEL_INTERFACE.md)의 "최악의 경우".
- 연산량 한도 값(5,000,000 등)은 제안이다. 등록 기준(1,000,000)과 경기 벽시계 한도(60초)는 사용자가 정했다.

| 한도 | 값 | 참고 |
|---|---|---|
| 대표 모델 **등록** 기준: 스텝당 연산량 | 1,000,000 이하 | 업로드 시험(`trial_run`)에서 잰다. 넘으면 등록 거부 |
| 스텝당 연산량 (경기 중) | 5,000,000 | 신경망 코어는 MAC 1번에 약 10.6~14.2 -> MAC 약 35만~47만. 29→256→256→8(MAC 7.5만)은 약 83만 |
| `init` 연산량 | 100,000,000 | |
| 메모리 | 64 MiB | 신경망 코어는 약 9.1 MiB를 선언한다 |
| 번들 | 16 MiB (`policy.wasm` 8, `data.bin` 8) | |

## 코어를 다시 빌드하려면

보통은 필요 없다. 빌드한 `core.wasm`이 저장소에 있다. 소스(`nn_core/src/lib.rs`)를 고쳤을 때만 한다. Rust가 필요하고 툴체인 버전은 `nn_core/rust-toolchain.toml`이 고정한다(1.100.0).

```
python sdk/nn_core/build.py        # sdk/core.wasm 과 sdk/core.wasm.sha256 을 만든다
python -m unittest discover -s sdk
```

`core.wasm`은 읽을 때마다 `core.wasm.sha256`과 대조한다. 다르면 번들을 만들지 않고 알려 준다. (빌드 결과를 우연히 바꾸는 것을 막으려는 것이지, 보안 경계는 아니다. 사용자는 어떤 WASM이든 올릴 수 있고 샌드박스가 막는다)
이 PC에서 다른 경로에 clone해 다시 빌드해도 바이트까지 같은 해시가 나왔다(같은 Rust 1.100.0). 다른 PC나 다른 OS에서 같은지는 확인하지 못했다.

## 테스트

```
python -m unittest discover -s sdk        # 102개. wasmtime, numpy 필요
```
