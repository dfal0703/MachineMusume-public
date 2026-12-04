# tools/runtime - 클라이언트를 돌릴 파이썬 runtime 만들기

런처가 클라이언트를 `설치폴더\runtime\python.exe -E -s -B -m client`로 실행하려면 **사용자 PC에 파이썬을 설치하게 하지 않고도** 돌 수 있는 파이썬 환경이 필요하다(S-10 부탁 3). python.org의 **임베디드 파이썬**에 `client/requirements.txt`의 **고정 버전 의존성**을 넣고 쓰지 않는 것을 줄여서 만든다.

```
powershell -ExecutionPolicy Bypass -File tools\runtime\build_runtime.ps1 -Out C:\경로\runtime -Zip
```

윈도우에서만 된다. `-Out`을 생략하면 `dist\runtime`(저장소가 무시하는 폴더)에 만든다. 이미 있는 폴더는 덮어쓰지 않는다. 시험을 이 runtime으로 돌려 보려면 `-KeepTestModule`을 붙인다(`QtTest` 유지, 배포용에는 넣지 않는다).

## 하는 일

1. **임베디드 파이썬 3.12.10**(10.6MB)을 받는다. **SHA-256(`4acbed6d...`)과 Python Software Foundation의 코드 서명을 확인**하고 다르면 멈춘다.
2. 고정 버전 의존성을 `Lib\site-packages`에 설치한다(바이너리 휠만): PySide6 6.12.0, MuJoCo 4.0.1, numpy 2.5.5, wasmtime 51.0.0.
3. 런타임에 쓰지 않는 것을 지운다(아래 표).
4. `python312._pth`를 쓴다(아래 "발견한 것 1").
5. 연기 시험: `numpy`, `mujoco`, `wasmtime`, `PySide6`(Qt Quick 3D)를 불러 본다.

## 측정 (이 PC, Windows 11, 2026-11-17)

| | 만든 직후 | 줄인 뒤 (배포용) |
|---|---|---|
| 크기 | 491MB | **327MB** (압축하면 **120MB**) |
| 파일 수 | 약 11,700개 | **3,520개** |
| 가장 긴 상대 경로 | 169자 | **110자** |
| 만드는 시간 | | 약 3분 (받기와 설치 포함) |

기본 설치 경로(`%LOCALAPPDATA%\MM\app\runtime`)에 사용자 이름 32자를 붙여도 가장 긴 경로가 약 180자라서 윈도우의 260자 한도 안이다. **지금 방식의 경로 길이 문제는 없다.**

줄인 것(총 약 164MB): 번역 파일(15.5MB), 도구용 `metatypes`(13.9MB), 개발 도구 exe(`designer`, `qmlls` 등 13.8MB)와 Designer 라이브러리(7.3MB), 쓰지 않는 Qt 모듈(3D, Charts, Multimedia, Pdf, Sensors 등 약 37MB)과 ffmpeg(18.7MB), **Qt Quick Controls의 `Basic`이 아닌 스타일**(18.5MB), 쓰지 않는 플러그인, `.pyi` 타입 힌트(4.7MB), MuJoCo가 자기 뷰어 창용으로 끌고 온 `OpenGL`, `glfw`, `mujoco_studio`, `websockets`(24MB), wheel에 딸려 온 빌드 찌꺼기(`objects-*` 폴더와 `.obj`), `.dist-info`.

가장 큰 것은 그대로다: `.dll` 266개 193MB(Qt와 MuJoCo, numpy의 BLAS), `.pyd` 73개 67MB. `opengl32sw.dll`(19.7MB, 그래픽 드라이버가 없는 PC의 소프트웨어 렌더링 대비)은 일부러 남겼다.

## 발견한 것

