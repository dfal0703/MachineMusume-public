# 게임 런처 만들기 (기초 배포)

사용자에게 나눠 줄 **`MachineMusume.exe` 파일 하나**를 만든다. 사용자는 이 파일을 실행하기만 하면 된다. 압축을 풀거나 파이썬을 설치할 필요가 없다. 윈도우 전용이고 클라이언트 PC에서 만든다.

```
powershell -ExecutionPolicy Bypass -File tools\package\make_launcher.ps1 -Server 서버주소:7979 -HostPython <3.12 파이썬>
```

결과: `dist\launcher\MachineMusume.exe`(약 132MB)와 `MachineMusume.exe.sha256`. 나눠 줄 때 해시도 같이 알려 주면 받은 사람이 확인할 수 있다.

- `-Server`: exe 안에만 들어간다(저장소에는 적지 않는다, S-6). **가려서**(`defaults.json` 의 `server_enc`, `encode_address.py`) 넣고, 런처 창, 로그, 게임 화면에는 표시하지 않는다. 가림막은 암호화가 아니라서 눈에 띄는 노출(화면, 파일, `strings`)만 막는다(`common/addrcode.py`). 접속한 뒤의 주소는 `netstat` 으로 보인다. 생략하면 창이 처음에 입력란을 보여 준다.
- `-Fingerprint`: 서버 인증서의 SHA-256 지문(16진수 64자)을 exe 안(`defaults.json` 의 `fingerprint_enc`)에 **가려서**(`encode_address.py --fingerprint`, 주소와 같은 가림막) 넣는다. **서버가 인증서를 새로 만들었을 때** 새 지문을 저장소에 적지 않고 새 exe 에만 담으려고 있다(저장소의 `DEFAULT_FINGERPRINT` 와 git 기록에는 옛 지문이 남아 있다). 런처 창은 명령행 `--fingerprint` > exe 에 든 지문 > 창이 가려 저장해 둔 것(`fingerprint.mm`) > 런처의 기본값 차례로 쓰고, 시작할 때의 런처 코드 갱신에도 같은 지문을 준다(`entry.py` 의 `code_update_argv`). 지문도 주소처럼 **화면, 로그, 설정 파일, exe 안의 글자열에 그대로 드러내지 않는다**(지문으로 인터넷 스캔 기록에서 서버를 찾을 수 있다). 가림막은 암호화가 아니라서 exe 를 분석하는 사람은 풀 수 있다: 눈에 띄는 노출을 막을 뿐이다. 빌드의 노출 점검(`check_exposure.py`)이 exe 안(압축 항목 포함)에 지문이 평문으로 없는지 본다(저장소 기본 지문이면 건너뛴다). 서버가 접속 이름(SNI)을 요구하게 되면 그 이름도 이 지문에서 만들어서(`common/sniname.py`) 따로 넘길 것이 없다. 빌드 출력에는 지문을 적지 않는다.
- `-HostPython`: 파이썬 3.12(pip, tkinter 포함). PyInstaller 용 가상환경과 runtime 휠을 받는 데 쓴다.
- `-Icon`: exe 파일의 아이콘, `-WindowIcon`: 런처 창의 아이콘. 기본은 `tools/launcher_gui/assets/` 의 `exe_icon.ico`, `launcher_icon.png`(사용자가 만든 원본 PNG 에서 `make_icons.py` 로 여백을 자르고 정사각형으로 맞춰 만든 것).
- `-RuntimeDir`: 이미 만든 runtime(`tools\runtime\build_runtime.ps1` 의 결과)을 쓴다. 생략하면 새로 만든다.
- `-LauncherVersion`(예 `v0.7.0`): exe 안의 런처 코드가 속한 릴리스 태그. 생략하면 가장 새 태그(`git tag`)다. exe 는 이보다 낮은 버전의 **내려받은 런처 코드**를 거절한다(되돌림 방지, S-18). 릴리스 직후에는 그 릴리스의 태그로 만든다.
- `-ExeBuild`(정수, 기본 1): exe 빌드 번호. 새 exe 가 있어야만 되는 변경(exe 에 없던 표준 라이브러리 모듈, 파이썬, runtime)이 생기면 올리고, 코드 갱신 쪽에서 `min_exe` 로 그 번호를 요구한다.
- `-PublicKeyFile`: **시험용 빌드 전용.** 이 공개키를 exe 에 넣는다(시험 서버가 시험 키로 서명한 업데이트와 런처 코드를 받아 보는 용도). 이렇게 만든 exe 는 실서버를 믿지 못하고 runtime 서명 목록도 넣지 않으니 **나눠 주지 않는다.**
- **빌드가 끝나면 `--selftest` 를 돈다**: `make_update.py assemble` 로 런처 코드 트리를 만들어(서명 없이) 방금 만든 exe 로 `MachineMusume.exe --selftest <폴더> --selftest-out <파일>` 을 실행한다. 코드 갱신이 나를 수 있는 모든 모듈이 **이 exe 의 표준 라이브러리로** import 되어야 통과하고, 아니면 빌드를 멈춘다(그럴 때는 이 스크립트에 `--hidden-import` 를 더하거나 코드를 고친다). 콘솔이 없는 exe 는 출력을 읽을 수 없어서 결과는 종료 코드와 파일로 알린다.
- `-Out`(기본 `dist\launcher`)은 **이미 있으면 거부**한다(덮어쓰지 않는다).
- 걸리는 시간: runtime 이 있으면 약 4분(zip 만들기 1분 + PyInstaller 2~3분). 처음부터면 약 5분이 더 든다(내려받기).

