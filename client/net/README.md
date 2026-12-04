# client/net - 서버와 통신

서버(`server/`)와 주고받는 코드. **Qt를 쓰지 않는다.** 표준 라이브러리와 `common/wire.py`만 쓴다. 그래서 화면 없이 시험하고, 나중에 다른 도구(런처 등)에서도 쓸 수 있다.
통신 규칙은 서버 PC가 관리하는 [docs/PROTOCOL.md](../../docs/PROTOCOL.md)(**버전 1**)이고, 여기는 그것을 클라이언트 쪽에서 구현한 것이다. 규칙을 여기서 바꾸지 않는다.

## 구성

| 파일 | 역할 |
|---|---|
| `connection.py` | `Connection`: 스레드 하나가 접속, TLS 지문 확인, `hello`, `login`, `ping`, 재접속을 맡고 일어난 일을 `events` 큐로 내보낸다 |
| `session.py` | `Session`: 연결 이벤트를 **화면 상태**와 한국어 문구로 바꾼다. 입력 검사, 설정 저장, 재접속 카운트다운 |
| `lobby.py` | `Lobby`: 대표 모델 업로드, 사설방, 경기, 리플레이 받기. 요청과 응답을 `rid`로 맞추고 서버가 먼저 보낸 알림으로 상태를 고친다 |
| `settings.py` | 서버 주소와 인증서 지문, 설정 파일(`client.json`) 읽기·쓰기 |
| `validation.py` | 아이디·비밀번호를 서버에 보내기 전에 미리 검사 (서버와 같은 규칙) |
| `messages.py` | 서버 에러 코드와 연결 실패 이유를 사용자에게 보여 줄 한국어로 |
| `test_*.py` | Qt 없는 단위 테스트 |

서버와 실제로 붙여 보는 시험은 [tests/](../../tests/)에 있다: `test_client_connection.py`(실제 서버와 가짜 서버), `test_client_rules.py`(서버 규칙과 대조).

## 접속 순서 (PROTOCOL.md 그대로)

```
연결 -> TLS 핸드셰이크 -> 인증서 지문 확인(아무것도 보내기 전에) -> hello 받기 -> 버전 확인(비밀번호를 보내기 전에) -> login -> login_ok -> ping 주기적으로
```

- **접속 이름(SNI)**: TLS 를 맺을 때 인증서 지문에서 만든 이름(`common/sniname.py`)을 보낸다. 이름을 요구하는 서버(인터넷 스캔 서비스가 인증서를 얻지 못하게 하는 문, [docs/collab/client-to-server.md](../../docs/collab/client-to-server.md) C-36)는 이 이름이 없는 접속을 받지 않는다. 요구하지 않는 서버는 이름을 무시한다. 서버를 이름으로 확인하지는 않는다(아래 지문 고정). 서버가 이름이 틀렸다고 인증서도 없이 닫으면 `tls_failed` 로 알리고 "프로그램이나 지문이 옛것일 수 있다"고 덧붙인다.
- **TLS 1.3 만**: 최소 버전이 1.3 이다. 서버나 중간 장치가 1.2 로 내리자고 해도(다운그레이드) 응답하지 않고 `tls_failed` 로 끝낸다. 1.3 에서는 서버 인증서도 암호화되어 오간다. 이미 나간 exe 의 runtime 과 빌드한 파이썬(OpenSSL 3.0)은 모두 1.3 을 지원하는 것을 확인했다(C-49).
- **지문 고정**: 서버 인증서의 SHA-256이 설정의 지문과 다르면 즉시 끊고 비밀번호를 보내지 않는다. 새 지문을 자동으로 받아들이지 않는다. 주소와 만료일은 확인하지 않는다.
- **지문 목록(주 지문 + 예비 지문)**: 설정의 지문은 `주,예비,...`(쉼표로 이은 16진수 64자, 모두 합쳐 최대 4개)일 수 있고(`settings.parse_pins`), 접속한 서버의 지문이 **하나라도** 같으면 된다. 접속 이름(SNI)은 **첫 번째(주) 지문**에서 만든다. 예비 지문은 서버가 인증서를 미리 만들어 둔 예비 것으로 갈아도 exe 를 다시 나눠 주지 않으려고 넣어 둔다. 알리는 오류(`pin_mismatch`)의 `expected` 는 주 지문 하나다.
- **버전**: `hello`의 `v`를 지원하지 않으면(지금은 1만) `login`을 보내지 않고 끝낸다.
- **ping**: `hello`가 알려 준 간격(`ping_interval`, 15초)마다 보낸다. 그 간격 안에 `pong`이 안 오면 끊긴 것으로 본다. 너무 짧은 값이 와도 1초 밑으로는 보내지 않는다.
- **재접속**: 로그인한 뒤에 끊기면 1, 2, 4, ... 최대 30초 간격으로 다시 접속하고, 메모리에 둔 아이디와 비밀번호로 다시 로그인한다. `server_busy`는 5초 이상, `too_many_failures`는 `retry_after`초 기다린다.
- **다시 접속하지 않는 경우**: `kicked`(같은 아이디로 다른 곳에서 로그인), 버전 불일치, 지문 불일치, 클라이언트 버그를 뜻하는 에러(`bad_frame`, `bad_json`, `bad_message`, `unknown_type`, `already_logged_in`, `too_many_errors`), 자격이 거부된 경우(`wrong_password` 등). 사용자에게 알린다.
- **로그인하기 전의 실패**는 다시 시도하지 않고 끝낸다. 사용자가 고쳐서 다시 누른다.
- `server_busy`는 `hello` 대신 에러로 온다(서버 코드 확인). 이 경우도 처리한다.

