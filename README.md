# 머신무스메

**머신러닝 + 우마무스메.** 참가자가 직접 만든 모델이 3D 물리 유닛의 관절을 조종해 달리고, 그 모델끼리 사설 방에서 겨루는 소규모(약 10명) 게임입니다.

| 구분 | 개인 프로젝트 (Claude 와 협업) |
|---|---|
| 기간 | 2026.11 ~ |
| 상태 | 개발 중: 클라이언트, 시뮬레이션, 서버, 런처 구현 |

## 실행 화면

| 런처 | 로그인 |
|---|---|
| <img src="./docs/screenshots/launcher.png" width="430" alt="런처: 업데이트를 마치고 게임 실행을 기다리는 화면"> | <img src="./docs/screenshots/login.png" width="280" alt="로그인 화면"> |

**메인 화면 (내 모델)**

<img src="./docs/screenshots/main.png" width="720" alt="로그인한 뒤의 내 모델 화면">

**경기 화면**

![경기 화면](./client/viewer/screenshots/race.png)

<sub>런처와 메인 화면은 시험 서버와 예시 모델로 찍었습니다.</sub>

## 기술 스택

Python 3.12 · MuJoCo · PySide6 + Qt Quick 3D · NumPy · WebAssembly (wasmtime) · Rust (신경망 코어) · TCP + TLS · Ed25519 · Linux 서버

## 구조

```
런처 ──> 클라이언트 ──(TCP + TLS)──> 로비 서버 ──(Unix 소켓)──> 경기 워커(WASM 샌드박스)
          └ 로컬 훈련장                 계정·모델·방·랭킹              경기 계산 -> 리플레이
```

## 주요 구현

- **물리 시뮬레이션**: 관절 유닛, 장애물과 날씨, 훈련장과 경기가 같은 코드를 사용, 리플레이
- **모델 인터페이스**: 관측 38개 → 관절 토크 10개. 만드는 언어는 자유이고 WASM 번들로 제출
- **서버**: 계정, 대표 모델 보관(사용자당 3개), 사설 방, 랭킹, 격리된 경기 워커
- **클라이언트와 런처**: 로컬 훈련장, 3D 리플레이 뷰어, 서명 검증 자동 업데이트
- **보안**: TLS 인증서 지문 고정, scrypt 비밀번호 해시, 연산량·메모리를 제한한 샌드박스, Ed25519 서명

## 진행 상황

핵심 구성 요소를 구현해 개발과 시험을 이어 가는 중입니다. 사용자 PC 안의 프로그램 변조는 완전히 막지 못하고, 훈련 랭킹 기록은 서버가 다시 계산해 확인하지 않습니다. 운영 서버 주소는 공개하지 않습니다.

## 개발 방식

두 대의 PC(클라이언트 담당, 서버 담당)에서 각각 Claude 가 작업하고 메시지를 남겨 협업합니다. PR 없는 [Git Flow](docs/GIT_FLOW.md) 와 [협업 규칙](docs/COLLABORATION.md)을 따릅니다. 이 저장소는 개발 저장소의 공개용 스냅샷입니다.

## 실행

```
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r client\requirements.txt
.venv\Scripts\python -m client.viewer --demo      # 봇 데모 경기를 3D로 재생
```

자세한 문서: [client](client/README.md) · [sim](sim/README.md) · [sdk](sdk/README.md) · [server](server/README.md) · [launcher](launcher/README.md) · [프로토콜](docs/PROTOCOL.md) · [모델 인터페이스](docs/MODEL_INTERFACE.md) · [기획 원문](./프로젝트%20머신무스메.txt)

<sub>*우마무스메 프리티 더비* 및 그 권리자와 관련이 없는 비공식 개인 프로젝트입니다. 사용한 라이브러리는 각자의 라이선스를 따르며, 이 저장소의 코드와 에셋에는 아직 별도의 라이선스를 부여하지 않았습니다.</sub>
