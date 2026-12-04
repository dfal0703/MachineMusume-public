# launcher/ - 런처

최신 버전을 확인해 업데이트하고 클라이언트를 실행한다. **서버 PC에서 개발한다.** (윈도우용 exe 를 만드는 것은 클라이언트 PC 의 몫이다. 아래 "exe 로 만들기")

실행 흐름: **런처 → 클라이언트 → (서버의 모델 사용)**

```
python -m launcher --server 호스트:7979            # 처음 한 번 주소를 알려 주면 launcher.json 에 저장된다
```

## 하는 일

1. 서버에 접속한다(TLS, **인증서 지문 고정**. 지문이 다르면 아무것도 보내지 않고 끊고 실행도 하지 않는다).
2. 서버가 내주는 **서명된 프로그램 파일 목록(매니페스트)**을 받아 **Ed25519 서명을 검증**한다(런처에 내장된 공개키).
3. 설치 폴더를 목록과 대조해서 **어긋난 파일만** 받는다(크기와 SHA-256 확인). 다 받아 검증한 뒤에야 파일을 바꾼다. 받다가 실패하면 설치 폴더는 그대로다.
4. 목록에 없는 **낯선 파일**(`__pycache__` 포함)을 지운다. 파이썬은 import 경로에 `.py` 가 하나 더 있거나 `.pyc` 가 바뀌어 있으면 그 코드를 실행하기 때문이다.
5. **실행하기 전마다** 설치된 폴더를 저장된 서명된 목록과 대조한다(서버에 닿지 못해도 한다). 어긋나면 실행하지 않는다.
6. 클라이언트를 `python -E -s -B -m client` 로 실행한다(환경변수, 사용자 사이트 패키지, 바이트코드 캐시를 쓰지 않는다).

| 상황 | 동작 |
|---|---|
| 정상 | 필요하면 업데이트하고 실행. 종료 코드는 클라이언트의 것 |
| 서버에 닿지 못함, 서버가 업데이트를 제공하지 않음, **서버가 준 업데이트의 서명이 틀림** | 업데이트하지 않는다. 이미 설치된 것이 **검증을 통과하면 그것만** 실행하고, 아니면 실행하지 않는다(종료 코드 4) |
| **서버 인증서 지문 불일치** | 보안 경고. 업데이트도 실행도 하지 않는다(종료 코드 3) |
| 설정 문제 | 종료 코드 2 |
| 실행 환경(파이썬)이 없음 | 종료 코드 5 |

## 보안 모델 (정직하게)

기획: "사용자는 모델 주입 이외에 프로그램 파일을 건들 수 없게 해야 하며 이에 대한 보안이 철저해야 함."

**사용자 PC 안에서는 사용자가 마음먹으면 완전히 막을 수 없다.** 클라이언트는 사용자가 가진 PC 에서 도는 프로그램이라, 런처 자체를 고치거나 검사를 건너뛰는 것까지 막을 방법은 없다. 그래서 **세 겹**으로 한다.

| 겹 | 막는 것 | 못 막는 것 |
|---|---|---|
| **서버가 결과를 보증한다**(이미 한다) | 경기 계산, 모델 검증, 리플레이는 전부 서버가 한다. 클라이언트를 고쳐도 서버의 경기 결과와 순위는 못 속인다. 업로드한 모델도 서버가 격리해서 검사한다 | 로컬 훈련장은 사용자 PC 에서 돌므로 학습 과정 자체(예: 달리는 법을 직접 가르치는 것)를 서버가 볼 수는 없다 |
| **런처가 변조를 감지하고 되돌린다** | 프로그램 파일을 고치거나 지우거나 낯선 `.py`/`.pyc` 를 끼워 넣어도 다음 실행 때(또는 실행 전에) 감지하고 서버의 서명된 원본으로 되돌린다. 저장된 목록을 같이 고쳐도 서명이 맞지 않아 믿지 않는다 | 런처(exe)를 직접 고친 사용자. 실행 중에 메모리나 파일을 바꾸는 사용자. 검사와 실행 사이의 짧은 틈(TOCTOU) |
| **서명이 업데이트 위조를 막는다** | 중간자 공격이나 **뚫린 서버**가 위조 클라이언트를 뿌리는 것. 서버는 서명 개인키가 없다(서버 운영 계정이 읽지 못하는 파일) | 서버 PC 에 root 로 침입해 개인키까지 가져간 공격자 |