1. **`python312._pth`가 있으면 작업 폴더가 import 경로에 들어가지 않는다.** 임베디드 파이썬은 `_pth` 파일이 있으면 `-I`처럼 동작해서 런처가 설치 폴더에서 `-m client`를 실행해도 `client`를 찾지 못한다(`No module named 'client'`). `_pth`에 **`..`**(`_pth` 파일 기준 상대 경로, 곧 `runtime`의 부모인 설치 폴더)를 넣어서 풀었다. **그래서 runtime은 반드시 `<설치 폴더>\runtime`에 있어야 한다.**
2. **Qt Quick Controls의 스타일을 명시해야 한다.** 스타일을 지정하지 않은 뷰어가 윈도우 기본 스타일(`Windows`, 그 대체인 `Fusion`)을 찾다가 줄인 runtime에서 뜨지 못했다. 윈도우 버전마다 기본 스타일이 다르다는 점도 위험이라서 **뷰어도 앱처럼 `Basic`으로 고정**했다(`client/viewer/main.py`). `Basic`은 버튼의 기본 여백이 커서 뷰어 하단 줄이 넘쳤기에 버튼 크기도 고정했다(`Scene.qml`).
3. **`pip install`이 `runtime` 안에 `__pycache__`를 만든다**(312개). 관리하는 폴더(`client sim sdk common`) 밖이라 S-10의 "관리하는 폴더 안에 `__pycache__`를 만들지 않는다"는 규칙과는 무관하고, 실행 속도에는 도움이 된다(`-B`는 읽기만 하고 쓰지 않는다).

## 검증한 것

- 줄인 runtime으로 시험을 돌렸다: `client/net` 149개, `client/app` 39개(모든 QML을 읽고 경고를 검사), `client/training` 105개, `sim` 189개가 통과한다.
- 뷰어가 Qt Quick 3D와 MuJoCo, WASM 샌드박스를 써서 장면을 그린다(화면을 직접 확인).
- **런처 exe → 서명된 업데이트 받기 → `runtime\python.exe -E -s -B -m client`로 클라이언트 실행**을 처음부터 끝까지 돌렸다. `--python`을 주지 않아도 런처가 `설치폴더\runtime\python.exe`를 스스로 찾는다. 설치 폴더(관리하는 폴더)에 `__pycache__`가 생기지 않는다.

## 아직 정하지 않은 것, 확인하지 못한 것

- **runtime은 이제 서명된 목록으로 검증된다**(서버 PC, S-14). exe가 품은 `launcher/runtime_manifest.json`(+`.sig`)과 설치된 `runtime\`을 런처가 실행 전마다 대조한다. 목록은 **exe에 넣는 그 zip**으로 만든다: `python launcher\make_runtime.py list dist\runtime.zip --id <식별값> --out tools\runtime\runtime_list.json`(서명 키는 필요 없다). 서버 PC가 서명하면 `tools\package\make_launcher.ps1 -RuntimeZip dist\runtime.zip`이 두 파일과 그 zip을 함께 exe에 넣는다. 서명 전에는 검증이 꺼져 있다. 경로 규칙(대괄호, 점으로 시작하는 이름 불가) 때문에 `build_runtime.ps1`이 numpy `f2py` 시험 폴더와 MuJoCo Studio 글꼴을 runtime에서 뺀다. 한계(같은 크기로 바꾼 `.dll`과 수정 시각까지 맞춘 경우, 관리자 권한 공격자, exe 바꿔치기)는 `launcher/README.md`.
- **runtime을 어떻게 배포하는가.** 압축해도 120MB라서 프로그램 파일(약 0.4MB)을 내주는 서버의 업데이트(`update_get`, 연결당 128MiB 한도)에 싣기에는 빠듯하다. 설치 프로그램에 넣거나 별도로 내려받게 하는 방법이 있다. 저장소가 비공개라 GitHub에서 받게 할 수는 없다.
- **다른 PC에서의 확인.** 이 PC 한 대에서만 확인했다. 그래픽 드라이버가 없거나 오래된 PC, 윈도우 10, 파이썬이 하나도 없는 깨끗한 PC에서 설치해서 돌려 본 적이 없다.
- 의존성(`client/requirements.txt`)을 바꾸면 runtime을 다시 만들어야 한다. 파이썬 버전이나 임베디드 zip의 해시를 바꿀 때는 스크립트의 `$Version`, `$EmbedSha256`을 함께 고친다.
