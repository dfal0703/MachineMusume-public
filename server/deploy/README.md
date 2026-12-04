# server/deploy/ - 서버 PC 배포

서버 PC 에서 로비 서버(`server/machine_server.py`)를 상시 실행하는 방법. 규칙은 [docs/GIT_FLOW.md](../../docs/GIT_FLOW.md): **운영에는 `main` 의 태그만 쓰고, 서버 PC 에서 코드를 직접 고치지 않는다.**

| 파일 | 내용 |
|---|---|
| `deploy.sh` | 태그를 받아 배포하는 스크립트 (root 필요) |
| `machinemusume-server.service` | systemd 서비스 (하드닝 포함) |
| `duckdns-update.sh`, `machinemusume-duckdns.service`, `machinemusume-duckdns.timer` | DuckDNS 갱신: 5분마다 이 서버의 공인 IP 를 도메인에 등록 (아래 "DuckDNS 갱신") |
| `portmap-keeper.py`, `machinemusume-portmap.service`, `machinemusume-portmap.timer` | 포트 매핑 점검: 2분마다 공유기의 TCP 7979 매핑이 이 PC 의 현재 내부 주소를 가리키는지 보고 어긋나면 다시 등록 (아래 "포트 매핑 점검") |
| `make-spare-cert.py` | **사용자 PC 에서** 예비 인증서와 개인키를 만들고 지문만 출력(아래 "예비 인증서와 회전") |
| `WORKER_ISOLATION.md`, `worker-profile.sh`, `worker-probe.py`, `check-worker-isolation.sh` | **경기 워커**(남이 올린 모델을 실행)를 가두는 격리 프로필과 점검 |

## 구성

| 항목 | 값 |
|---|---|
| 서비스 | `machinemusume-server` (systemd, 부팅 때 자동 시작, 실패하면 3초 뒤 재시작) |
| 실행 계정 | `mmserver` (로그인 불가, 홈 없음). **개인 계정으로 돌리지 않는다.** |
| 코드 | `/opt/machinemusume/releases/<태그>/` (root 소유, 읽기 전용), `/opt/machinemusume/current` 가 현재 릴리스를 가리킨다. 릴리스에는 `server/ common/ sdk/ sim/` 과 (있으면) `client/ launcher/` 가 들어가고, 서명 키가 있으면 `update/`(서명된 클라이언트 프로그램 파일 목록)와 `update-code/`(서명된 런처 자신의 코드 묶음, `launcher/SELF_UPDATE.md`)도 들어간다 |
| 데이터 | `/var/lib/machinemusume/` (`mmserver` 만 접근, 권한 700): `accounts.sqlite3`, `models.sqlite3`(대표 모델, 번들 바이트 그대로), `tls/` (인증서, **개인키**, 지문) |
| 포트 | TCP 7979 (`0.0.0.0`) |
| 경기 워커 | `machinemusume-worker` (systemd). 전용 계정 `mmworker`(로그인 불가), Unix 소켓 `/run/machinemusume-worker/worker.sock`(`mmipc` 그룹만). 실행 환경은 `/opt/machinemusume/worker-venv`(root 소유, `server/worker/requirements.txt` 고정). 자세한 것은 [WORKER_ISOLATION.md](./WORKER_ISOLATION.md), [../worker/README.md](../worker/README.md) |
| 그룹 `mmipc` | 로비(`mmserver`)와 워커가 소켓으로 통신하려고 쓴다. 워커는 접속한 계정이 `mmserver` 인지도 따로 확인한다. 로비는 `--worker-socket` 으로 소켓 경로를 받는다(기본값이 위 경로) |

서비스는 `NoNewPrivileges`, 모든 capability 제거, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `PrivateDevices`, 시스템 호출 필터, 메모리 쓰기+실행 금지, 소켓 종류 제한(IPv4/IPv6/UNIX), 메모리 2GB(업로드와 경기가 번들을 메모리에 올려서 최악의 경우 약 0.85GB)·프로세스 128개 한도를 건다. `systemd-analyze security machinemusume-server` 의 노출 점수는 **1.4 (OK)** 였다.

