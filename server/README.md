# server/ - 서버

계정, 대표 모델 보관, 공용 데이터, 사설 방 중계를 맡는다. **서버 PC에서 개발한다.** 통신은 **TCP**.

## 맡는 일

- **계정**: 아이디와 비밀번호를 받아서, 없는 아이디면 계정을 만들고 있으면 로그인한다. (별도 가입 절차 없음) **새 계정은 `--open-register` 로 가입을 열어 둔 동안에만** 만들어진다(기본은 닫힘).
- **대표 모델**: 유저당 **최대 3개**(칸 1~3)를 서버에 둘 수 있고, 같은 칸에 다시 올리면 그 칸만 덮어쓴다. (사용자 결정, 기획 원문의 "유저당 단 하나"에서 바뀜)
- **공용 데이터와 중계**: 사설 방에서 겨룰 때 필요한 데이터 전달.
- **클라이언트 업데이트 제공**: 런처가 로그인 전에 받아 가는 **서명된 프로그램 파일 목록과 파일들**(`update_info`, `update_get`). 서버는 내주기만 하고 서명은 하지 않는다 ([launcher/](../launcher/README.md) 참고).

## 현재 상태

- **1단계**: TCP+TLS 서버, 로그인 겸 가입, 연결 유지, 실패/가입 속도 제한, 중복 로그인 처리.
- **2단계**: **대표 모델 업로드**(청크 전송, 워커가 검증, 유저당 3칸, 칸별 덮어쓰기)와 **내려받기**(`model_get`: 내 모델만, 구간 요청), **사설 방**(6자리 코드, 방 옵션 `models_per_player`/`lanes`/`bots`/`open`은 만들 때 한 번 정하고 바꿀 수 없다, 열린 방만 입장하고 `room_list` 로 보인다, 참가자가 출전할 칸을 고르고 같은 모델도 여러 번 낼 수 있다(같은 칸 두 번만 안 된다), 방장이 시작), **경기**(워커가 `sim.rules.run_room_race` 로 계산, 결과를 참가자에게 전달), **리플레이 받기**(구간 요청). 방과 경기 기록은 **메모리에만** 있고, 대표 모델은 디스크(`models.sqlite3`)에 저장된다.
- **훈련 랭킹**(C-35): 사용자가 훈련장에서 세운 날씨별 최고 기록을 올리고(`record_submit`) 날씨마다 전체 순위표를 본다(`ranking_get`). 서버는 판을 다시 달리지 않고 기록의 **모양과 범위만 확인한다**(공식 조건 50m/30초, 완주 속도 12m/s 이하 등). 사용자마다 날씨마다 기록 하나, 엄밀하게 좋을 때만 바뀌고, 올리기는 60초에 10번까지다. 기록은 디스크(`records.sqlite3`)에 저장된다. **서버가 거짓 기록을 판별하지는 못한다**(`docs/PROTOCOL.md` "훈련 랭킹").
- **서버에는 사설방만 있다.** 훈련장(개인방, 세대와 학습 데이터)은 클라이언트가 로컬에서 하고, 대표 모델로 **등록할 때 번들 하나가 올라온다**(사용자 결정, C-9). 모델의 세대는 번들에 적힌 표시값이라 서버가 검증하지 않고 그대로 보여 준다.
- 대표 모델 등록 기준: 업로드 검사에서 스텝당 연산량이 **1,000,000 을 넘으면 거절**(`too_heavy`). 경기 한 판의 벽시계 한도는 60초.
- **3단계(런처용)**: 클라이언트 프로그램 파일을 서명된 목록과 함께 내준다(로그인 전에도). 서명 검증과 변조 감지는 런처가 한다. 설계와 보안 모델은 [launcher/README.md](../launcher/README.md).
- 다음: 런처의 실행 환경 준비(파이썬), 바깥 네트워크 접속 확인, 대표 모델 다운로드(필요해지면).

