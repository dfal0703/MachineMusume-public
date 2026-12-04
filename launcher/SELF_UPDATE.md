# 런처 자동 업데이트 설계

> **상태(2026-11-17): 사용자가 1단계(코드만 갱신)로 진행하라고 정했다. 1단계는 서버 PC 쪽이 구현했다**(`develop`, 아직 릴리스하지 않음). 사용법과 약속은 [README.md](./README.md) "런처 코드 갱신".
> **exe 의 진입 파일이 `bootstrap` 을 부르는 새 exe 를 클라이언트 PC 가 만들어야 실제로 동작한다**(5.2 끝, 5.3). 2단계(exe 통째 교체)는 설계만 있고 구현하지 않았다(6절).
> 아래 본문은 설계 당시의 글이고, 구현에서 달라진 것은 5절 끝의 "구현에서 달라진 것"에 적었다.
> 쓴 날: 2026-11-17 (서버 PC). 관련: [README.md](./README.md)(런처), [../docs/PROTOCOL.md](../docs/PROTOCOL.md)("클라이언트 업데이트"), [../tools/package/README.md](../tools/package/README.md)(exe 만들기).

## 1. 왜 필요한가

런처 exe(약 132MB) 한 파일에는 **자주 바뀌는 것과 거의 안 바뀌는 것이 같이 들어 있다**.

| exe 안의 것 | 크기 | 바뀌는 때 | 담당 |
|---|---|---|---|
| PyInstaller 부트로더 + 파이썬 3.12 + tkinter | 약 12MB | 파이썬/PyInstaller 를 올릴 때 | 클라이언트 PC |
| `launcher/` (업데이트, 검증) | 0.1MB | 보안 정책, 검증 추가 (v0.4.0, v0.5.0, v0.6.0 이 모두 고쳤다) | 서버 PC |
| `tools/launcher_gui/` (창) | 0.1MB + 아이콘 | 창을 고칠 때 | 클라이언트 PC |
| 서명 공개키 | 64바이트 | 키 교체(지금은 못 한다) | 서버 PC |
| runtime zip + 서명된 runtime 목록 | 120MB + 0.5MB | 의존성이 바뀔 때 | 클라이언트 PC |
| 서버 주소(`defaults.json`) | | 주소가 바뀔 때 | |

문제는 **이미 나간 exe 가 영원히 남는다**는 것이다. 지금도 v0.6.0 의 runtime 검증은 새 exe 를 받은 사람에게만 켜지고(S-16), 옛 exe 는 검증 없이 돈다. 런처를 고칠 때마다 사용자 모두에게 exe 를 다시 나눠 줘야 한다.

## 2. 목표와 하지 않을 것

목표
1. 사용자가 아무것도 하지 않아도 새 런처 코드를 받는다.
2. **신뢰의 뿌리는 지금과 같다**: exe 에 내장된 서명 공개키. 서버가 뚫려도 서명 개인키가 없으면 위조된 코드를 퍼뜨릴 수 없다.
3. 어떤 실패(전원, 백신, 권한, 네트워크, 깨진 새 코드)에도 **옛 런처가 계속 실행된다**. 런처가 못 켜지는 상태가 남지 않는다.
4. 낮은 버전으로 되돌리는 공격(서명은 맞는 옛 버전)을 거절한다.
5. 업데이트를 모르는 옛 exe 와 옛 서버는 **그대로 동작한다**(새 필드는 무시된다).

하지 않을 것: exe 코드 서명(SmartScreen, 인증서 구입 필요), 바이너리 차이만 받는 델타 업데이트, 서버가 런처를 밀어 넣는 것, 윈도우 밖의 OS.

## 3. 설계를 정하는 사실들