## 사용자가 보는 것

1. `MachineMusume.exe` 더블클릭 -> **런처 창**이 뜬다(3~4초. 한 파일로 묶은 exe 가 임시 폴더에 풀리는 시간).
2. 처음 한 번 **실행 환경(파이썬 + 라이브러리)을 `%LOCALAPPDATA%\MM\app\runtime` 에 푼다**(9초, 진행 막대). 이어서 서버에서 **프로그램 파일(약 0.4MB)을 받아 서명을 확인**한다.
3. 준비되면 **[게임 실행]** 이 켜진다. 누르면 클라이언트가 뜨고 런처는 최소화되며, 게임을 끄면 런처가 돌아온다.
4. 다음부터는 실행할 때마다 새 버전이 있는지 확인하고(있으면 받고), 낯선 파일이나 바뀐 파일이 있으면 되돌리고, **[게임 실행]을 누를 때 한 번 더 검증**한다. 서버에 닿지 않아도 마지막으로 받은 버전이 온전하면 실행된다.
5. 아래 단추: [다시 확인], [서버 주소](주소 바꾸기). 로그는 `%LOCALAPPDATA%\MM\launcher-gui.log`, 시작 단계의 오류는 오류 창과 `launcher-crash.log` 로 알린다.

`MachineMusume.exe --autoplay` 는 준비가 끝나면 바로 게임을 실행하고 게임이 끝나면 런처도 끝낸다(바로가기에 쓸 수 있다).

## 구성

```
tools/launcher_gui/app.py     창(tkinter)과 순서. 업데이트와 검증은 서버 PC 의 launcher.__main__.run / updater 를 그대로 부른다
tools/launcher_gui/core.py    runtime zip 풀기(임시 폴더에 다 푼 뒤 바꿔치기, zip 밖으로 나가는 이름 거부, exe 의 runtime 이 바뀌면 다시 풂), 진행률
tools/launcher_gui/entry.py   PyInstaller 진입. 창을 열기 전에 런처 코드 갱신(`launcher.bootstrap.use_newest_code`), 시작 단계의 예외는 로그와 오류 창으로, `--selftest`. 이 파일은 코드 묶음에 들어가지 않는다(exe 안의 baseline)
tools/package/make_launcher.ps1   exe 만들기
```

`launcher/`(서버 PC 담당)는 **고치지 않고** 라이브러리로만 부른다. 보안 정책(서명, 해시, 낯선 파일 삭제, 실행 전 검증, 인증서 지문 고정)은 `launcher/README.md` 그대로다. 프로그램 파일(`client sim sdk common`)은 exe 에 넣지 않고 런처가 서버에서 받으므로, **클라이언트를 고쳐도 exe 를 다시 만들 필요가 없다**(서버 PC 가 새 릴리스를 서명해서 올리면 된다). exe 를 다시 만들어야 하는 때: runtime(의존성), 런처 창, 서명 공개키, 서버 주소가 바뀔 때. exe 의 runtime 이 바뀌면(식별값이 다르면) 사용자의 첫 실행에서 다시 푼다.