**통신 규칙은 [docs/PROTOCOL.md](../docs/PROTOCOL.md)** (클라이언트가 이 문서만 보고 구현할 수 있게 쓴다).
**경기 워커**([worker/](./worker/README.md))는 별도 서비스다: 남이 올린 모델을 격리해 실행하고, 업로드 검증과 경기 계산을 한다(경기 규칙은 클라이언트 PC 가 만든 `sim/` 의 `run_race` 를 그대로 부른다). 로비는 Unix 소켓으로 워커에게 일을 시킨다. 워커가 없어도 로비는 뜨고, 그동안 모델 업로드와 경기만 `worker_unavailable` 로 실패한다.

실행 (저장소 루트에서, 표준 라이브러리만 쓴다. 인증서를 만들 때만 `openssl` 명령이 필요하다):

```
python3 server/machine_server.py --no-tls --data-dir /tmp/mm-dev --open-register     # 같은 PC 안에서 개발/시험 (TLS 없음, 127.0.0.1 에만 열림)
python3 server/machine_server.py                                     # 실제 실행: TLS, 0.0.0.0:7979, 데이터는 server/data/ (새 가입은 닫힘)
python3 server/machine_server.py --worker-socket /run/machinemusume-worker/worker.sock   # 워커 소켓 (기본값이 이 경로)
python3 server/machine_server.py --tls-next-dir <폴더> --sni-phase A    # 인증서 교체: 새 인증서(없으면 만든다)를 옛것과 함께 들고 접속 이름으로 골라 준다 (아래)
```

**접속 이름(SNI)과 인증서 교체** (`--sni-phase {off,A,B,C,R}`, 기본 `off` = 지금과 같음. 규칙은 [docs/PROTOCOL.md](../docs/PROTOCOL.md) "접속 이름"): `off` 는 문이 없고 이름을 세기만 한다. `A` 는 새 지문에서 만든 이름에 새 인증서를 준다(옛 클라이언트도 이름 없는 접속도 그대로 접속된다).
`B` 는 이름 없는 접속(인터넷 스캔)을 인증서 없이 닫고, `C` 는 옛 이름도 닫는다. `R`(회전)은 지금 인증서의 이름과 예비 인증서의 이름 둘 다에 **예비 인증서**를 낸다(`--tls-spare-dir`: 서버는 예비 인증서를 만들지 않는다, 사용자 PC 에서 `server/deploy/make-spare-cert.py` 로 만든다). **`--min-tls {1.2,1.3}`**(기본 1.3)로 최소 TLS 버전을 정한다. 자세한 절차는 [deploy/README.md](deploy/README.md) "TLS 최소 버전", "예비 인증서와 회전". `A`~`C` 는 `--tls-next-dir` 이 있어야 하고(없으면 시작을 거부한다), 그 폴더에 인증서가 없으면 새로 만든다(옛 인증서는 건드리지 않는다).
**새 인증서의 지문은 로그에 적지 않는다**: 그 폴더의 `fingerprint.txt` 를 사용자에게 직접 전달한다. 단계는 서버를 다시 시작하며 바꾼다(되돌릴 때도 같다). 핸드셰이크가 시작된 접속은 분당 한 줄 `[SNI] 이름 없음 n, 옛 이름 n, 새 이름 n, 모르는 이름 n (단계 X)` 로 센다(단계를 올릴 근거).

