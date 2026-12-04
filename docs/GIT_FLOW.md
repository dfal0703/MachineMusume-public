# Git Flow 작업 규칙

PR(풀 리퀘스트)은 쓰지 않는다. 대신 **아래 규칙을 서로 지키는 방식**으로 운영하고, 머지는 로컬에서 직접 한다.
GitHub의 브랜치 보호 같은 강제 장치도 쓰지 않으므로, 규칙을 어기면 막아 주는 것이 없다. 헷갈리면 이 문서를 먼저 본다.

## 브랜치

| 브랜치 | 역할 | 만드는 곳 | 합치는 곳 |
|---|---|---|---|
| `main` | **배포된 버전만.** 서버/런처가 가져가는 기준. 머지할 때마다 버전 태그를 붙인다 | - | - |
| `develop` | 개발 통합. 다음 릴리스에 들어갈 것이 모이는 곳 | `main` | - |
| `feature/<설명>` | 기능/문서/잡일 등 일반 작업 | `develop` | `develop` |
| `release/<버전>` | 릴리스 준비 (버그 수정과 버전 정리만, 새 기능 금지) | `develop` | `main` **과** `develop` |
| `hotfix/<설명>` | 배포된 버전의 긴급 수정 | `main` | `main` **과** `develop` |

- 브랜치 이름의 설명은 짧은 영문 소문자와 `-`. 예: `feature/training-ground`, `release/0.1.0`, `hotfix/login-crash`
- 버전은 `MAJOR.MINOR.PATCH`, 태그는 `v0.1.0` 형식. 정식 서비스 전까지는 `0.x`를 쓴다.

## 철칙

1. **`main`과 `develop`에는 직접 커밋하지 않는다.** 이 두 브랜치에는 머지 커밋만 들어간다.
2. 머지는 항상 `--no-ff` (브랜치가 있었다는 기록을 남긴다).
3. **`push --force`는 `main`/`develop`에 절대 쓰지 않는다.** 푸시가 거절되면 `git pull`로 받고 다시 시도한다.
4. 머지가 끝난 `feature`/`release`/`hotfix` 브랜치는 로컬과 원격 모두 지운다.
5. 서버 PC는 운영에 **`main`(태그)만** 쓴다. 서버 PC에서 코드를 직접 고치지 않는다.

## 일반 작업 (feature)

```
git switch develop
git pull
git switch -c feature/training-ground
# ... 작업, 커밋 ...
git push -u origin feature/training-ground    # 다른 PC와 공유하거나 백업할 때 (선택)
```

### develop에 합치기 (PR 대신)

```
git switch develop
git pull
git switch feature/training-ground
git merge develop                              # 그 사이 바뀐 develop을 먼저 내 브랜치에 반영, 충돌은 여기서 해결
```

합치기 전 **셀프 점검**:

- [ ] `git diff develop...HEAD` 로 내가 바꾼 내용을 처음부터 끝까지 읽어 봤다
- [ ] 직접 실행해서 확인했다 (테스트가 있으면 통과했다)
- [ ] 클라이언트·서버 양쪽이 바뀌는 변경(프로토콜 등)은 이 브랜치에 같이 들어 있다
- [ ] 비밀 값(토큰, 비밀번호), 모델 파일, 서버 데이터가 없다

```
git switch develop
git merge --no-ff feature/training-ground
git push
git branch -d feature/training-ground
git push origin --delete feature/training-ground   # 원격에 올렸다면
```

## 릴리스 (develop → main)

```
git switch develop
git pull
git switch -c release/0.1.0
# 버전 정리, 마지막 버그 수정만. 새 기능은 넣지 않는다.

git switch main
git pull
git merge --no-ff release/0.1.0
git tag -a v0.1.0 -m "0.1.0"
git switch develop
git merge --no-ff release/0.1.0                # 릴리스 중 고친 것을 develop에도 반영
git push origin main develop v0.1.0
git branch -d release/0.1.0
```

릴리스 후 서버 PC는 `git pull` 후 `git checkout v0.1.0` 또는 `main`을 받아 배포한다.
런처의 "최신 버전 확인"은 `main`의 최신 태그를 기준으로 삼는다.

## 긴급 수정 (hotfix)

배포된 `main`에 문제가 생겼을 때만. 일반 버그는 `feature/`로 `develop`에서 고친다.

```
git switch main
git pull
git switch -c hotfix/login-crash
# ... 수정, 커밋 ...

git switch main
git merge --no-ff hotfix/login-crash
git tag -a v0.1.1 -m "0.1.1"
git switch develop
git pull
git merge --no-ff hotfix/login-crash
git push origin main develop v0.1.1
git branch -d hotfix/login-crash
```

## 커밋 메시지

- `chess-server`와 같이 **한국어로, 무엇을 했는지 한 줄로** 쓴다.
- 한 커밋은 한 가지 일만 담는다.
- 비밀번호, 토큰, `.env`, 학습된 모델 파일, 서버 데이터는 커밋하지 않는다. (`.gitignore`에 막아 두었다)

## 두 PC에서 작업할 때

- 이 PC(클라이언트)와 서버 PC가 같은 저장소를 쓴다. 작업을 시작할 때 항상 `git pull`.
- 서로 다른 `feature/` 브랜치에서 작업한다. 같은 파일을 동시에 건드릴 것 같으면 먼저 합칠 쪽을 정한다.
- 서버 PC가 `develop`을 받아 테스트할 수는 있지만, 운영에 쓰는 것은 `main`(태그)뿐이다.

## 앞으로 할 것

- CI (푸시마다 테스트 실행): 테스트 코드가 생기면 `.github/workflows/`에 추가.
- GitHub 저장소의 기본 브랜치를 `develop`으로 바꿀지는 필요해지면 정한다. (지금은 `main`)