더 강하게 하려면(필요하면 사용자와 정한다): 설치를 관리자 권한이 필요한 폴더(`Program Files`)에 두어 일반 사용자 계정이 쓰지 못하게 하고, 런처 exe 에 코드 서명(Authenticode)을 하는 것. 이 PC 에서 시험할 수 없는 부분이라 아직 하지 않았다.

## 구성

| 파일 | 역할 |
|---|---|
| `ed25519.py` | Ed25519 서명/검증(RFC 8032, 표준 라이브러리만). 시험은 RFC 벡터와 OpenSSL 교차 확인 |
| `manifest.py` | 파일 목록: 만들기, 서명, 검증, 경로 규칙(`..`, 절대 경로, 윈도우 예약 이름 거절), 설치 폴더와 대조. 목록은 두 종류(`product`): 클라이언트 프로그램 파일과 런처 자신의 코드 |
| `make_update.py` | **릴리스 도구**(서버 PC 에서 `deploy.sh` 가 부른다): 서명 키 만들기, 목록 만들어 서명하기(`build`: 클라이언트 파일, `build --channel code`: 런처 코드 묶음) |
| `sniname.py` | `common/sniname.py` 의 **같은 내용의 복사본**(런처 코드 갱신은 `common/` 을 싣지 않는다). `connection.py` 가 지문에서 만든 접속 이름(SNI)을 보낸다(`common/test_sniname.py` 가 같은지 본다) |
| `connection.py` | 서버 연결(TLS 지문 고정, 접속 이름 전송)과 `update_info`/`update_get`, 받은 조각 검증, 끊기면 다시 접속. `channel="code"` 로 런처 코드 채널 |
| `updater.py` | 업데이트 본체(`sync`)와 실행 전 검사(`verify_installed`) |
| `bootstrap.py` | **런처 코드 갱신**: exe 안의 런처 코드보다 서버의 서명된 새 코드를 쓴다(아래 "런처 코드 갱신") |
| `config.py`, `keys.py` | 설정(`launcher.json`), 내장 공개키(`update_public_key.txt`: **한 줄 = 키 하나, 두 줄 = (지금 키, 예비 키)**, 서명은 하나라도 맞으면 통과) |
| `pins.py` | **서버 인증서 지문 목록**(`주,예비,...` 최대 4개, 하나라도 같으면 통과, 접속 이름은 첫 번째 지문에서). 클라이언트의 `parse_pins` 와 같은 규칙(시험이 대조한다) |
| `scrub.py` | **옛 서버 IP 청소**: 런처를 실행할 때 설정 폴더의 파일에 남은 공인 IP 모양의 서버 주소를 찾아 지운다(아래 "옛 서버 IP 청소") |
| `__main__.py` | `python -m launcher` |
| `exe_entry.py`, `build_exe.bat` | exe 로 묶기(윈도우에서만) |

서버 쪽은 `server/updates.py`(메모리에 올려 두고 내준다)와 `hub.py` 의 `update_info`/`update_get`이다. **프로토콜은 [docs/PROTOCOL.md](../docs/PROTOCOL.md) "클라이언트 업데이트".**

관리하는 폴더는 `client/ sim/ sdk/ common/` 이다. 사용자의 모델과 설정은 그 밖(사용자 데이터 폴더)에 둔다. 관리하는 폴더 안은 사용자가 고칠 수 없고(고치면 되돌린다), 모델 주입은 밖에서 이루어진다.

## 서명 키 만들기와 릴리스 (서버 PC, 한 번)