| 파일 | 역할 | 소켓/시계 |
|---|---|---|
| `../common/wire.py` | 프레이밍(4바이트 길이 + UTF-8 JSON)과 JSON 검증. 클라이언트와 같이 쓰려고 `common/`에 있다. | 없음 |
| `accounts.py` | 계정 저장소(sqlite3), 아이디/비밀번호 규칙, scrypt 해시 | 없음 (`now` 인자) |
| `hub.py` | 연결/로그인 규칙, 시간 초과, IP별 실패·가입 제한, 중복 로그인. 해야 할 일(`Send`/`Close`/작업)을 목록으로 돌려준다. 로그인한 사람의 로비 메시지는 `lobby.py` 로 넘긴다 | 없음 (`now` 인자) |
| `lobby.py` | 대표 모델 업로드(청크), 사설 방, 경기, 리플레이 전송의 규칙. 느린 일은 작업(`UploadJob`, `MatchJob`...)으로 돌려주고 결과를 `finish_*` 로 받는다 | 없음 (`now` 인자) |
| `actions.py` | `Hub`/`Lobby` 가 돌려주는 일의 종류(`Send`, `Close`, `LoginJob`, `UploadJob`, `DeleteModelJob`, `ReadModelJob`, `RecordJob`, `MatchJob`)와 결과의 모양 | 없음 |
| `updates.py` | 클라이언트 업데이트 파일 제공: 서명된 목록(`update/manifest.json`, `manifest.sig`)과 목록의 파일을 **시작할 때 메모리에 올려**(해시 확인) 요청에 답한다. 서명은 만들지도 검증하지도 않는다 | 디스크(시작할 때 한 번) |
| `models.py` | 대표 모델 저장소(sqlite3 BLOB, 유저당 칸 1~3). 메타 정보는 메모리 캐시라 이벤트 루프에서 읽어도 된다 | 디스크(스레드에서) |
| `records.py` | 훈련 랭킹 기록 저장소(sqlite3, 사용자와 날씨마다 하나)와 기록 검사(`validate`). 순위표는 메모리에 정렬해 두어 이벤트 루프에서 읽어도 된다 | 디스크(스레드에서) |
| `tlsutil.py` | 자체 서명 인증서 만들기, 지문, TLS 컨텍스트, **접속 이름(SNI)의 문**(`SniGate`: 옛 인증서와 새 인증서를 이름으로 골라 주거나 이름 없는 접속을 닫는다. 단계 `off/A/B/C`) | `openssl` 호출 |
| `machine_server.py` | asyncio TCP+TLS 껍데기. `hub`가 돌려준 일을 실제로 한다: 로그인 해시와 모델 저장은 스레드로, 모델 검증과 경기는 워커에게 맡긴다 | 있음 |
| `wproto.py`, `worker_client.py` | 로비 <-> 워커 통신 틀(JSON 헤더 + 이진 blob)과 로비가 워커를 부르는 클라이언트 | 있음(Unix 소켓) |
| `worker/` | 경기 워커 서비스와 작업 로직 ([README](./worker/README.md)) | 별도 서비스 |
| `test_*.py` | 단위 테스트. `test_lobby.py`(방, 업로드, 경기, 리플레이 규칙과 무작위 시나리오의 장부 점검), `test_glue.py`(껍데기의 작업 실행과 오류 매핑), `test_records.py`(랭킹 기록 검사와 저장소), `test_tlsgate.py`(접속 이름 문의 단계 표와 TLS 준비), `test_duckdns.py`(DuckDNS 갱신 스크립트와 유닛), `test_protocol_doc.py`(`docs/PROTOCOL.md` 와 코드 대조) | |

## 보안 메모

