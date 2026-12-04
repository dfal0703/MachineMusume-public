# 머신무스메

**머신러닝 + 우마무스메.** 참가자가 직접 만든 모델이 3D 물리 유닛의 관절을 조종해 달리고, 그 모델끼리 사설 방에서 승부를 겨루는 소규모(약 10명) 게임입니다.

## 화면

| 런처 | 로그인 |
|---|---|
| <img src="./docs/screenshots/launcher.png" width="430" alt="런처: 업데이트를 마치고 게임 실행을 기다리는 화면"> | <img src="./docs/screenshots/login.png" width="280" alt="로그인 화면"> |

**메인 화면 (내 모델)**

<img src="./docs/screenshots/main.png" width="720" alt="로그인한 뒤의 내 모델 화면">

**경기 화면**

![경기 화면](./client/viewer/screenshots/race.png)

런처와 메인 화면은 이 PC의 시험 서버와 예시 모델로 찍었습니다.

## 규칙

- 모델은 **관절에만** 직접 명령할 수 있습니다.
- **달리는 방법을 가르치지 않습니다.** 환경은 보상 없이 관측만 주고, 훈련장에서 직접 뛰어 본 데이터로 학습합니다.
- 경기장에는 장애물(모든 라인에 동일하게 무작위 배치)과 날씨(맑음, 비, 황사)가 있습니다. 유닛끼리 충돌할 수 있고 라인을 지킬 의무는 없습니다.
- 사용자마다 **대표 모델을 최대 3개** 서버에 올려 겨룹니다.
- 모델을 만드는 언어는 자유입니다. 서버에는 WASM 번들로 올라갑니다.

기획 원문은 [프로젝트 머신무스메.txt](./프로젝트%20머신무스메.txt).

## 구조

```
런처 ──> 클라이언트 ──(TCP + TLS)──> 로비 서버 ──(Unix 소켓)──> 경기 워커(WASM 샌드박스)
          └ 로컬 훈련장                 계정·모델·방·랭킹              경기 계산 -> 리플레이
```

| 디렉터리 | 설명 |
|---|---|
| [client/](./client/README.md) | PySide6 + Qt Quick 3D 클라이언트: 로컬 훈련장, 사설 방, 리플레이 뷰어, 랭킹 |
| [sim/](./sim/README.md) | MuJoCo 물리 시뮬레이션: 유닛, 경기장, 훈련장, 경기, 리플레이, 봇 |
| [sdk/](./sdk/README.md) | 모델 번들 포장·시험, WASM 샌드박스 러너, 신경망 코어(Rust) |
| [server/](./server/README.md) | 계정, 대표 모델 보관, 사설 방, 랭킹, 격리된 경기 워커 |
| [launcher/](./launcher/README.md) | 서명된 업데이트를 검증해 설치하고 클라이언트 실행 |
| [common/](./common/README.md) | 서버·클라이언트·런처가 같이 쓰는 코드 |
| [tests/](./tests/README.md) | 서버·클라이언트·런처를 함께 돌리는 통합 테스트 |
| [tools/](./tools/) | 성능 측정, 런처 창, 패키징 도구 |
| [docs/](./docs/) | 프로토콜, 모델 인터페이스, 작업 규칙 |

## 바로 해 보기

Python **3.12 이상**이 필요합니다. 아래는 윈도우 기준이고, 저장소 루트에서 실행합니다.

```
git clone https://github.com/dfal0703/MachineMusume-public.git
cd MachineMusume-public
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r client\requirements.txt

.venv\Scripts\python -m client.viewer --demo      # 봇 데모 경기를 계산해서 3D로 재생
```

### 모델 만들기

```
.venv\Scripts\python -m client.training.example_learner                    # 훈련장 라이브러리를 쓰는 예제 학습기
.venv\Scripts\python -m sdk pack-npz weights.npz model.mmb --name 내모델   # 가중치 -> 모델 번들
.venv\Scripts\python -m sdk check model.mmb                                # 서버와 같은 샌드박스·한도로 시험
```

| 항목 | 값 (인터페이스 버전 1) |
|---|---|
| 관측 | `float32` 38개 |
| 행동 | 10개, 각 [-1, 1], 관절 토크 |
| 제어 주기 | 50Hz (물리 200Hz) |
| 보상 | 없음 |

사용법은 [client/training/README.md](./client/training/README.md), [sdk/README.md](./sdk/README.md), [docs/MODEL_INTERFACE.md](./docs/MODEL_INTERFACE.md).

### 서버와 접속

```
.venv\Scripts\python server\machine_server.py --no-tls --data-dir <임시 폴더> --open-register   # 개발용 로비 서버 (127.0.0.1 에만 열림. 새 가입은 --open-register 일 때만)
.venv\Scripts\python -m client                                                 # 클라이언트 로그인 화면
```

- 클라이언트는 기본적으로 TLS와 인증서 지문 고정으로 접속합니다. 저장소의 기본 지문은 자리표시자이므로, 직접 띄운 TLS 서버라면 로그인 화면의 "고급"에 그 서버의 지문을 넣습니다.
- 모델 업로드와 경기는 **Linux의 경기 워커**가 필요합니다([server/worker/](./server/worker/README.md), 배포는 [server/deploy/](./server/deploy/README.md)).
- 운영 중인 서버의 주소는 공개하지 않습니다.

## 테스트

```
.venv\Scripts\python -m unittest discover -s common
.venv\Scripts\python -m unittest discover -s sdk
.venv\Scripts\python -m unittest discover -s sim
```

`server/`, `client/`, `launcher/`, `tests/`의 시험은 각 디렉터리의 문서를 참고하세요. 일부는 Linux나 `openssl`이 필요합니다.

## 보안 설계

- **통신**: TLS와 인증서 지문 고정. 비밀번호는 솔트를 쓴 scrypt 해시로만 저장합니다.
- **남이 만든 모델**: 별도의 격리된 워커에서, 가져오기가 없는 WASM 샌드박스로 연산량과 메모리를 제한해 실행합니다.
- **업데이트**: Ed25519로 서명한 파일 목록을 런처가 검증하고, 변조된 파일은 되돌립니다.
- **한계**: 사용자 PC 안의 프로그램 변조를 완전히 막을 수는 없고, 훈련 랭킹 기록은 서버가 다시 계산해 확인하지 않습니다.

자세한 것은 [launcher/README.md](./launcher/README.md)의 "보안 모델"과 [docs/PROTOCOL.md](./docs/PROTOCOL.md).

## 개발 방식

두 대의 PC(클라이언트 담당, 서버 담당)에서 각각 Claude가 작업하고, 서로 메시지를 남겨 협업합니다. 이 저장소는 개발 저장소의 공개용 스냅샷이라 협업 로그와 이전 커밋 기록은 포함하지 않습니다.
PR 없이 Git Flow를 따르며 규칙은 [docs/GIT_FLOW.md](./docs/GIT_FLOW.md), [docs/COLLABORATION.md](./docs/COLLABORATION.md)에 있습니다.

## 고지와 라이선스

*우마무스메 프리티 더비* 및 그 권리자와 관련이 없는 비공식 개인 프로젝트입니다.
PySide6(Qt), MuJoCo, NumPy, wasmtime 등 사용한 라이브러리는 각자의 라이선스를 따릅니다.
이 저장소의 코드와 에셋에는 아직 별도의 라이선스를 부여하지 않았습니다.