**TLS 와 서명 강화(C-49)**: 런처는 **TLS 1.3 만** 맺는다(서버가 1.2 를 받아도). `--fingerprint` 와 `launcher.json` 의 지문은 `주,예비` 목록일 수 있다(`MM_FINGERPRINT` 로 클라이언트에 목록 그대로 넘긴다).
서명 개인키는 **암호로 보호**해 서버에 둘 수 있고(`make_update.py protect`, 배포할 때 `printf '%s\n' "$암호" | sudo server/deploy/deploy.sh <태그>`), `update_public_key.txt` 의 둘째 줄에 **예비 공개키**를 두면 지금 키를 잃어도
이미 나간 exe 를 다시 나눠 주지 않아도 된다(예비 개인키는 서버 밖, 암호로 보호해 보관). 자세한 절차는 [server/deploy/README.md](../server/deploy/README.md) "서명 키 보호".

```
sudo python3 launcher/make_update.py genkey /etc/machinemusume/update-signing.key     # 개인키: root 만 읽는다. 출력된 공개키를 아래에 적는다
echo <출력된 공개키> > launcher/update_public_key.txt                                  # 공개키는 비밀이 아니다. 저장소에 넣는다(feature 브랜치로)
```

- **개인키를 잃으면** 이미 설치된 런처는 새 키로 서명한 업데이트를 받지 못한다(런처를 다시 배포해야 한다). 개인키를 `sudo tar` 백업에 포함할 때 비밀로 다룬다(`server/deploy/README.md`).
- 이후 `sudo server/deploy/deploy.sh <태그>` 가 릴리스에 `client/`, `launcher/` 를 같이 풀고 키가 있으면 `<릴리스>/update/manifest.json`, `manifest.sig` 를 만든다. 로비 서비스는 `--update-dir /opt/machinemusume/current` 로 그것을 읽어 내준다(시작할 때 파일 해시를 한 번 더 확인한다).
- 확인: 서비스 시작 로그의 `[UPDATE] 제공: v0.4.0 (49개 파일, 242,255바이트)`.

## exe 로 만들기 (클라이언트 PC, 윈도우)

`launcher\build_exe.bat` → `dist\MachineMusumeLauncher.exe`. **이 PC(리눅스)에서는 만들거나 시험할 수 없다.** 클라이언트 PC 에서 만들어 보고 결과를 알려 달라(S-10). exe 는 `update_public_key.txt` 와 `common/`(통신 틀)을 안에 품는다.

## 다른 코드가 쓰는 인터페이스 (바꾸면 알린다)

클라이언트의 게임 런처 창(`tools/launcher_gui/`)이 `launcher` 를 직접 불러 쓴다(C-17). 아래는 바꿀 때 `docs/collab/` 으로 알리는 약속이다.