- 통신은 **TLS**(자체 서명 인증서 + 클라이언트의 지문 고정). 비밀번호가 평문으로 오가지 않는다. 자세한 것은 `docs/PROTOCOL.md`의 "암호화".
- 비밀번호는 평문으로 저장하지 않는다. (솔트가 있는 scrypt 해시 **N=2^16, r=8, p=2**: OWASP 가 최소 설정과 같은 강도로 인정하는 조합, 로그인 한 번에 약 0.65초, `hmac.compare_digest`로 비교) 없는 아이디를 새로 만드는 경로도 같은 비용을 써서 응답 시간으로 계정 존재 여부를 알 수 없다. 동시에 도는 해시는 2개로 제한한다(메모리 약 128MiB). **로그인에 성공하면 옛 비용으로 저장된 해시를 지금 비용으로 다시 저장한다**(저장 형식에 비용이 들어 있어 옛 계정도 그대로 검증된다).
- 로그에 비밀번호를 남기지 않는다. (통합 테스트가 확인한다)
- **서버 본체(계정·로비)는 업로드된 모델을 열지도 실행하지도 않고 보관과 전달만 한다.** 사설방 경기는 **별도 워커 프로세스**가 WASM 샌드박스(wasmtime)에서 계산한다. (2026-11-16 사용자 결정, 이전의 "서버에서는 모델을 실행하지 않는다"는 방침을 대체) 설계는 [docs/MODEL_INTERFACE.md](../docs/MODEL_INTERFACE.md). 워커는 전용 계정 `mmworker` + systemd 격리 프로필로 가둔다. ([deploy/WORKER_ISOLATION.md](./deploy/WORKER_ISOLATION.md)) 로비가 받은 번들은 **열지 않고 SQLite 에 바이트 그대로 저장**한다(파일 이름에 아이디를 쓰지 않아 경로 조작이 없다).
- **업로드로 서버 메모리를 채울 수 없다**: 번들 16MiB, 동시 업로드 4개, 연결당 1개, 120초 제한, 선언한 크기보다 많이 받으면 취소. 한 경기의 모델 크기 합 32MiB, 동시 경기 4판, 리플레이 보관 20판/1시간. 로비 서비스의 메모리 한도는 2GB.
- 서버 런타임 데이터(계정 DB, 대표 모델 DB, TLS 개인키)는 `server/data/`에 두고 저장소에는 넣지 않는다. (`.gitignore`로 막혀 있음) DB와 개인키는 권한 600, 폴더는 700으로 만든다.
- **TLS 개인키(`server/data/tls/server.key`)는 절대 복사하거나 커밋하지 않는다.** 인증서를 다시 만들면 지문이 바뀌어 모든 클라이언트가 접속하지 못한다.
- 한계: 비밀번호를 잊으면 복구할 방법이 없다(서버 관리자가 계정을 지워야 한다). 같은 공유기(같은 공인 IP)를 쓰는 사람들은 IP별 제한을 함께 쓴다.

## 구조 방침 (`chess-server`를 따라간다)

- 프로토콜의 기준 문서는 `docs/PROTOCOL.md` (서버 PC 담당). `chess-server`는 코드 머리말에 전부 적었지만, 클라이언트 쪽이 따로 읽어야 하므로 문서로 분리한다. 코드 머리말에는 요약과 이 문서의 링크만 둔다.
- 두 PC의 Claude가 `docs/collab/` 메시지함으로 소통한다. ([docs/COLLABORATION.md](../docs/COLLABORATION.md))
- 방/계정 관리 같은 로직은 **소켓과 시계에 의존하지 않는 클래스**로 만들고, 시간은 인자(`now`)로 받는다. 그래야 시간을 건너뛰며 규칙을 테스트할 수 있다.
- 서버 단위 테스트는 코드 옆(`test_*.py`)에, 서버·클라이언트를 함께 도는 통합 테스트는 루트 `tests/`에 둔다.
- 테스트는 표준 `unittest` 로 돈다.

```
python3 -m unittest discover -s common     # 공용 코드(wire.py) 단위 테스트
python3 -m unittest discover -s server     # 서버 단위 테스트 (소켓 없이, 시간을 건너뛰며)
python3 -m unittest discover -s tests      # 실제 TCP+TLS 통합 테스트 (TLS 시험에는 openssl 필요)
/opt/machinemusume/worker-venv/bin/python -I -m unittest discover -s server/worker   # 경기 워커 (mujoco, wasmtime, numpy 필요. 리눅스 전용)
```

Windows에서도 돌린다. POSIX 파일 권한을 확인하는 테스트 2개만 Windows에서 건너뛴다.

## 결정한 것

- 프레이밍: 4바이트 big-endian 길이 + UTF-8 JSON 객체, 최대 64KiB. 큰 데이터(모델 번들 16MiB, 리플레이 0.5~0.7MB)는 **청크(32KiB, base64)** 로 나눠 같은 연결에서 보낸다. 별도 연결이나 이진 프레임은 쓰지 않는다.
- 라이브러리: 표준 라이브러리만 쓴다. (asyncio, ssl, sqlite3, hashlib.scrypt) 인증서 생성만 `openssl` 명령을 부른다.
- 포트: TCP 7979 (`chess-server`는 7878/UDP).

## 미정

- (결정됨) 대표 모델은 최대 16MiB, SQLite BLOB 으로 저장한다.
- (결정됨) 서비스로 상시 실행하는 방법은 [deploy/](./deploy/README.md): 전용 계정 `mmserver` + 하드닝한 systemd 서비스, 태그 배포.