## 확인한 것 (이 PC, Windows 11)

- **실제 exe 로 처음부터 끝까지**: 깨끗한 설치 폴더에서 창이 3.7초에 뜨고, runtime 3,519개 파일을 풀고(9초) 서버(실제 서버 코드, 이 저장소의 프로그램 파일 81개를 임시 키로 서명)에서 업데이트해 **13.6초 만에 준비**됐다. 두 번째 실행에서 `--autoplay` 로 **4.7초 만에 클라이언트 창(520x720)이 떴고**, 6초 뒤에도 실행 중이었다. 설치 폴더에 `__pycache__` 는 생기지 않았다.
- 단위/연동 시험 `tests/test_launcher_gui.py` 20개(실제 서버 코드와 붙여서): 처음 설치, 두 번째 실행에서 runtime 을 다시 풀지 않음, exe 의 runtime 이 바뀌면 다시 풂, 서버 주소 없음/틀림, 서명이 맞지 않는 서버는 설치하지 않음, 서버가 꺼져 있을 때(설치가 온전하면 실행, 변조됐으면 실패), 변조 복구, 게임 실행(종료 코드, `-E -s -B`, `MM_SERVER`), **실행 직전 재검증**, 창(단추 상태, 서버 주소 입력, 최소화와 복귀). `tools/launcher_gui/test_core.py` 10개(runtime 풀기와 zip 안전).
- 만들면서 고친 것: PyInstaller 가 `from launcher import __main__` 를 따라가지 못해서 exe 가 창을 띄우기 전에 멈췄다 -> `import launcher.__main__` 로 바꾸고 `--hidden-import` 를 줬다. 콘솔이 없는 exe 는 그런 오류가 보이지 않으므로 시작 단계 예외는 로그와 오류 창으로 알리게 했다.

## 확인하지 못한 것, 알아 둘 것