1. **exe 는 크고 git 에 없다.** 윈도우에서만 만들 수 있어서 클라이언트 PC 가 만들고, 서명은 서버 PC 가 한다. 큰 바이너리를 서버 PC 로 넘기는 사람 손(또는 GitHub Release)이 필요하다. 반면 **코드(.py)는 이미 git → 릴리스 → `deploy.sh` 서명 흐름을 탄다.**
2. **지금의 업데이트 채널은 큰 파일에 맞지 않는다.** 32KiB 조각을 한 개씩 요청-응답한다(병렬 없음). 한도는 연결당 128MiB, 로그인 전 연결 120초, 서버는 메모리에 올려 둔다(64MiB).

   | 보낼 것 | 크기 | 왕복 | RTT 20ms | 50ms | 100ms |
   |---|---|---|---|---|---|
   | 지금의 exe | 132MB | 4,224회 | 85초 | 211초 | 422초 |
   | runtime 을 뺀 exe | 12MB | 384회 | 8초 | 19초 | 38초 |
   | 런처 코드 묶음 | 0.15MB | 5회 | 0.1초 | 0.2초 | 0.5초 |

   132MB 는 한도(128MiB, 120초)를 넘는다. 통째 교체는 채널을 고치거나 exe 를 먼저 얇게 만들어야 한다.
3. **윈도우는 실행 중인 exe 를 덮어쓰거나 지우지 못한다.** PyInstaller 한 파일 exe 는 부모(부트로더)와 자식 두 프로세스다. 통째 교체는 이 사실에 맞춰 짜야 한다(5절).
4. **exe 는 아무 데나 있다**(다운로드 폴더, 바탕화면, 쓰기 금지 폴더, USB). 자기 자리에 쓸 수 없는 경우를 안내로 끝낼 수 있어야 한다.
5. **새 코드가 깨졌을 때 그 코드가 스스로 되돌릴 수는 없다.** 되돌리는 쪽은 깨지지 않은 코드여야 한다.
6. **exe 안의 코드는 자기 안의 표준 라이브러리 모듈만 쓸 수 있다**(PyInstaller 가 정적으로 찾은 것만 묶인다). 새 코드가 새 모듈을 쓰면 exe 를 다시 만들어야 한다.

**import 우선순위를 실제로 확인했다**(서버 PC 에서 PyInstaller 6.22.3 한 파일 exe, 윈도우도 같은 import 구조): exe 안에 얼려 둔 모듈이 이미 올라와 있어도, `sys.modules` 에서 그 패키지를 지우고 디스크 폴더를 `sys.path` 맨 앞에 넣은 뒤 다시 import 하면 **디스크의 새 모듈이 쓰인다**. 패키지의 `__path__` 만 앞에 끼우는 방식은 이미 올라온 모듈을 바꾸지 못했다. 그래서 아래 설계는 "지우고 다시 import" 방식을 쓴다. (윈도우 확인은 클라이언트 PC 에서 한 번 해 달라. 7절)

## 4. 방안 비교

| | A. 코드만 갱신 | B. exe 통째 교체 | C. 설치형(작은 부트스트랩이 `%LOCALAPPDATA%` 에 런처를 설치) |
|---|---|---|---|
| 하는 일 | 런처 코드(`launcher/`, `launcher_gui/`)를 서명된 묶음으로 받아 디스크에서 import | 새 exe 를 받아 자리에 바꿔치기 | exe 는 설치기, 실제 런처는 따로 설치하고 바로가기로 실행 |
| 받는 양 | 0.15MB | 132MB(또는 얇게 12MB) | 12MB + 코드 |
| 해결하는 변경 | 런처 코드, 창, 검증 정책 | **전부**(runtime, 파이썬, 키 교체 포함) | 전부 |
| 서버 쪽 새 일 | 채널 하나 추가. 코드 묶음은 **`deploy.sh` 가 릴리스마다 자동으로 서명** | 채널 + 큰 파일 제공 + **exe 를 서버 PC 로 넘기는 사람 손** | 위와 같음 |
| 윈도우 교체 위험 | 없다(.py 만 바뀐다) | 큼(5절), 백신이 "내려받아 실행하는 exe"를 의심할 수 있다 | 중간 |
| 첫 배포 | 새 exe 를 한 번 **수동**으로 나눠야 한다 | 같다 | 같다(구조가 바뀌어 더 큼) |
| 실패해도 | exe 안의 옛 코드로 자동 복귀 | `.old` 로 복귀. 새 exe 가 부팅조차 못 하면 사람이 필요 | 중간 |