| 이름 | 약속 |
|---|---|
| `__main__.build_parser()` | 옵션 이름(`--server --fingerprint --tls/--no-tls --install-dir --config-dir --public-key-file --runtime-manifest --python --no-launch --timeout`) |
| `__main__.run(args, out, ask, progress=None)` | 종료 코드를 돌려준다(`EXIT_CONFIG 2`, `EXIT_PIN 3`, `EXIT_UNTRUSTED 4`, `EXIT_NO_PYTHON 5`, `EXIT_RUNTIME 6`(설치된 runtime 이 서명된 목록과 다름), 실행했으면 클라이언트의 종료 코드). **시작할 때 옛 서버 IP 청소를 하고(지운 것이 있으면 `out` 으로 한 줄 알린다), 공인 IP 모양의 서버 주소는 `launcher.json` 에 저장하지 않는다.** 설치 폴더에 `runtime/` 이 있고 서명된 runtime 목록이 내장돼 있으면 `--no-launch` 일 때도 대조한다. `out(줄)` 은 안내문을 한 줄씩 받는다 |
| `progress(단계, 받은 바이트, 전체 바이트)` | 주면 진행 상황을 **이 콜백으로만** 알린다(`받는 중 N%` 줄을 내보내지 않는다). 단계는 `"파일"`, 전체는 이번에 받을 바이트의 합이고 늘기만 한다. 받을 것이 없으면(이미 최신) 불리지 않는다. 안 주면 콘솔용 `  받는 중 N% (받은 / 전체 바이트)` 줄을 `out` 으로 보낸다 |
| `ask` 가 `EOFError` | 서버 주소를 물었는데 입력이 끊겨 있으면(파이프, 윈도우 NUL, 창 모드 exe 의 표준 입력 없음) 안내(`NO_SERVER_MESSAGE`) 하고 `EXIT_CONFIG` 로 끝낸다. 트레이스백을 내지 않는다 |
| `__main__.launch(install_dir, python, server=None, fingerprint=None)`, `find_python(install_dir, explicit)` | 클라이언트 실행(`-E -s -B -m client`, `PYTHON*` 환경변수 제외)과 파이썬 찾기. `server` 를 주면 `MM_SERVER`(`host:port`, IPv6 는 `[::1]:7979`), TLS 일 때는 `MM_FINGERPRINT`(런처가 접속에 쓴 지문)를 클라이언트에 넘긴다. 바깥에서 물려받은 두 값은 덮어쓰거나 지운다. `run()` 은 항상 넘긴다. 런처에 콘솔이 없으면(창 모드 exe, 표준 출력이 `None`) 윈도우의 `CREATE_NO_WINDOW` 로 띄워서 빈 명령 창이 생기지 않는다(콘솔에서 돌린 런처는 그대로) |
| `updater.verify_installed(install_dir, public_key)`, `keys.load_public_key(path)` | 설치 폴더 검증과 내장 공개키 |
| `bootstrap.use_newest_code(argv, bundle_dir)` | exe 의 진입 파일(`tools/launcher_gui/entry.py`)이 **창을 만들기 전에 한 번** 부른다. 예외를 올리지 않고 `Session` 을 돌려준다. 정상 종료하면 `session.commit(종료 코드)`. 아래 "런처 코드 갱신" |
| `__main__.check_runtime(args, install_dir, public_key)` | 설치된 runtime 대조: 요약(dict), 대조할 것이 없으면 `None`, 믿을 수 없으면 `runtime.RuntimeIntegrityError`(`LauncherError`의 하위). 실행 직전에 한 번 더 부르면 좋다(`run()` 이 이미 한 번 한다) |

창이 `out` 의 `받는 중 N%` 문구를 읽고 있다면 `progress=` 콜백으로 바꾸는 것이 안전하다(문구가 바뀌어도 막대가 멈추지 않는다). 문구는 당분간 그대로 둔다(시험이 지킨다).

## 런처 코드 갱신 (자동 업데이트 1단계)

exe 를 다시 나눠 주지 않고 **런처 자신의 코드**(`launcher/`, `launcher_gui/`)를 서버에서 받아 바꾼다. 설계와 이유는 [SELF_UPDATE.md](./SELF_UPDATE.md). 요약:

- **서버**: `deploy.sh` 가 릴리스마다 `<릴리스>/update-code/`(`manifest.json`, `manifest.sig`, `files/launcher/...`, `files/launcher_gui/...`)를 서명해서 만든다(`make_update.py build --channel code`). 서버는 `channel: "code"` 요청에 이것을 내준다([PROTOCOL.md](../docs/PROTOCOL.md) "채널"). 시작 로그의 `[UPDATE] 런처 코드 제공: v0.7.0 (N개 파일, M바이트)`.
- **exe 안의 코드가 baseline** 이다. 서명 확인에 쓰는 코드(ed25519, manifest, 공개키)는 항상 exe 안의 것이고, 디스크의 코드는 클라이언트 프로그램 파일과 같은 키, 같은 해시 검사, 같은 낯선 파일 삭제, 같은 되돌림 거절을 거친다. **받은 코드는 서명 공개키와 runtime 목록을 바꿀 수 없다**(묶음에 넣지 않는다).
- **시작 순서**(`bootstrap.use_newest_code`, 창을 열기 전): 서버에 짧은 제한 시간(3초)으로 묻는다 -> 다르면 받아서 `%LOCALAPPDATA%\MM\code\` 를 바꾼다 -> 쓸 수 있으면 `sys.path` 맨 앞에 넣고 `launcher*`, `launcher_gui*` 를 다시 import 한다. 서버가 없거나, 코드 채널을 모르는 옛 서버이거나, 서명이 틀리거나, 낮은 버전이면 **조용히 exe 안의 코드로 남는다**.
- **쓰지 않는 경우**: 저장된 목록의 서명이 틀림, 파일이 바뀌었거나 빠졌거나 낯선 파일이 있음(서버에서 복구하기 전에는), 버전이 exe 에 든 코드(`launcher_version.txt`)보다 낮음, `min_exe` 가 exe 빌드(`exe_build.txt`)보다 큼, import 가 실패함, **지난번에 이 버전으로 시작하다 죽음**.
- **시작하다 죽은 버전**: 고른 직후 `code/state.json` 에 `pending` 을 적고, 10초 동안 살아 있거나 창이 정상 종료하면 지운다. 남아 있으면 다음 시작이 그 버전을 `bad` 로 적고 exe 안의 코드로 간다. 더 새 버전이 오면 다시 시도한다. (한계: 런처를 거의 동시에 두 번 띄우면 둘째는 첫째의 `pending` 을 죽은 것으로 보고 baseline 으로 간다. 해롭지 않고 다음 릴리스에서 풀린다.)
- **끄기**: 환경변수 `MM_NO_CODE_UPDATE=1` 또는 `--public-key-file`(시험용 키)이 있는 실행은 건드리지 않는다. 안내는 `<설정 폴더>/launcher-code.log` 에 남는다(64KB 까지).
- **exe 진입 파일에 필요한 몇 줄**(클라이언트 PC, [SELF_UPDATE.md](./SELF_UPDATE.md) 5절):

  ```python
  session = None
  try:
      from launcher import bootstrap
      session = bootstrap.use_newest_code(sys.argv[1:], BUNDLE_DIR)     # BUNDLE_DIR: getattr(sys, "_MEIPASS", None)
  except Exception:
      pass                                                              # 어떤 일이 있어도 baseline 으로 창은 뜬다
  from launcher_gui.app import main                                     # 디스크의 코드를 골랐다면 이미 import 되어 있다
  code = main()
  if session:
      session.commit(code)
  ```
- **exe 에 넣을 것**(`make_launcher.ps1`): `launcher_version.txt`(exe 안 코드가 속한 릴리스 태그, 예 `v0.7.0`), `exe_build.txt`(정수). 둘 다 없어도 동작한다(없으면 낮은 버전 검사를 하지 않고 exe 빌드는 0 으로 본다).
- **`--selftest`**(exe 를 만든 직후, 윈도우): 코드가 쓰는 표준 라이브러리 모듈이 exe 에 모두 들어 있는지 본다. `python launcher\make_update.py assemble --root . --out <임시 폴더>` 로 **서명 없이** 코드 트리를 만들고, `MachineMusume.exe --selftest <임시 폴더> --selftest-out <결과 파일>` 이 `bootstrap.selftest(<임시 폴더>)` 를 불러 결과(None 이면 통과)를 **파일과 종료 코드(0 통과, 1 실패)** 로 알린다(`--noconsole` exe 는 `sys.stdout` 이 `None` 이라 출력을 읽을 수 없다). 이 처리는 `app.main` 이 `stdout` 을 바꾸기 앞에 해야 한다.
- **창에 어느 코드로 떴는지 보이기**: `bootstrap` 이 환경변수 `MM_LAUNCHER_CODE` 에 `런처 코드: 디스크 v0.7.0` 또는 `런처 코드: exe 에 든 것` 을 적는다. `Session.describe()` 와 같다. 두 창을 동시에 띄워도 코드 폴더는 `code.lock` 으로 한쪽씩 바꾼다.
- **코드 묶음에서 뺀 것**: 시험, 문서, `make_*`, `update_public_key.txt`, `runtime_manifest.*`, `build_exe.bat`, `exe_entry.py`, `entry.py`, `assets/`. 새 코드가 exe 에 없는 표준 라이브러리 모듈을 쓰면 import 가 실패하고 baseline 으로 돌아간다(그러니 그런 변경은 exe 를 다시 만들고 `min_exe` 를 올린다: `make_update.py build --channel code --min-exe N`).

PyInstaller 는 `from launcher import __main__` 를 따라가지 못해서 exe 가 멈춘다. `import launcher.__main__` 또는 `from launcher.__main__ import ...` 로 쓴다(`exe_entry.py` 는 그렇게 한다).

## 옛 서버 IP 청소 (`scrub.py`)

서버를 도메인 이름으로 옮긴 뒤에도 옛 프로그램이 평문으로 남긴 서버 IP 가 이 PC 의 파일에 있을 수 있다(`launcher.json`, `client.json`, 로그). 설정 폴더를 보내거나 화면을 공유하면 새고, 저장돼 있으면 새 프로그램이 도메인 대신 그것을 쓰기도 한다.
그래서 **런처를 실행할 때마다**(`run()` 맨 처음) 찾아서 지운다.

- **옛 IP 의 기준**: 코드에 IP 값을 적을 수 없어서(저장소와 업데이트 묶음은 누구나 받는다) 값이 아니라 **모양**으로 본다. 도메인이 아니라 **공인 IP 주소 형태**(IPv4 점 넷, IPv6)인 서버 주소는 저장해 두지 않는다. 루프백, 사설망(10.x, 172.16~31.x, 192.168.x), 링크 로컬, 같은 망 공유 주소(100.64~127.x)는 서버의 공인 IP 일 수 없어 건드리지 않는다.
- **보는 파일**: 런처 설정 폴더(`%LOCALAPPDATA%\MM`)와 클라이언트 설정 폴더(`%APPDATA%\MachineMusume`, `MACHINEMUSUME_CONFIG_DIR`)의 **바로 아래 파일**. `*.json` 은 서버 주소 자리(`server`, `host`, `host_enc`)가 옛 IP 면 **그 항목만** 지우고(나머지 설정은 그대로), `server.mm`(창이 가려 저장한 주소)은 풀어서 옛 IP 면 파일을 지우고, `*.log` 같은 글 파일은 IPv4 주소를 `(서버 주소)` 로 바꾼다.
- **안 건드리는 것**: 하위 폴더(`app/`, `code/`, `models/`, `replays/`), 1MiB 넘는 파일, 글이 아닌 파일, 링크, 서명 목록으로 검증하는 프로그램 파일. 실행 중인 프로그램이 쓰고 있어 못 고치는 파일은 건너뛴다. 못 푸는 `server.mm`(다른 PC나 다른 계정의 것)도 그대로 둔다.
- **`--config-dir` 로 런처 설정 폴더를 바꾼 실행**(시험, 개발)은 클라이언트 설정 폴더를 건드리지 않는다(`MACHINEMUSUME_CONFIG_DIR` 이 있으면 그 폴더는 본다).
- **주소를 출력하지 않는다**: 알림은 `옛 서버 IP 흔적을 지웠습니다: launcher.json(옛 서버 주소 항목을 지웠습니다), ...` 처럼 파일 이름과 한 일뿐이다. 청소가 어떤 오류로 실패해도 런처는 멈추지 않는다.
- **한계(정직하게)**: ① exe 안에 박힌 옛 주소는 새 exe 를 만들어 나눠 줘야 사라진다. ② 이 PC 밖에 복사해 둔 파일, 셸 기록, 네트워크 로그는 못 지운다. ③ **창도 `run()` 보다 먼저 청소한다**(C-42): `tools/launcher_gui/app.py` 의 `Backend.__init__` 이 `hide_saved_server` 보다 먼저 `scrub.clean_previous_ip` 를 불러서, 옛 프로그램이 `launcher.json` 에 남긴 IP 가 `server.mm` 으로 옮겨져 그 IP 로 접속하는 일이 첫 실행부터 없다. 알림 줄은 모아 뒀다가 서버 주소가 정해진 뒤에 로그로 낸다. 윈도우에서 `mm2.`(DPAPI)로 가린 `server.mm`/`host_enc` 도 지워지고 도메인 것은 남는 것을 확인했다(다른 계정의 `mm2.` 는 못 확인).
- 표준 라이브러리는 `os`, `re`, `json`, `importlib` 만 쓴다(이미 나간 exe 에 없는 모듈을 부르면 코드 갱신 전체가 거절된다). 시험은 `test_scrub.py`.

## 실행 환경(runtime) 검증

runtime(임베디드 파이썬 + 고정 의존성, 약 330MB, 3천여 개 파일)은 크기 때문에 서버가 내려 주지 않고 **exe 안의 zip** 에서 풀린다. 프로그램 파일처럼 서버의 서명된 목록으로 검증할 수 없으므로,
**exe 가 품은 서명된 runtime 목록**(`launcher/runtime_manifest.json`, `runtime_manifest.sig`, 업데이트와 같은 키로 서명)으로 대조한다. 목록이 exe 안에 있어서 설치 폴더의 파일을 지워도 검증을 피할 수 없다.

**실행하기 전마다**(설치 폴더에 `runtime/` 이 있고 목록이 내장돼 있을 때, `--no-launch` 포함):

| 확인 | 동작 |
|---|---|
| 목록의 서명 | 내장된 공개키로 검증한다. 틀리면 실행하지 않는다 |
| 낯선 파일, 링크 | 목록에 없는 파일(`.py`, `.dll`, `__pycache__` 의 `.pyc` 포함)과 링크는 **지우고** 계속한다 |
| 빠진 파일, 크기가 다른 파일 | 실행하지 않는다(**종료 코드 6**). 런처는 고칠 수 없다: 창이 exe 의 zip 에서 runtime 을 다시 풀어야 한다 |
| 내용(SHA-256) | 처음(또는 목록이 바뀐 뒤)에는 **전부** 해시한다. 통과하면 파일마다 (크기, 수정 시각)을 `설치폴더/runtime.check.json` 에 적는다. 그 뒤에는 **코드를 직접 싣는 파일**(`.py .pyc .pth ._pth .exe .zip .bat ...`, `python*.dll`, `vcruntime*.dll`)만 매번 해시하고, 큰 `.dll`/`.pyd` 는 (크기, 수정 시각)이 달라졌을 때만 해시한다 |

**걸리는 시간(실측, 윈도우 11, 실제 runtime 3,346개 파일 341MB, C-20):** 빠른 확인은 **2.1초**(해시 1,127개: `.py`/`.pyc` 가 많다), 전체 해시는 **4.2초**다. 다만 **방금 zip 에서 푼 직후의 첫 확인은 14~45초**까지 걸렸다(이 PC 의 실시간 백신이 새로 쓴 파일을 처음 읽을 때 가로채는 것으로 보인다). 설치 직후 첫 실행이 길 수 있다. (리눅스의 합성 runtime 은 1.4초 / 0.35초였다.)

**한계:** 사용자 PC 에서 파일을 쓸 수 있는 프로그램은 같은 크기로 `.dll` 을 바꾸고 수정 시각과 `runtime.check.json` 까지 맞출 수 있다. 이 검증이 잡는 것은 **실수로 깨진 파일, 낯선 파일을 떨어뜨리는 식의 바꿔치기, 반쯤 풀린 설치**다.
그 PC 의 관리자 권한을 가진 공격자나 exe 자체의 바꿔치기(exe 의 코드 서명이 막는다. 아직 안 했다)는 막지 못한다. 필요하면 `hash_all=True` 로 전부 확인할 수 있다(`python launcher\make_runtime.py verify <runtime 폴더>`).

**시험용 실행**: `--public-key-file` 로 시험용 키를 준 실행은 내장된 목록을 쓰지 않는다(그 키로는 내장된 목록의 서명을 확인할 수 없다). 시험에서는 `--runtime-manifest 목록.json`(옆에 같은 이름의 `.sig`)으로 직접 준다.

### runtime 목록 만들기 (runtime 을 다시 만들 때마다)

```
# 1. 클라이언트 PC(윈도우): exe 에 넣을 runtime zip 으로 목록을 만든다. 서명 전의 목록이라 비밀이 없다
python launcher\make_runtime.py list dist\runtime.zip --id py312-20261117 --out tools\runtime\runtime_list.json
#    -> 커밋해서 서버 PC 에 알린다(경로 규칙에 어긋나면 한꺼번에 알려 준다)
# 2. 서버 PC: 같은 서명 키로 서명해서 launcher/ 에 놓는다(결과 파일의 주인은 저장소 폴더의 주인으로 둔다)
sudo python3 launcher/make_runtime.py sign tools/runtime/runtime_list.json --key /etc/machinemusume/update-signing.key
#    -> launcher/runtime_manifest.json, runtime_manifest.sig 를 feature 브랜치로 커밋한다(공개 정보다)
# 3. 클라이언트 PC: 서명된 두 파일을 exe 에 데이터로 넣어 exe 를 만든다(공개키 파일과 같은 방식: --add-data "...;.")
# 4. 확인: 풀어 둔 runtime 폴더를 전부 대조한다
python launcher\make_runtime.py verify C:\...\app\runtime
```

- **목록은 exe 에 넣는 바로 그 zip 으로 만든다.** 폴더를 다시 만들면 `.pyc` 처럼 만들 때마다 달라지는 파일의 해시가 달라서 검사가 실패한다.
- runtime 을 바꾸면(의존성이나 파이썬 버전) 목록도 새로 만들어 서명하고 exe 를 다시 만든다. 이미 나간 exe 는 자기 목록으로 자기 runtime 만 인정한다.
- 경로 규칙: 상대 경로, `/` 로 나눔, ASCII(영숫자 `_ . @ + - ~ ( ) , =` 와 이름 안의 공백), `..`·드라이브·역슬래시·윈도우 예약 이름(CON 등)·끝의 점/공백·점으로 시작하는 이름 불가, 240자 이하, 대소문자만 다른 두 경로 불가.
  어긋나는 파일이 있으면 `list` 가 모두 알려 준다. 정말 필요한 파일이면 규칙을 넓힌다(서버 PC 에 알린다).

## 아직 안 한 것

- **클라이언트를 돌릴 파이썬 실행 환경**: 클라이언트 PC 가 임베디드 파이썬 + 고정 의존성을 만들어(`tools/runtime/`) exe 에 넣는다. 런처는 `설치폴더/runtime/` 의 파이썬이나 `--python` 으로 지정한 파이썬으로 실행하고, 없으면 종료 코드 5 로 알린다. **runtime 의 검증은 위 "실행 환경(runtime) 검증"이다.** 서명된 목록은 클라이언트 PC 가 만든 runtime zip 의 목록을 서버 PC 가 서명해서 만든다. **현재 `launcher/runtime_manifest.*` 는 `py312-20261117`(3,346개 파일, 341,224,068바이트)이다**(목록이 없는 빌드는 검증하지 않는다). `launcher/test_runtime.py` 의 `CommittedManifestTests` 가 서명과 `tools/runtime/runtime_list.json` 과의 일치를 지킨다.
- **exe 의 코드 서명**(윈도우 SmartScreen 경고와 exe 바꿔치기): 인증서가 필요해서 아직 안 했다.
- **런처(exe) 자체의 교체**(runtime, 파이썬 버전, 서명 키 교체): 설계 2단계([SELF_UPDATE.md](./SELF_UPDATE.md) 6절)이고 구현하지 않았다. **런처 코드 갱신(1단계)은 구현했지만 exe 진입 파일(클라이언트 PC)이 `bootstrap` 을 부르는 새 exe 가 나가기 전에는 동작하지 않는다.**
- 설치 경로를 짧게 둘 것(윈도우 경로 길이 한도 260자, `docs/CLIENT_TECH_STACK.md`): 기본값은 `%LOCALAPPDATA%\MM\app`.
- 런처 자체의 업데이트(exe 교체). 진행 상황 화면(GUI)은 클라이언트가 `tools/launcher_gui/` 에 만들었다(C-17).
- 이어 받기: 연결이 끊기면 다시 접속해서 이어 받지만, 프로그램이 중간에 죽으면 스테이징 폴더(`.u`)를 버리고 다시 받는다(합계 수백 KB 라서 충분하다).

## 시험

```
python3 -m unittest discover -s launcher        # 서명, 목록, 업데이트 로직, 릴리스 도구, 설정 (서버 없이)
python3 -m unittest discover -s tests           # 실제 서버와 붙여서: test_launcher_update.py, test_launcher_cli.py
```