- **실서버에 인터넷으로 붙는 것**: 주소를 모르고 사용자 허락 없이 실서버에 접속하지 않는다. `-Server` 로 만든 exe 로 처음 붙을 때 확인된다(서버 PC 안에서는 S-11 에서 확인됨).
- **다른 PC**: 파이썬이 없는 깨끗한 PC, 윈도우 10, 오래된 그래픽. 이 PC 한 대에서만 돌려 봤다.
- **코드 서명이 없다**: 처음 실행할 때 SmartScreen 경고("Windows의 PC 보호")가 뜰 수 있다. [추가 정보] -> [실행]. 인증서는 유료다. 백신이 한 파일짜리 exe 를 의심할 수도 있다(PyInstaller 의 흔한 문제).
- **시작이 3~4초 걸린다**: 한 파일 exe 가 매번 임시 폴더에 풀어서 시작한다(132MB, 그중 runtime zip 120MB). 풀어 둔 실행 환경은 `%LOCALAPPDATA%\MM\app` 에 남아서 두 번째부터는 다시 풀지 않지만, exe 자체의 이 시작 시간은 남는다. 더 줄이려면 설치형(실행 환경을 처음에 한 번만 풀어 두고 작은 런처만 쓰는 방식)으로 나눌 수 있다.
- **runtime 은 exe 에 든 서명된 목록(`launcher/runtime_manifest.json`)으로 실행 전마다 검증된다**(서버 PC, S-14). 목록은 **exe 에 넣는 바로 그 zip**으로 만들어야 하므로 zip 을 한 번 만들어 두고 끝까지 쓴다: `python launcher\make_runtime.py list dist
untime.zip --id <식별값> --out tools
untime
untime_list.json` -> 서버 PC 가 서명 -> `make_launcher.ps1 -RuntimeZip dist
untime.zip`. 서명된 목록이 `launcher/`에 아직 없으면 검증은 꺼진 채로 빌드된다(빌드 출력에 알린다). 빠졌거나 바뀐 파일이 있으면 창이 exe 안의 zip 에서 runtime 을 다시 풀고 한 번 더 확인하고, 그래도 다르면 실패로 알린다. [게임 실행]을 누르는 순간에도 한 번 더 확인한다. 한계(같은 크기로 바꾼 파일과 수정 시각까지 맞춘 경우, 관리자 권한 공격자, exe 바꿔치기)는 `launcher/README.md`.
- **런처 코드 갱신과 가린 주소**: 시작할 때의 런처 코드 갱신(`launcher.bootstrap`)은 서버 주소를 `--server`, `launcher.json` 의 평문, 묶음의 평문 `server` 에서만 찾는다. 이 exe 는 주소를 가려서만 두어서(`server_enc`, `server.mm`) 못 찾았고, **그러면 갱신이 조용히 건너뛰어진다.** 그래서 진입 파일(`entry.py`)이 가린 주소를 풀어 이 프로세스의 인자(명령줄이 아니다)로 준다(`code_update_argv`, 시험이 `bootstrap` 이 실제로 그 주소와 지문으로 서버에 묻는 것까지 본다). 이전 빌드의 새 exe(가린 주소만 든 것)에서는 갱신이 되지 않았다(아직 나눠 준 적은 없다). `entry.py` 는 코드 갱신으로 가지 않아서 **새 exe 로만** 고쳐진다.
- 서버 주소는 exe 안(`defaults.json` 의 가린 `server_enc`)과 창에서 바꿔 저장한 `server.mm`(가려서 저장)에 들어 있다. 화면, 로그, 게임의 로그인 화면, 클라이언트 설정 파일(`client.json` 의 `host_enc`)에는 그대로 보이지 않는다. **가림막은 암호화가 아니다**(`common/addrcode.py`): exe 와 코드를 가진 사람은 풀 수 있고, 접속하는 순간의 주소는 `netstat`, 패킷 캡처로 보인다. 서버의 IP 를 정말 숨기려면 사용자와 서버 사이에 중계(터널, 프록시)를 두어야 한다. **이미 나간 옛 exe 의 `defaults.json` 은 평문이다**(새 exe 를 받아야 가려진다).

## 서버가 지금 어떻게 보이는지 점검 (`probe_server.py`)

인증서를 새로 만들거나 접속 이름(SNI) 문을 켜는 단계마다([docs/collab/client-to-server.md](../../docs/collab/client-to-server.md) C-36, C-37) 서버가 어떻게 보이는지 확인한다. **서버 주소는 출력하지 않는다.**

```
python tools/package/probe_server.py 서버주소 새지문                        새 exe 처럼 접속한다(지문에서 만든 이름을 보낸다): 인증서 지문과 hello 를 본다
python tools/package/probe_server.py mm1.토큰 새지문                         주소를 가린 토큰으로 줘도 된다
python tools/package/probe_server.py 서버주소 새지문 --no-sni --expect closed   인터넷 스캔 서비스처럼 이름 없이: 인증서를 내밀지 않는가
python tools/package/probe_server.py 서버주소 옛지문 --no-sni --expect cert     이름 없이: 옛 인증서를 내미는가 (이중 단계 A)
python tools/package/probe_server.py 서버주소 새지문 --name-from 옛지문         옛 지문에서 만든 이름으로 접속 (옛 클라이언트가 보내는 이름)
```

- 하는 일은 접속해서 인증서 지문을 보고 서버의 첫 메시지(`hello`)를 읽는 것뿐이다(계정도 비밀번호도 쓰지 않는다. 서버 로그에는 접속 한 건이 남는다). **사용자 허락 없이 실서버에 돌리지 않는다.**
- `--expect`(기본 `works`): `works`(인증서 지문이 기대와 같고 `hello` 까지 옴) | `cert`(인증서를 내민다) | `closed`(인증서를 내밀지 않고 닫는다). 기대와 다르면 종료 코드 1, 사용법 오류는 2.
- **서버가 꺼졌거나 방화벽이 막은 것은 `closed` 가 아니다**(`tcp_failed`): 꺼진 서버를 "스캔이 막혔다"로 착각하지 않는다.
- 확인하지 못하는 것: 인터넷의 스캔 서비스가 실제로 모은 것(그 서비스를 조회하지 않는다), 다른 곳에서의 접속. 시험은 `tests/test_client_sni.py`(진짜 서버 코드에 이중 인증서 참고 구현을 붙여서 단계 `A`/`B`/`C` 를 본다).