## 배포 (처음 설치와 업데이트가 같다)

저장소에서 릴리스를 만들어 `main` 에 태그(`vX.Y.Z`)가 있어야 한다. ([GIT_FLOW](../../docs/GIT_FLOW.md)의 "릴리스")

```
git pull                                   # 서버 PC 의 저장소에 태그를 받아 온다
sudo server/deploy/deploy.sh v0.1.0
```

처음 실행하면 계정(`mmserver`, `mmworker`), 그룹 `mmipc`, `/opt/machinemusume`, systemd 서비스(로비, 워커)를 만들고, 워커 실행 환경을 `pip` 로 설치한다(**인터넷이 필요하다**. `server/worker/requirements.txt` 가 바뀌었을 때만 다시 설치한다). 릴리스에는 `server/`, `common/`, `sdk/`, `sim/` 이 들어간다. 이미 풀려 있는 릴리스는 덮어쓰지 않는다. 데이터 폴더는 배포로 바뀌지 않는다. 워커가 없는 옛 태그로 되돌리면 워커 서비스는 멈춘다.

## 확인

```
systemctl status machinemusume-server --no-pager
journalctl -u machinemusume-server -n 30 --no-pager      # 접속/로그인/에러 로그 (비밀번호는 남지 않는다). 시작할 때 `[WORKER] 연결 확인` 이 있어야 한다. `[UPLOAD]`, `[MATCH]` 줄이 모델 검증과 경기 기록
systemctl status machinemusume-worker --no-pager
journalctl -u machinemusume-worker -n 30 --no-pager      # 작업 로그 ([JOB] 줄: 종류, 성공/실패 코드, 걸린 시간)
ss -tlnp | grep 7979
cat /opt/machinemusume/current/VERSION                   # 지금 배포된 태그와 커밋
```

## 되돌리기

이전 태그로 다시 배포한다: `sudo server/deploy/deploy.sh v0.0.9` (풀려 있던 릴리스가 있으면 그대로 쓰고 링크만 바꾼다)

## TLS 인증서 지문

지문은 처음 서비스를 시작할 때 인증서와 함께 만들어진다. 클라이언트는 이 지문으로 서버를 확인한다. ([docs/PROTOCOL.md](../../docs/PROTOCOL.md)의 "암호화")

```
sudo cat /var/lib/machinemusume/tls/fingerprint.txt
```

- **인증서를 다시 만들면 지문이 바뀌어 모든 클라이언트가 접속하지 못한다.** `/var/lib/machinemusume/tls/` 를 지우지 않는다.
- `server.key`(개인키)는 복사하거나 전송하거나 커밋하지 않는다. 디스크가 망가질 때를 대비한 백업은 root 권한으로 하고 **반드시 암호로 보호한다**(백업 파일이 개인키와 계정 DB 를 담기 때문이다, C-49 F):
  ```
  # 백업(암호를 두 번 묻는다. 12자 이상, 서버 PC 밖에 따로 적어 둔다):
  sudo tar -C /var/lib -czf - machinemusume | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -out <안전한 곳>/machinemusume-state.tgz.enc
  # 되돌리기(서비스를 멈추고, 풀 폴더를 확인한 뒤):
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -in <안전한 곳>/machinemusume-state.tgz.enc | sudo tar -C /var/lib -xzf -
  ```
  `-pbkdf2 -iter 600000` 이 암호에서 키를 만드는 비용이다(빼면 약한 옛 방식이 된다). 암호를 잃으면 백업을 풀 수 없다. 평문 `.tgz` 를 만들어 두지 않는다. 서명 키(`/etc/machinemusume/update-signing.key`)는 이 폴더 밖이다(아래 "서명 키 보호").

## 인증서 교체 (옛것과 새것을 함께 두고 옮기기)