## 쓰는 법

```python
from client.net.connection import Connection
from client.net.settings import ServerSettings

conn = Connection(ServerSettings(host="203.0.113.5", port=7979))     # 지문은 기본값(실서버)
conn.start("alice_1", "비밀번호는 8자 이상")                           # 스레드를 띄운다
ev = conn.events.get()                                               # Event(kind, data)
conn.stop()
```

| 이벤트 | 뜻 |
|---|---|
| `connecting` | 접속을 시작한다 (`attempt`, `reconnect`) |
| `login_ok` | 로그인(또는 가입) 성공 (`id`, `created`, `reconnected`) |
| `pong` | `ping`의 응답 (`latency` 초) |
| `lost` | 로그인한 뒤 연결이 끊겼다. `retry_in`초 뒤 자동으로 다시 접속한다 |
| `failed` | 더는 시도하지 않는다 (`code`, `phase`: 로그인 전 `login` / 로그인한 뒤 `online`) |
| `kicked` | 같은 아이디로 다른 곳에서 로그인해서 밀려났다 |
| `message` | 로그인과 연결 유지가 아닌 서버 메시지. **로비(`lobby.py`)가 여기로 받는다** (대표 모델, 방, 경기, 리플레이, 그리고 연결을 닫지 않는 에러) |
| `closed` | `stop()`으로 끝났다 |

서버로 보내려면 `conn.send({...})`다(로그인한 연결이 없으면 버리고 `False`). `conn.pending_outgoing`은 아직 못 내보낸 메시지 수라서 큰 업로드가 속도를 맞추는 데 쓴다.

## 로비 (`lobby.py`): 대표 모델 업로드, 사설방, 경기, 리플레이

연결 위에서 요청을 `rid`(문자열 `L1`, `L2`...)로 맞추고, 서버가 먼저 보내는 알림(`room_state`, `match_started`, `match_result`, `match_failed`, `room_closed`, `upload_timeout`)으로 상태를 고친다. 메서드는 기다리지 않고 요청만 보내며, 결과는 `handle(msg)`가 받아 `snapshot()`에 반영한다. 화면은 `snapshot()`을 그린다.