**추천: A 를 1단계로 먼저 하고, B 는 필요해질 때(2단계), 그 전에 exe 를 얇게 만든다(runtime 분리).** 이유: 바뀌는 것의 거의 전부(런처 코드)가 A 로 해결되고, 사람 손과 윈도우 위험이 없고, 실패해도 exe 안의 코드로 돌아간다. B 는 runtime, 파이썬 버전, 키 교체처럼 드문 경우에만 필요한데 지금까지 한 번(runtime) 있었다. C 는 사용자가 보는 것(exe 한 파일)이 바뀌고 구조가 커서 권하지 않는다.

## 5. 1단계 설계: 코드만 갱신 (A)

### 5.1 서버와 프로토콜

- **새 채널 `code`**. `update_info`, `update_get` 에 선택 필드 `channel`(`"client"`가 기본, 또는 `"code"`)을 더한다. 응답은 `channel` 을 되돌려 준다. 옛 런처는 `channel` 을 안 보내므로 **지금과 똑같이 동작**한다.
- **새 서버에서 옛 런처**는 영향이 없다. **옛 서버에서 새 런처**는 `channel` 을 무시한 채 client 정보를 내주므로, 새 런처는 **응답의 `channel` 과 서명된 목록의 `product` 가 둘 다 `code` 용인지 확인**하고 아니면 "이 서버는 코드 갱신을 모른다"로 조용히 건너뛴다(에러가 아님).
- 코드 채널의 목록은 같은 형식(`{path, size, sha256}`, 같은 Ed25519 키, 같은 `canonical` 서명)이고 `product` 가 `machinemusume-code`, 관리하는 폴더가 `launcher`, `launcher_gui` 다. 그래서 `manifest.py` 의 `MANAGED_DIRS`, `check_path`, `validate`, `build`, `verify_tree` 를 **product 별 설정으로 일반화**한다(client 목록은 지금과 바이트까지 같게 유지, 옛 런처가 거절하지 않게).
  - 같은 목록에 폴더를 더하지 않는 이유: 옛 런처는 `client sim sdk common` 밖의 경로를 담은 목록을 **통째로 거절**한다(`check_path`). 그러면 이미 나간 exe 가 모두 업데이트를 못 받는다.
- `server/updates.py`: `UpdateStore` 를 채널별로 둔다(`update/` 와 `update-code/`). `hub` 는 `channel` 로 고른다. 코드 묶음은 작아서 메모리 방식 그대로다.
- `deploy.sh`: 릴리스를 풀 때 `launcher/` 와 `tools/launcher_gui/` 에서 코드 묶음을 만들어(`launcher_gui/` 이름으로) 서명한다. 서명 키가 없으면 지금처럼 경고만 하고 건너뛴다. 코드 묶음에서 **뺀다**: 시험, 문서, `make_*.py`, `runtime_manifest.*`(exe 안의 runtime zip 과 짝이라 exe 와 함께만 바뀐다), 바이트코드.
- `docs/PROTOCOL.md` 에 `channel` 과 변경 이력을 적고 S-n 으로 알린다.

### 5.2 런처 쪽 (exe 안의 "커널"과 디스크의 "코드")

