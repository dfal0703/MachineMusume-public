# tests/ - 통합 테스트

서버와 클라이언트(또는 런처)를 **함께 돌리는** 테스트를 둔다. 실제 TCP 연결, 연결 끊김, 재접속 같은 시나리오.

- 한 컴포넌트 안에서 끝나는 단위 테스트는 해당 디렉터리 옆(`server/test_*.py` 등)에 둔다.
- 표준 `unittest` 를 쓴다.

```
python3 -m unittest discover -s tests
```

## 지금 있는 것

| 파일 | 내용 |
|---|---|
| `support.py` | `RunningServer`: 실제 소켓으로 서버를 띄운다(포트는 운영체제가 정함, 데이터는 임시 폴더). `RefClient`: [docs/PROTOCOL.md](../docs/PROTOCOL.md)를 그대로 구현한 **참고용 클라이언트**(TLS 지문 고정, 프레이밍, 로그인, ping, `request`/`wait_for`(rid 와 서버가 먼저 보낸 알림 나누기), `upload_model`, `download_replay`). `FakeRaceWorker`: 번들의 첫 4바이트로 행동을 고르는 가짜 워커. 표준 라이브러리만 쓴다. |
| `test_integration.py` | 접속과 TLS, 가입/로그인, 중복 로그인, 잘못된 프레임, 시간 초과, 실패 횟수 제한, 동시 가입, 재시작 후 계정/지문 유지, 로그에 비밀번호가 없는지 등 |
| `test_lobby_integration.py` | 대표 모델 업로드, 방, 경기, 리플레이 받기의 전체 흐름(실제 TCP + **가짜 워커** `FakeRaceWorker`), 워커가 느리거나 죽었을 때, 연결이 끊겼을 때, 16MiB 업로드, 재시작 뒤에도 남는 모델, 경기 중 서버 정지 |
| `test_lobby_e2e.py` | **진짜 워커**로 끝까지(실제 번들 검증, `run_race`, 리플레이 읽기, `model_get` 되받기). 워커 의존성이 있는 환경에서만 돈다: `/opt/machinemusume/worker-venv/bin/python -I -m unittest discover -s tests -p "test_lobby_e2e.py"` |
| `test_sni_gate_e2e.py` | **접속 이름(SNI) 문과 이중 인증서**(C-36, C-37)를 진짜 서버(TLS)에서 단계 `off/A/B/C` 마다: 누가 접속되고 누가 인증서도 못 받고 닫히는가(런처의 `UpdateConnection`, 클라이언트의 `Connection`, 점검 도구 `probe_server.py`, 이름 없는 접속, TLS 1.2 로 인증서가 새지 않음), `[SNI]` 요약 로그, 실제 실행 파일을 `--tls-next-dir`/`--sni-phase` 로 띄워 새 지문이 로그에 없는지와 단계를 바꿔 다시 시작하기, 잘못된 플래그 거절 |
| `test_ranking_e2e.py` | **훈련 랭킹**(C-35)을 진짜 서버(실제 TCP, 진짜 기록 저장소, 워커 없음)에 원시 프로토콜로: 올리기, 순위표와 내 순위, 더 나쁜 기록으로 안 바뀜, 검사 에러, 횟수 제한, 서버를 껐다 켜도 남음, 랭킹을 모르는 서버(`unknown_type`). 클라이언트의 실제 코드와 맞추는 것은 `test_client_lobby.py` 의 `RankingClientTests` |
| `test_launcher_update.py` | **런처의 업데이트**를 실제 서버(TCP, TLS)와 붙여서: 처음 설치, 고쳐진 파일 복구, 새 버전, 지문 불일치(아무것도 보내지 않음), 다른 키로 서명한 업데이트와 파일을 바꿔치기한 서버 거절, 연결당 한도와 로그인 전 제한 시간의 연장과 재접속 |
| `test_launcher_cli.py` | 런처 전체 흐름(`python -m launcher`)을 작은 가짜 클라이언트로: 설치, 실행 전 검증, 변조 복구, 오프라인, 위조 서버, 지문 불일치, 그리고 **실제 서버 실행 파일(`--update-dir`)과 릴리스 도구(`make_update`)** |
| `test_code_update.py` | **런처 코드 갱신**(`launcher/SELF_UPDATE.md`)을 실제 서버와 붙여서: 처음 받기와 갈아 끼우기(새 프로세스), 새 버전, 서버가 꺼졌을 때, 변조 복구, 되돌림 거절, 다른 키/클라이언트 목록 거절, `min_exe`, 코드 채널을 모르는 옛 서버(조용히 건너뜀), 옛 런처가 코드 채널 있는 서버에서 그대로 동작, TLS 지문, 실제 `machine_server.py` 가 릴리스의 `update-code/` 를 읽는 것. 단위는 `launcher/test_bootstrap.py` |
| `test_launcher_runtime.py` | **실행 환경(runtime) 검증**이 클라이언트 창이 runtime 을 푸는 방식(`tools/launcher_gui/core.py`, `.runtime_id` 표식)과 맞물리는지: zip 으로 만든 서명된 목록 -> 풀기 -> 대조, 망가지면 다시 풀어 고침, 빠른 확인과 전체 확인의 해시 수 (`test_launcher_cli.py` 의 `RuntimeCheckTests` 는 `run()` 의 흐름) |
| `test_shutdown.py` | 서버를 멈출 때: 접속이 열린 채 멈춰도 asyncio 경고가 없는지, 실제 실행 파일이 `SIGTERM`/`SIGINT`에 깨끗이 끝나는지, Windows처럼 `add_signal_handler`가 없어도 도는지(리눅스에서 흉내), 시작 실패 메시지에 예외 이름이 보이는지 |

- TLS 시험은 인증서를 만들 때 `openssl` 명령을 쓴다. 없으면 해당 테스트는 건너뛴다.
- 서버가 하나의 시험에서 쓰는 계정은 임시 폴더에 만들어지고 끝나면 지워진다. 실제 `server/data/`는 건드리지 않는다.
- 클라이언트 PC가 자기 쪽 통합 테스트를 추가할 때는 `RunningServer`로 서버를 띄운 뒤 자기 클라이언트 코드를 붙이면 된다.