| 하는 일 | 메서드 | 규칙 (docs/PROTOCOL.md) |
|---|---|---|
| 대표 모델 | `refresh_models()`, `delete_model(칸)` | 접속할 때마다 서버가 기억하는 내 대표 모델을 묻는다 |
| 모델 불러오기 | `fetch_models([칸...])`, `fetch_sink` | 서버의 내 대표 모델을 이 PC로 받는다. `model_get`(칸, offset, length)를 구간마다 하나씩 보내 `model_chunk`를 이어 붙이고(리플레이와 같은 방식, 첫 응답의 `sha256`으로 확인), 번들은 `fetch_sink(칸, 번들, 서버가 알려 준 정보)`에 넘긴다(저장은 `client/app/workflow.py`). 칸마다 따로 성공하거나 실패한다. **서버가 `model_get`을 모르면(`unknown_type`) 남은 칸을 시도하지 않고 멈춘다** |
| 업로드 | `upload_many([(칸, 번들)])`, `cancel_upload()` | begin -> ready -> 청크(32KiB, base64, 응답 없음) -> end -> stored/rejected. **한 연결에서 하나씩**이라 칸을 차례로 올린다. 칸마다 따로 성공하거나 실패하고, 실패해도 그 칸의 이전 모델은 그대로다. 송신 큐가 8개 넘게 쌓이면 청크를 더 넣지 않는다 |
| 방 | `create_room(옵션, 설정)`, `join_room(코드)`, `list_rooms()`, `leave_room()`, `set_config(설정)`, `set_entry(칸들)`, `start_match()` | **방 옵션은 만든 뒤에 바꿀 수 없다**(서버가 `options_locked`). 연결이 끊기면 서버가 방에서 빼므로 방 상태를 지운다 |
| 경기 기록 | `list_matches()` | 서버는 최근 10개만 알려 준다 |
| 리플레이 | `download_replay(경기 번호)`, `has_replay`, `has_result`, `replay_paths` | 구간(32KiB)마다 하나씩 요청해 이어 붙이고 **첫 응답의 SHA-256과 비교**한 뒤에만 저장한다. 잘못된 조각(offset 어긋남, 빈 조각, total 변경)은 실패다 |

- **경기 결과(`match_result`)는 도착하는 즉시 파일로 저장한다**(`replays/<경기 번호>.json`). 경기 기록 목록(`match_list`)에는 화면에 그릴 정보(설정, 시드, 유닛 이름)가 없어서, 결과를 받은 적이 없는 경기는 리플레이를 받아도 화면으로 볼 수 없다. 서버는 경기 기록을 메모리에 최근 20판, 1시간만 둔다. 저장한 리플레이는 30개까지만 남긴다.
- 경기 번호는 파일 이름이 되므로 모양(영숫자, `_`, `-`)을 엄격히 확인해서 경로를 벗어날 수 없다.
- `Session`이 로비를 갖고 있다(`session.lobby`). 로그인하면 `connected()`, 끊기면 `disconnected()`, 서버 메시지는 `handle()`로 이어진다. 리플레이는 설정 파일과 같은 폴더의 `replays/`에 저장한다.

화면은 `Session`을 쓴다. `Session.login(주소, 아이디, 비밀번호)`가 입력을 검사하고 연결을 시작하고, `poll()`을 주기적으로 부르면 상태(`offline`, `connecting`, `online`, `reconnecting`)와 문구(`message`)가 갱신된다.

## 설정 파일