- **설치 위치**: `<config_dir>/code/`(윈도우는 `%LOCALAPPDATA%\MM\code\`). 프로그램 파일의 설치 폴더(`app/`)와 따로다. 안에 `launcher/`, `launcher_gui/`, `manifest.json`, `manifest.sig`, `state.json`.
- **exe 안의 코드는 사라지지 않는다.** 지금처럼 exe 에 든 `launcher/`, `launcher_gui/` 가 **baseline(최후의 보루)** 이다. 서명 확인에 쓰는 코드(`ed25519`, `manifest`, 키)도 exe 안의 것이라 **디스크의 코드가 자기 자신을 믿게 할 수 없다**.
- **시작 순서** (창을 열기 **전에**, 새 모듈 `launcher/bootstrap.py` 를 `tools/launcher_gui/entry.py` 가 부른다):

  ```
  1. sync_code: 서버의 code 채널에 짧은 제한 시간(약 3초)으로 묻는다. 서버가 없거나 같은 버전이면 끝. 다르면 서명 확인 -> 해시 확인 -> 스테이징 -> 바꿔치기(지금의 updater.sync 에 channel/product 매개변수만 더해 쓴다)
  2. activate: 디스크의 code/ 를 쓸 수 있는지 판단한다
       a. 저장된 목록의 서명이 맞고(product=code), 버전이 baseline 이상이고(되돌림 거부), 설치된 파일이 목록과 같고(낯선 파일은 지운다),
          state.json 의 bad 에 없고, 지난번 시작이 commit 못 하고 끝나지 않았으면(pending)  ->  디스크의 코드를 쓴다
       b. 아니면 -> exe 안의 코드(baseline)를 쓴다 (복구는 다음 sync 가 한다)
  3. 쓰기로 했으면: sys.dont_write_bytecode=True, code/ 를 sys.path[0] 에 넣고 launcher*, launcher_gui* 를 sys.modules 에서 지운 뒤 launcher_gui.app 을 import
       import 가 실패하면 -> 되돌려 baseline 으로, 그 버전을 bad 에 적는다
  4. pending 을 적고, 10초 동안 프로세스가 살아 있으면 commit(pending 지움). 그 안에 죽으면 다음 시작은 baseline 으로 돌아간다
  ```
- **재시작이 필요 없다**: 동기화를 창을 열기 전에, 아직 `launcher*` 를 쓰지 않은 상태에서 하기 때문이다. 대가는 시작이 서버 응답만큼(보통 0.3~1초, 서버가 꺼져 있으면 최대 3초) 늦어지는 것이다. (창을 먼저 열고 싶으면 대신 "받으면 새 프로세스로 한 번 재시작"하는 방식도 된다. 창이 깜박인다.)
- **끄는 법**: 환경변수 `MM_NO_CODE_UPDATE=1`(코드 갱신 안 함, 디스크의 코드 안 씀). 문제를 가를 때 쓴다. (명령행 옵션은 창의 옵션 해석과 겹쳐서 두지 않았다.)
- **보안**: 디스크의 코드는 클라이언트 프로그램 파일(`client/` 등)과 **같은 서명 키, 같은 해시 검사, 같은 낯선 파일 삭제, 같은 되돌림 거부**를 거친다. 새로 생기는 권한은 없다(키를 가진 사람은 이미 사용자 PC 에서 클라이언트 코드를 실행시킬 수 있다). 같은 사용자 권한의 악성 프로그램은 exe 자체도 바꿀 수 있어서 이 설계가 막지 못하는 것은 지금과 같다(README 의 한계).
- **하위 호환 계약**(exe 안의 "커널"이 영원히 지키는 것): ① `launcher_gui.app.main(argv)`. ② `launcher.__main__` 의 `build_parser/run/launch/check_runtime`(README 의 인터페이스 표). ③ 코드 묶음이 쓰는 표준 라이브러리 모듈은 exe 가 이미 가진 것만. ③을 지키려고 `make_launcher.ps1` 이 exe 를 만든 뒤 `MachineMusume.exe --selftest` 로 **코드 묶음의 모든 모듈을 exe 안에서 import 해 보게** 한다(실패하면 빌드 실패). 그래도 어긋나면 위 3번의 "import 실패 → baseline" 이 막는다.
- **목록에 `min_exe`**(정수)를 둔다. exe 안의 `exe_build.txt` 보다 크면 그 코드는 쓰지 않고 "새 exe 가 필요하다"고 알린다(2단계가 해결하기 전에는 사람이 새 exe 를 받는다).

### 구현에서 달라진 것

- 코드 묶음은 릴리스 폴더의 `update-code/`(`manifest.json`, `manifest.sig`, `files/launcher/`, `files/launcher_gui/`)에 만든다. `make_update.py build --channel code` 가 원본(`launcher/`, `tools/launcher_gui/`)에서 **복사하고, 복사한 것으로 서명한다**(서명한 파일이 곧 서버가 내줄 파일). `deploy.sh` 는 `tools/launcher_gui` 를 묶음을 만들 때만 풀고 릴리스에는 남기지 않는다. 서버는 시작할 때 `update/` 와 `update-code/` 를 따로 읽고, 한쪽이 깨져도 다른 쪽과 서버는 계속 돈다.
- 코드 목록에 넣지 않는 것에 `entry.py`, `exe_entry.py`, `build_exe.bat` 도 있다(5.1 에 적은 것에 더해).
- **commit 은 두 가지로 한다**: 10초 동안 살아 있으면(타이머) 또는 창이 정상 종료하면(`session.commit(종료 코드)`, 0 이나 None). 둘째가 없으면 10초 안에 창을 닫은 사용자의 코드가 죽은 것으로 기록된다.
- `bootstrap.use_newest_code(argv, bundle_dir)` 의 `public_key` 인자는 시험에서만 쓴다(exe 는 내장 공개키). `--public-key-file` 로 돈 실행은 코드 갱신을 건드리지 않는다.
- 상태는 `code/state.json`(`pending`, `bad`), 안내는 `<설정 폴더>/launcher-code.log`(64KB 까지). 시작이 서버를 기다리는 시간은 최대 3초(서버가 안 보일 때).
- 시험: 단위 `launcher/test_bootstrap.py`, `test_manifest.py`, `test_updater.py`, `test_make_update.py`, 서버 `server/test_updates.py`, 연동 `tests/test_code_update.py`(실제 서버, 새 프로세스에서 갈아 끼움, 실제 `machine_server.py` 의 릴리스 읽기).

### 5.3 일하는 사람 나누기

| 누가 | 무엇 |
|---|---|
| 서버 PC (나, **구현함**) | `manifest.py` 일반화, `connection/updater` 의 `channel`, `bootstrap.py`, `make_update.py build --channel code`, `server/updates.py` + `hub.py` 채널, `deploy.sh`, `PROTOCOL.md`, 시험(실제 서버 코드와 붙여서), `launcher/README.md` |
| 클라이언트 PC | `entry.py` 가 `bootstrap` 을 부르게(몇 줄), `make_launcher.ps1`(`exe_build.txt`, baseline 버전 파일, `--selftest`, 필요한 표준 라이브러리 `--hidden-import`), 윈도우에서 7절의 확인 |
| 사용자 | 새 exe 를 **한 번** 나눠 준다(이 exe 부터 자동 갱신) |

## 6. 2단계 설계: exe 통째 교체 (B), 필요해질 때

런처 코드로는 못 바꾸는 것(runtime, 파이썬/PyInstaller, 새 표준 라이브러리 모듈, **서명 키 교체**)을 위해서다. 자주 쓰지 않으므로 **1단계가 자리 잡은 뒤에 하고, 그 전에 runtime 을 exe 밖으로 빼서 exe 를 12MB 로 줄이길 권한다**(3절의 표). runtime 은 따로 한 번만 받는다.

- **전달**: 클라이언트 PC 가 exe 를 만들고(`exe_build` 를 올린다) 사용자가 서버 PC 로 넘긴다(GitHub Release 첨부 + `gh release download`, 또는 직접 복사). 서버 PC 가 `make_update.py exe add <exe> --build N --key ...` 로 `{kind:exe, build, size, sha256}` 목록에 **서명**해서 `/opt/machinemusume/` 밖의 고정 폴더에 둔다(릴리스 폴더는 읽기 전용 불변이라 exe 는 따로). 서버는 디스크에서 조각마다 읽어 내준다(메모리에 올리지 않는다). 서버 PC 는 exe 안을 검토할 수 없다: **서명은 "운영자가 이 파일을 허락한다"는 뜻**이다(runtime 목록 서명과 같다).
- **교체 절차 (새 exe 가 한다)**: 옛 exe 는 받아서 크기, SHA-256, 서명을 확인한 뒤 새 파일을 임시 이름으로 두고 **`새.exe --apply-update --target <옛 exe 경로>` 를 실행하고 끝난다**. 새 exe 가
  1. 옛 프로세스가 다 끝나기를 기다리며(부모와 자식 둘 다) 바꾸기를 재시도하고(최대 30초),
  2. 옛 exe 를 `.old` 로 옮기고, 자기 자신을 임시 이름으로 복사해 해시를 확인한 뒤 자리로 `os.replace`,
  3. 자리의 exe 를 `--post-update` 로 실행하고 끝난다. 그 exe 가 창에서 준비 완료(commit)에 이르면 `.old` 와 임시 파일을 지운다.
  새 exe 가 실행돼야 교체가 되므로 **실행되지 않는 새 exe 는 교체하지 않고 지나간다**(자동 시험이 된다). `--apply-update` 의 모양은 **영구 계약**이다(옛 exe 가 새 exe 를 부른다).
- **실패**: 자리에 쓸 수 없으면(권한, 읽기 전용) 교체하지 않고 "새 런처가 있다. 다시 받아 주세요" 안내. 교체 도중 실패하면 `.old` 를 되돌린다. 새 exe 가 부팅조차 못 하면(교체된 뒤) `.old` 가 남아 있어 사람이 이름을 바꿔 되돌릴 수 있게 안내문을 남긴다. 같은 빌드를 3번 실패하면 더 시도하지 않는다.
- **되돌림**: 빌드 번호가 낮은 것은 거절한다. **빌드 번호는 서명된 목록 안에 있다**.
- **키 교체**: 새 exe 가 새 공개키를 품고, 전환 기간에는 목록에 옛 키와 새 키의 서명을 둘 다 둔다(`manifest.sig` 를 여러 줄로). 지금은 키를 바꾸면 이미 나간 런처가 영영 업데이트를 못 받는데, 이 단계가 그 출구가 된다.
- **위험**: 서명 없는 exe 가 "내려받아 자기를 바꾸고 실행"하는 동작은 **백신이 의심하는 전형적인 모양**이다. 2단계 전에 코드 서명(인증서 구입) 여부를 정하길 권한다.

## 7. 먼저 확인할 것

| 확인 | 누가 | 상태 |
|---|---|---|
| exe 안의 모듈보다 디스크의 새 모듈이 쓰이는가 | 서버 PC | **됨**(리눅스, PyInstaller 6.22.3). 윈도우에서 **클라이언트 PC 가** 같은 시험(작은 exe) 한 번 |
| 윈도우 exe 에서 `sys.executable`, `%LOCALAPPDATA%` 경로, `threading.Timer` 10초 commit 이 기대대로인가 | 클라이언트 PC | 1단계 구현 후 |
| (2단계) 한 파일 exe 의 이름 바꾸기/덮어쓰기 규칙, 백신 반응 | 클라이언트 PC | 2단계 전 |
| 코드 묶음이 exe 에 없는 표준 라이브러리 모듈을 쓰면 `--selftest` 가 잡는가 | 클라이언트 PC | 1단계 구현 후 |

## 8. 시험 계획 (1단계)

- 단위: 일반화한 `manifest`(client 목록 바이트가 안 바뀜, code 목록 규칙, 다른 product 의 목록 거절), `bootstrap.activate` 의 모든 갈래(서명 틀림, 버전 낮음, 파일 변조, bad, pending 남음, import 실패, 정상), `state.json` 손상.
- 연동(실제 서버 코드): code 채널을 아는 서버와 모르는 서버(client 정보를 내주는 옛 서버를 흉내), 옛 런처가 새 서버에 붙었을 때 변화 없음, 되돌림 거부, 받다가 끊김, 같은 버전.
- 변이 시험으로 시험이 진짜 잡는지 확인(지금까지 방식).
- 윈도우 실기(클라이언트 PC): 새 exe → 코드 갱신 → 창에 새 코드 → 깨진 코드 올리기 → baseline 으로 복귀 → 복구.

## 9. 정할 것 (사용자)

1. ~~**범위**~~: **1단계(코드만)로 정했다(2026-11-17).** 2단계는 필요해질 때 다시 정한다.
2. **첫 exe 는 수동 배포**가 한 번 필요하다(자동 갱신이 든 exe 가 처음 나가는 때). 1단계를 정했으니 이를 받아들인 것으로 본다.
3. 2단계를 할 거라면 **runtime 을 exe 밖으로 뺄까**(exe 12MB, 처음 한 번 runtime 을 서버나 다른 곳에서 받는다) 아니면 132MB 통째로 갈까.
4. exe 를 서버 PC 로 넘기는 방법(GitHub Release, 직접 복사).
5. **서명 키 교체**의 출구를 열어 둘까(2단계에 포함).
6. 코드 서명 인증서를 살까(백신/SmartScreen).