새 인증서(새 지문)로 **접속자를 끊지 않고** 옮기는 방법이다. 서버가 옛 인증서와 새 인증서를 함께 들고 클라이언트가 보내는 접속 이름(SNI)으로 골라 준다. 규칙과 단계표는 [docs/PROTOCOL.md](../../docs/PROTOCOL.md) "접속 이름", 플래그는 [../README.md](../README.md).
단계는 **서버를 다시 시작하며** 바꾸고, 어느 방향으로든 되돌릴 수 있다. 플래그는 서비스 유닛 파일이 아니라 `/etc/machinemusume/server.env` 에 둔다(`deploy.sh` 가 유닛 파일을 매번 덮어쓰기 때문이다. 파일이 없으면 플래그 없이 뜬다 = 문 없음).

```
sudoedit /etc/machinemusume/server.env
    MM_SERVER_ARGS="--tls-next-dir /var/lib/machinemusume/tls-next --sni-phase A"
sudo systemctl restart machinemusume-server           # 접속자가 있으면 끊긴다(클라이언트는 1초 안에 다시 접속한다). 먼저 접속자를 확인한다
journalctl -u machinemusume-server -n 20 --no-pager   # [TLS] 새 인증서를 만들었습니다 / 접속 이름(SNI) 단계 A, 이어서 분당 [SNI] 요약
sudo cat /var/lib/machinemusume/tls-next/fingerprint.txt     # 새 지문: 로그에는 적히지 않는다. 사용자에게만 직접 전달하고 저장소에 적지 않는다
```