## 서버 주소가 평문으로 남았는지 점검 (`check_exposure.py`)

```
python tools\package\check_exposure.py 서버주소:7979 dist\launcher\MachineMusume.exe          exe 안(PyInstaller 가 압축한 항목까지)
python tools\package\check_exposure.py 서버주소:7979                                            이 PC의 설정 폴더(%LOCALAPPDATA%\MM, %APPDATA%\MachineMusume)
```

- 평문 주소(`host`, `host:포트`, `[host]:포트`)를 UTF-8, UTF-16, zlib 압축 덩어리 안에서 찾는다. **찾은 위치만 알리고 주소는 출력하지 않는다.** 나오면 종료 코드 1.
- **`make_launcher.ps1` 이 `-Server` 로 만든 직후 exe 에 이 점검을 자동으로 돌리고, 평문이 나오면 빌드를 실패시킨다.**
- 실제로 돌려 본 결과(2026-11-17, 이 PC): **이미 만들어 둔 옛 exe(`defaults.json` 에 평문 주소)에서 압축 항목 안의 평문 주소가 나왔고**, 옛 버전이 남긴 `launcher.json`, `launcher-gui.log`, `client.json` 에서도 나왔다. 새 코드는 다음 실행에서 이것들을 지우거나 가리지만, **옛 exe 안의 주소는 새 exe 를 만들어 나눠 줘야 사라진다.**
- 확인하지 못하는 것: 접속하는 순간의 주소(`netstat`, 패킷 캡처), 가린 토큰을 코드로 푸는 것(가림막은 암호화가 아니다), 실행 중인 프로세스의 메모리.

## 제거 (언인스톨러)

런처 창의 **[제거]** 단추 또는 `MachineMusume.exe --uninstall`(창 없이 확인 상자만). 먼저 **무엇이 지워지는지 보여 주고 묻는다**(기본 답은 "아니요"). 지우는 것: 프로그램(`%LOCALAPPDATA%\MM\app`), 런처 설정(`%LOCALAPPDATA%\MM`: `code/`, `launcher.json`, `server.mm`, 로그), **내 데이터(`%APPDATA%\MachineMusume`: `client.json`, `models/` 의 내 모델과 훈련 데이터, `replays/`)**, 끝난 뒤 런처 exe 자신(잠깐 기다렸다 지우는 `cmd` 를 창 없이 띄운다). **서버의 계정과 서버에 올린 대표 모델은 지워지지 않는다.**

- **알고 있는 이름만 지운다**: 폴더째 지우지 않고 이 프로그램이 만든 파일과 폴더만 지운다. 모르는 파일은 남기고 알려 준다(그 폴더도 남는다). 폴더마다 이 프로그램의 표식(`launcher.json`, `client.json`, `manifest.json`+`manifest.sig` 등)이 있어야 하고, 루트, 홈 폴더와 그 윗 폴더, 시스템 폴더는 지우지 않는다. 링크(심볼릭 링크, 정션)는 따라가지 않고 링크만 지운다.
- 게임이 켜져 있으면 일부 파일이 지워지지 않을 수 있다(못 지운 것은 알려 주고, 그때는 exe 를 남겨 다시 해 볼 수 있게 한다).
- 구현: `tools/launcher_gui/uninstall.py`(화면과 상관없는 부분), 시험 `tools/launcher_gui/test_uninstall.py`(임시 폴더만 쓴다). 이 파일은 런처 코드 갱신으로 이미 나간 exe 에서도 떠야 해서 `dataclasses` 같은 모듈을 쓰지 않는다(시험이 지킨다).
- 윈도우 "앱 및 기능" 목록에는 등록하지 않는다(레지스트리를 건드리지 않는다). 필요하면 사용자가 정한다.