사용자 설정 폴더의 `client.json`이다 (Windows `%APPDATA%\MachineMusume\`, 그 밖 `~/.config/machinemusume/`). 환경 변수 `MACHINEMUSUME_CONFIG_DIR`로 폴더를 바꿀 수 있다.

```json
{"server": {"host_enc": "mm1.<가린 주소>", "port": 7979, "fingerprint": "<64자 16진수>", "tls": true}, "last_id": "alice_1"}
```

서버 주소는 **파일에 가려서**(`host_enc`) 쓴다. **윈도우에서는 이 사용자 계정에 묶어서**(`mm2.`, DPAPI) 가려서, 설정 폴더를 압축해 다른 사람에게 보내거나 다른 PC로 복사해도 주소가 풀리지 않는다(풀 수 없으면 "다른 PC나 다른 계정에서 복사한 파일"이라고 알리고 런처가 넘기는 주소를 쓴다). **클라이언트는 시작하자마자** 옛 버전이 평문으로 남긴 주소와 계정에 묶이지 않은 `mm1.` 를 다시 쓴다(`migrate_config`: 로그인에 성공하기를 기다리지 않는다). 연결 실패 글(`detail`)에 섞인 서버 주소도 가린다(`Connection._mask`, `describe`). 같은 PC(루프백)의 개발용 서버만 `"host": "127.0.0.1"` 로 그대로 쓴다. 옛 설정의 평문 `host`도 읽고, 다음에 저장할 때 가려서 쓴다. 가림막(`common/addrcode.py`)은 **암호화가 아니다**: 화면, 설정 파일, 로그에서 주소가 눈에 띄지 않게 할 뿐이고, 접속하는 순간의 주소(`netstat`, 패킷 캡처)는 숨길 수 없다.

- **런처가 넘기는 값**: 환경변수 `MM_SERVER_ENC`(**가린** `host:port`, 런처가 넘긴다)와 `MM_FINGERPRINT`가 있으면 설정 파일의 값 위에 덮는다(`config_with_env`). `MM_SERVER`(가리지 않은 `host` 또는 `host:port`)는 개발용과 옛 런처용이고 둘 다 있으면 가린 쪽이 먼저다. 로그인 화면이 쓸 값이고 파일에 저장하지는 않는다(로그인에 성공하면 가려서 저장된다). 값이 틀리면 무시하고 화면에 알린다. `python -E`는 `PYTHON*` 변수만 무시하므로 이 변수들은 전달된다.
- **서버 주소는 저장소에 없다.** 서버 PC의 방침이라 런처가 넘기거나 사용자가 로그인 화면에서 직접 입력하고, 로그인에 성공하면 여기에 가려서 저장된다.
- **서버 주소는 화면에 보이지 않는다.** 저장된(또는 런처가 넘긴) 주소가 있으면 로그인 화면은 입력란 대신 "저장된 서버로 접속합니다"를 보여 주고(`AppController.serverHidden`, `serverAddress`는 빈 글), 주소를 비워서 로그인하면 그 서버로 접속한다(`Session.login`). 다른 서버는 [다른 서버 주소 입력]으로 연다. 같은 PC의 개발용 서버(`127.0.0.1`)는 입력란에 그대로 보인다.
- **인증서 지문**의 기본값은 실서버의 것이다(`docs/collab/server-to-client.md` S-6). 서버 인증서를 다시 만들면 바뀌고, 그때는 `settings.py`의 `DEFAULT_FINGERPRINT`와 이 값을 새 지문으로 바꿔야 한다. **새 지문을 저장소에 적지 않으려면** exe 를 만들 때 `-Fingerprint` 로 넣는다([tools/package/README.md](../../tools/package/README.md)).
- `tls: false`는 같은 PC(`127.0.0.1`, `::1`, `localhost`)의 개발용 서버에만 쓸 수 있다. 다른 주소에 쓰면 거부한다 (비밀번호가 평문으로 오가는 것을 막는다).
- **비밀번호는 저장하지 않는다.** 아이디(마지막으로 쓴 것)와 서버 설정만 저장한다.
- 파일이 깨졌거나 값이 틀려도 클라이언트는 시작한다. 틀린 부분은 기본값으로 두고 화면에 알린다.

## 한계

- **비밀번호를 잊으면 복구할 수 없다**(서버의 방침). 로그인 화면에 안내를 띄웠다.
- 로그인한 뒤의 비밀번호는 재접속을 위해 프로그램 메모리에만 있다. 로그아웃하거나 접속이 끝나면 지운다(파이썬 문자열이라 메모리에서 바로 사라진다고 장담할 수는 없다).
- 업로드는 **이어서 보내지 못한다**(서버도 지원하지 않는다). 연결이 끊기면 그 칸은 실패로 기록하고 처음부터 다시 올려야 한다.
- 지난 경기의 결과 정보를 서버에 다시 요청하는 메시지는 없다(서버 PC에 부탁해 둔 것).
- 같은 공유기(같은 공인 IP)를 쓰는 사람과 서버의 로그인 실패 제한을 함께 쓴다(`too_many_failures`).
- 바깥 네트워크(서버와 다른 네트워크)에서의 접속은 **확인하지 못했다.** 서버 주소를 받지 못했고, 이 PC에서는 같은 PC의 서버로만 시험했다.

## 시험

```
python -m unittest discover -s client/net -t .                  # Qt 없는 단위 테스트 (149개)
python -m unittest discover -s tests -p "test_client_*.py"      # 실제 서버, 가짜 서버, 서버 규칙 대조, 서버의 진짜 로비와 진짜 경기 (73개, 약 30초. TLS 시험에는 openssl, 로비 시험에는 numpy, mujoco, wasmtime 필요)
python -m unittest discover -s client/app -t .                  # Qt 화면 (PySide6 필요, 없으면 건너뜀)
```
