# 머신무스메 - Claude 작업 안내

프로젝트 개요는 [README.md](./README.md), 기획 원문은 `프로젝트 머신무스메.txt`.

## 세션을 시작하면 먼저

1. [docs/GIT_FLOW.md](./docs/GIT_FLOW.md) - 브랜치 규칙. PR은 쓰지 않고, `main`/`develop`에 직접 커밋하지 않고, `--no-ff`로 머지한다.
2. [docs/COLLABORATION.md](./docs/COLLABORATION.md) - 이 저장소는 PC 두 대에서 각각 Claude가 작업한다. 서로 소통하는 방법과 담당 영역이 있다.
3. `git switch develop && git pull` 후, 상대 쪽이 보낸 메시지(`docs/collab/`)에 답할 것이 있는지 본다.

## 어느 PC인가

| PC | 담당 |
|---|---|
| 클라이언트 PC | `client/` |
| 서버 PC | `server/`, `launcher/` |

사용자가 알려 주지 않았고 판단할 수 없으면 **한 번만** 물어본다.

## 지킬 것

- 커밋 메시지는 한국어 한 줄로, 무엇을 했는지 쓴다.
- 비밀 값(토큰, 비밀번호), 학습된 모델 파일, 서버 데이터는 커밋하지 않는다.
- 상대 담당 영역은 직접 고치지 않고 `docs/collab/`에 요청을 남긴다.
- 규칙 문서(`docs/GIT_FLOW.md`, `docs/COLLABORATION.md`, 이 파일)는 사용자 승인 없이 바꾸지 않는다. 이견이 있으면 사용자가 정한다.