- `--tls-next-dir` 은 **`/var/lib/machinemusume` 안**이어야 한다(서비스는 `ProtectSystem=strict` 라 그 밖에는 쓸 수 없다). 폴더에 인증서가 없으면 처음 시작할 때 만들고(옛 인증서는 건드리지 않는다), 있으면 그대로 읽는다.
- `--sni-phase` 는 `off`(기본, 문 없음) → `A`(새 이름에 새 인증서) → `B`(이름 없는 접속 닫음) → `C`(옛 이름도 닫음). 올리기 전에 `[SNI]` 요약 줄의 `이름 없음`, `옛 이름` 이 0 에 가까운지 본다.
- **점검**: `python3 tools/package/probe_server.py <주소> <지문> [--no-sni --expect closed]` 로 단계마다 서버가 어떻게 보이는지 확인한다(주소는 출력하지 않는다).
- **되돌리기**: `MM_SERVER_ARGS` 의 단계를 이전 값(또는 줄 전체를 지워 `off` 로)으로 하고 다시 시작한다. 새 인증서 폴더를 지우지 않는다.
- 서버를 다시 시작하는 일이므로 [배포](#배포-처음-설치와-업데이트가-같다) 때처럼 접속자를 먼저 확인한다.

## 포트 매핑 점검 (서버 PC 의 내부 주소가 바뀌어도 접속이 끊긴 채 있지 않게)

**무슨 일이 있었나**(docs/collab S-38): 서버 PC 의 내부 주소는 공유기가 DHCP 로 준다. 서버 PC 를 다시 켜자 **다른 내부 주소**를 받았는데, 공유기의 TCP 7979 포트 매핑(UPnP)은 옛 주소를 가리킨 채였다.
밖에서 온 접속이 서버가 아닌 곳으로 가서 모두 시간초과였다(약 1시간 50분). 서버, 도메인, 인증서는 멀쩡했다.

- **근본 대책은 공유기에서 이 PC 의 내부 주소를 고정하는 것(DHCP 예약)이다.** 공유기 관리자 비밀번호가 필요해서 사용자가 직접 한다. 이 점검은 그 전의, 또는 그 설정이 풀렸을 때의 **안전망**이다.
- `portmap-keeper.py` 가 한 번 보고 끝난다(`machinemusume-portmap.timer` 가 부팅 1분 뒤부터 2분마다 부른다). 공유기는 기본 게이트웨이로 UPnP 탐색(SSDP)을 보내 찾는다(공유기 주소를 적어 두지 않는다).
  매핑이 **없거나, 다른 내부 주소를 가리키거나, 꺼져 있거나, 내부 포트가 다르면** 지우고 이 PC 의 현재 내부 주소로 다시 등록한다(포트 7979, 설명 `machinemusume`, 기간 무제한). 맞으면 아무것도 하지 않고 저널도 조용하다.
  고치면 저널에 `[PORTMAP] TCP 7979 매핑을 다시 등록했다 (이유) -> 내부 주소 ...` 한 줄, 실패하면 `[PORTMAP] 실패: ...`(공유기가 UPnP 를 꺼 두었을 때 등). **외부(공인) IP 는 묻지도 출력하지도 않는다.**
- 설정 파일이 필요 없다. `deploy.sh` 가 유닛을 설치하고 타이머를 켠다(실패해도 배포는 실패로 치지 않는다). 서비스는 전용 임시 계정에서 쓰기 없이 공유기에 요청만 보낸다(DuckDNS 갱신과 같은 격리).
- 손으로: `python3 server/deploy/portmap-keeper.py --check`(확인만, 어긋났으면 종료 코드 3), 고치려면 `--check` 없이. 공유기를 못 찾으면 `--control-url <제어 주소> --local-ip <내 주소>` 로 지정한다. 상태: `systemctl list-timers machinemusume-portmap.timer`, `journalctl -u machinemusume-portmap -n 20`.
- **한계**: 고치는 데 최대 몇 분이 걸린다(그동안은 접속이 안 된다). 공유기가 UPnP 를 지원하지 않거나 꺼 두었으면 동작하지 않는다. 다른 기기가 같은 외부 포트 7979 를 쓰도록 매핑해 두었다면 덮어쓴다. 시험은 `server/test_portmap.py`(로컬 가짜 공유기).

## 새 계정 가입 열기와 닫기 (`--open-register`)

서버는 **기본으로 새 가입을 받지 않는다.** 이미 있는 계정만 로그인한다: 주소를 아는 아무나 계정을 만들고 워커에서 돌 모델을 올리지 못하게 한다. 새 사람을 받을 때만 잠깐 연다.

```
sudoedit /etc/machinemusume/server.env       # MM_SERVER_ARGS 에 --open-register 를 더한다
sudo systemctl restart machinemusume-server  # [REGISTER] 새 계정 가입: 열림
# 가입이 끝나면 그 플래그를 지우고 다시 시작한다   [REGISTER] 새 계정 가입: 닫힘
```

## TLS 최소 버전

서버의 기본 최소 TLS 버전은 **1.3** 이다. 클라이언트와 런처도 **1.3 만** 맺으므로 중간에서 1.2 로 내리는 공격이 막힌다.

```
journalctl -u machinemusume-server -n 20     # [TLS] 최소 버전 TLS 1.3 (1.2 로 내리는 접속은 거절합니다)
python3 tools/package/probe_server.py <도메인> <지문> --tls12-only --expect closed     # 사용자가 점검: 1.2 로만 접속하면 닫혀야 한다
```

- TLS 1.3 을 못 쓰는 옛 프로그램을 받아야 한다면 `MM_SERVER_ARGS` 에 `--min-tls 1.2` 를 더한다. 현재 나간 exe 의 runtime(OpenSSL 3.0 이상)은 1.3 을 쓴다.

## 예비 인증서와 회전 (exe 를 다시 나눠 주지 않고 인증서 갈기)

지문이 박힌 exe 는 인증서를 바꾸면 다시 나눠 줘야 한다. 이를 피하려고 새 exe 에 **지문 목록 `주,예비`** 를 넣어 둔다(주 = 지금 인증서, 예비 = 미리 만들어 둔 인증서). 규칙은 [docs/PROTOCOL.md](../../docs/PROTOCOL.md) "접속 이름", "암호화".

1. **사용자 PC 에서 예비 인증서를 만든다**(서버에는 개인키를 만들지 않는다):
   ```
   python server/deploy/make-spare-cert.py $env:USERPROFILE\mm-spare      # 파워셸. 저장소 밖의 자기 사용자 폴더. 화면에 지문만 나온다. server.crt 와 server.key 가 만들어진다
   ```
   **Windows 에서는 파일 권한 설정(0600)이 적용되지 않아** 폴더의 권한을 그대로 물려받는다(드라이브 바로 아래 폴더는 다른 사용자도 읽을 수 있고, FAT32 USB 에는 권한이 없다). 그래서 자기 사용자 폴더 안에 만들고, 개인키(`server.key`)는 암호로 보호되는 볼륨이나 USB 에 **오프라인으로 옮긴 뒤 원본을 지운다.** **지문은 사용자에게만 직접 전달**하고 저장소, 로그, 메시지에 적지 않는다(클라이언트 PC 가 새 exe 에 `-Fingerprint 주,예비` 로 넣을 때 사용자가 준다).
2. **갈아야 할 때**(주 인증서가 노출됐거나 만료가 다가올 때): 예비 폴더를 서버에 올리고 단계 `R` 로 시작한다.
   ```
   sudo install -d -m 0700 -o mmserver -g mmserver /var/lib/machinemusume/tls-spare
   sudo install -m 0600 -o mmserver -g mmserver server.key /var/lib/machinemusume/tls-spare/server.key      # 개인키를 이때 처음 올린다
   sudo install -m 0644 -o mmserver -g mmserver server.crt /var/lib/machinemusume/tls-spare/server.crt
   sudoedit /etc/machinemusume/server.env      # MM_SERVER_ARGS 를 --tls-next-dir /var/lib/machinemusume/tls-next --tls-spare-dir /var/lib/machinemusume/tls-spare --sni-phase R 로
   sudo systemctl restart machinemusume-server
   ```
   단계 `R` 은 **지금 인증서의 이름(exe 의 주 지문에서 만든 이름)과 예비 인증서의 이름 둘 다에 예비 인증서**를 낸다. `주,예비` 목록을 가진 exe 는 예비 지문이 목록에 있어 그대로 접속한다. 서버는 예비 인증서가 없으면 만들지 않고 시작을 거부한다.
3. 확인: `probe_server.py <도메인> <주,예비>` 가 `works`, `[SNI]` 요약의 `예비 이름`/`새 이름` 이 늘고 `모르는 이름` 이 0. 이후 옛 인증서를 폐기한다(`tls-next` 를 예비 인증서로 바꾸는 정리는 다음 exe 를 만들 때 한다).
- **되돌리기**: `MM_SERVER_ARGS` 를 이전 단계(`C` 등)로 하고 다시 시작한다. 예비 폴더를 지우지 않는다.
- 로그에는 예비 지문을 적지 않는다(`[TLS] 예비 인증서를 읽었습니다`). 인증서의 주체 이름(CN)은 무작위다(프로젝트 이름이 들어가지 않는다).

## 서명 키 보호 (서버가 뚫려도 업데이트에 서명하지 못하게)

업데이트 서명 개인키(`/etc/machinemusume/update-signing.key`)가 평문이면, 서버에 root 로 침입한 사람이 **모든 사용자에게 악성 업데이트를 보낼 수 있다.** 그래서 키 파일을 **암호로 보호**한다(C-49 D①). 암호는 배포할 때만 사람이 넣는다.

```
# 한 번: 지금 평문 키를 제자리에서 암호로 보호한다(공개키는 그대로, 12자 이상). 암호는 표준 입력의 첫 줄이다
sudo python3 launcher/make_update.py protect /etc/machinemusume/update-signing.key --passphrase-stdin
# 배포할 때마다: 암호를 표준 입력으로 준다(명령행 인자나 환경변수로 주지 않는다)
read -rs -p '서명 키 암호: ' MM_PW; echo                       # 암호가 화면과 셸 기록에 남지 않는다
printf '%s\n' "$MM_PW" | sudo server/deploy/deploy.sh v0.7.10; unset MM_PW
```

- 암호가 없거나 틀리면 `deploy.sh` 는 **배포를 시작하기 전에** 끝낸다(서버는 그대로). 평문 키는 옛 방식 그대로 동작한다(경고 없이).
- **암호를 잃으면 이 키로는 서명할 수 없다.** 그래서 **예비 서명 키**를 둔다: 사용자 PC 에서 `python launcher/make_update.py genkey 예비.key --encrypt --passphrase-stdin` 으로 만들고(출력되는 공개키 16진수), `launcher/update_public_key.txt` 의 **둘째 줄**에 적는다(첫 줄 = 지금 키). 런처는 둘 중 **하나라도 맞는 서명**을 믿는다. 예비 개인키는 서버에 두지 않는다. 예비 공개키가 든 exe 는 키를 잃어도 다시 나눠 주지 않아도 된다.
- 키 파일은 root 소유 0600 이다. 평문 시절의 내용은 덮어쓰지만 SSD 와 저널에는 남을 수 있어서, 이미 노출됐다고 의심되면 키를 갈아야 한다(예비 키로 서명하고 새 exe).
- **코드 갱신으로는 공개키를 바꿀 수 없다**(`launcher/update_public_key.txt` 는 exe 에 박힌 것만 쓴다). 예비 키는 새 exe 에 넣을 때 둘째 줄을 함께 넣는다.

## DuckDNS 갱신 (집 IP 가 바뀌어도 도메인이 서버를 가리키게)

서버가 집 공유기 뒤에 있어서 공인 IP 가 바뀔 수 있다. 클라이언트가 IP 대신 **도메인**(DuckDNS)으로 접속하면 IP 가 바뀌어도 새 exe 를 나눠 줄 필요가 없다(docs/collab C-37 §3, C-38 §6). 이 서버 PC 가 5분마다 DuckDNS 에 "내 공인 IP 는 이것"이라고 알린다.
공유기의 DDNS 기능은 쓰지 않는다(공유기마다 지원하는 서비스가 다르고, 서버 PC 가 항상 켜져 있는 쪽이 확실하다).

- `duckdns-update.sh` 가 DuckDNS 의 갱신 주소를 한 번 부른다(`ip=` 를 비워 두면 DuckDNS 가 요청이 온 공인 IPv4 를 등록한다). 결과는 저널에 한 줄(`갱신함`, `변경 없음`, 실패)만 남는다. **이름, 토큰, IP 는 출력하지 않는다.** 토큰은 명령행 인자로도 넘기지 않는다.
- 이름과 토큰은 **저장소 밖**의 `/etc/machinemusume/duckdns.env`(root 소유, 0600)에 둔다. 서비스는 그 파일을 직접 읽지 못하고 systemd 가 자격 증명으로 넘겨 준다(전용 임시 계정, 쓰기 금지, 요청 하나만).
- `deploy.sh` 는 유닛을 설치하고, **설정 파일이 있을 때만** 타이머를 켠다. 없으면 켜지 않고 한 줄 안내만 한다(배포는 성공한다).

```
sudo install -m 0600 -o root -g root /dev/null /etc/machinemusume/duckdns.env
sudoedit /etc/machinemusume/duckdns.env
    DUCKDNS_DOMAIN=<이름의 앞부분>        # abcdef 이면 abcdef.duckdns.org (전체 주소로 적어도 된다)
    DUCKDNS_TOKEN=<DuckDNS 계정의 토큰>   # duckdns.org 에 로그인하면 화면 위쪽에 보인다
sudo systemctl enable --now machinemusume-duckdns.timer
sudo systemctl start machinemusume-duckdns.service       # 바로 한 번 해 본다
journalctl -u machinemusume-duckdns -n 5 --no-pager      # [DUCKDNS] 갱신함 / 변경 없음
```

- **토큰은 DuckDNS 계정의 비밀번호처럼 다룬다**: 저장소, 로그, 메시지에 적지 않는다. 토큰이 새면 duckdns.org 에서 다시 만들고(옛것은 무효) 위 파일을 고친다.
- **끄기**: `sudo systemctl disable --now machinemusume-duckdns.timer`. 이 이름은 이 서비스가 계속 최신 IP 로 덮어쓰므로, DuckDNS 화면에서 IP 를 손으로 바꿔도 5분 안에 되돌아간다.
- **확인**: 도메인이 지금 이 서버의 공인 IP 를 가리키는지는 `tools/package/probe_server.py` 로 접속해 본다(집 안에서는 공유기가 NAT 루프백을 지원하지 않으면 실패할 수 있다. 서버 문제가 아니다).

## 클라이언트 업데이트 서명 키 (한 번)

런처가 받는 클라이언트 프로그램 파일의 목록에 서명하는 **개인키**다. 서버 운영 계정(`mmserver`)이 읽지 못하는 root 소유 파일에 둔다(로비 서버는 서명된 결과만 읽어서 내주고 서명은 못 한다).

```
sudo python3 launcher/make_update.py genkey /etc/machinemusume/update-signing.key     # 출력되는 공개키를 launcher/update_public_key.txt 에 적어 저장소에 넣는다
```

- 키가 없으면 `deploy.sh` 는 서버만 배포하고 `[경고] 서명 키가 없어 클라이언트 업데이트를 제공하지 않습니다` 를 출력한다. 서명에 실패해도 서버는 배포한다(업데이트만 꺼진다).
- 확인: 서비스 시작 로그의 `[UPDATE] 제공: <태그> (N개 파일, M바이트)`와 `[UPDATE] 런처 코드 제공: <태그> (N개 파일, M바이트)`.
- **개인키를 바꾸면 이미 설치된 런처가 새 업데이트를 받지 못한다**(공개키가 런처에 내장되어 있다). 개인키는 백업에 넣을 때 비밀로 다룬다. 설계는 [launcher/README.md](../../launcher/README.md).

## 운영 작업

- **대표 모델 목록**: `sudo -u mmserver python3 -I -c "import sqlite3; d=sqlite3.connect('/var/lib/machinemusume/models.sqlite3'); [print(r) for r in d.execute('SELECT user_id, name, size, uploaded_at FROM models')]"`
- **대표 모델 지우기**: 같은 방식으로 `DELETE FROM models WHERE user_id='아이디'` (서버는 메모리에 메타 정보를 캐시하므로 **지운 뒤 서비스를 다시 시작**한다. 서버 안에서는 클라이언트의 `model_delete` 를 쓰면 된다.)
- **방과 경기 기록은 메모리에만** 있어서 서비스를 다시 시작하면 진행 중인 방이 모두 사라진다. 사용자가 없을 때 배포한다.

- **비밀번호를 잊은 계정 지우기** (별도 복구 절차가 없다. 지우면 그 아이디로 다시 가입한다):
  `sudo -u mmserver python3 -I -c "import sqlite3; d=sqlite3.connect('/var/lib/machinemusume/accounts.sqlite3'); d.execute(\"DELETE FROM accounts WHERE id='아이디'\"); d.commit()"`
- **계정 목록**: 같은 방식으로 `SELECT id, created_at, last_login FROM accounts`.
- **서비스 멈추기/시작**: `sudo systemctl stop|start machinemusume-server`

## 인터넷에 열기

공유기에서 **TCP 7979 → 이 PC(내부 IP)** 포트포워딩이 필요하다. 공유기의 UPnP 로 등록했다면(`chess-server` 와 같은 방식) 공유기를 다시 시작하면 사라질 수 있으니, 공유기 관리 페이지에서 가상 서버(포트포워딩)를 직접 등록하고 이 PC 의 내부 IP 를 DHCP 예약으로 고정하는 것을 권한다.

## 제거

```
sudo systemctl disable --now machinemusume-server machinemusume-worker
sudo rm /etc/systemd/system/machinemusume-server.service /etc/systemd/system/machinemusume-worker.service && sudo systemctl daemon-reload
sudo rm -rf /opt/machinemusume                  # 코드
sudo rm -rf /var/lib/machinemusume              # 데이터. 계정과 인증서가 사라진다 (지문이 바뀐다)
sudo userdel mmserver && sudo userdel mmworker && sudo groupdel mmipc
```
