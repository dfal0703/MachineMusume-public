#!/bin/bash
# 서버 PC 에서 로비 서버와 경기 워커를 배포한다. 규칙(docs/GIT_FLOW.md): 운영에는 main 의 태그만 쓴다.
#
#   sudo server/deploy/deploy.sh <태그>        예: sudo server/deploy/deploy.sh v0.2.0
#
# 하는 일:
#   1. 저장소의 그 태그에서 server/, common/, sdk/, sim/ (그리고 있으면 client/, launcher/) 를 꺼내 /opt/machinemusume/releases/<태그>/ 에 둔다
#      (root 소유, 읽기 전용). 이미 있는 릴리스는 덮어쓰지 않는다.
#      서명 키(/etc/machinemusume/update-signing.key)가 있으면 클라이언트 프로그램 파일의 목록(매니페스트)에 서명해서 <릴리스>/update/ 에 둔다.
#      로비 서버가 그것을 런처에 내준다(docs/PROTOCOL.md "클라이언트 업데이트"). 키가 없거나 서명에 실패하면 서버는 배포하되 업데이트는 제공하지 않는다.
#      **서명 키가 암호로 보호돼 있으면(`mmkey1$...`) 암호가 필요하다**: 표준 입력의 첫 줄로 준다(터미널이면 묻는다):
#          printf '%s\n' "$암호" | sudo server/deploy/deploy.sh v0.7.10
#      암호가 없거나 틀리면 **배포를 시작하기 전에** 끝낸다(서버는 그대로). 암호는 명령행 인자나 환경변수로 넘기지 않는다. 키를 암호로 보호하는 법: launcher/make_update.py protect.
#   2. /opt/machinemusume/current 링크를 그 릴리스로 바꾼다. 되돌리려면 이전 태그로 다시 실행한다.
#   3. 계정(mmserver, mmworker), 그룹(mmipc: 로비와 워커의 소켓 통신용), systemd 서비스를 (없으면) 만든다.
#   4. 워커 실행 환경(/opt/machinemusume/worker-venv)을 server/worker/requirements.txt 대로 만든다. 없거나 고정이 바뀌었을 때만
#      pip 으로 설치한다 (인터넷이 필요하다).
#   5. 로비 서비스와 워커 서비스를 (재)시작한다. 그 릴리스에 워커가 없으면(옛 태그로 되돌리는 경우) 워커 서비스는 멈춘다.
# 계정 DB 와 TLS 인증서는 /var/lib/machinemusume 에 있고 배포로 바뀌지 않는다. (인증서가 바뀌면 지문이 바뀐다)
set -euo pipefail

TAG="${1:?사용법: sudo server/deploy/deploy.sh <태그>   (예: v0.2.0)}"
[ "$(id -u)" = 0 ] || { echo "root 권한이 필요합니다. sudo 로 실행하세요." >&2; exit 1; }
OWNER="${SUDO_USER:?sudo 로 실행하세요 (저장소 소유자를 알아야 합니다)}"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
APP=/opt/machinemusume
LOBBY=machinemusume-server
WORKER=machinemusume-worker
VENV="$APP/worker-venv"
as_owner() { runuser -u "$OWNER" -- "$@"; }
add_system_user() { id "$1" >/dev/null 2>&1 || { useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$1"; echo "계정 $1 을 만들었습니다."; }; }

COMMIT="$(as_owner git -C "$REPO" rev-parse --verify --quiet "refs/tags/$TAG^{commit}")" \
  || { echo "저장소에 태그 '$TAG' 가 없습니다." >&2; exit 1; }

# 계정과 그룹: 둘 다 로그인 불가. 소켓은 mmipc 그룹(mmserver 와 워커)만 쓸 수 있다.
add_system_user mmserver
add_system_user mmworker
getent group mmipc >/dev/null || { groupadd --system mmipc; echo "그룹 mmipc 를 만들었습니다."; }
id -nG mmserver | tr ' ' '\n' | grep -qx mmipc || { usermod -aG mmipc mmserver; echo "mmserver 를 mmipc 그룹에 넣었습니다."; }

install -d -m 0755 -o root -g root "$APP" "$APP/releases"
DEST="$APP/releases/$TAG"
if [ -e "$DEST" ]; then
  echo "이미 풀려 있는 릴리스입니다: $DEST (덮어쓰지 않고 그대로 씁니다)"
else
  TMP="$(mktemp -d "$APP/releases/.tmp.XXXXXX")"
  PATHS="server common sdk sim"
  for extra in client launcher; do  # 옛 태그에는 없을 수 있다
    as_owner git -C "$REPO" cat-file -e "$TAG:$extra" 2>/dev/null && PATHS="$PATHS $extra"
  done
  HAS_GUI=no  # 런처 창 코드(tools/launcher_gui)는 런처 코드 묶음(update-code)을 만들 때만 쓰고 릴리스에는 남기지 않는다
  as_owner git -C "$REPO" cat-file -e "$TAG:tools/launcher_gui" 2>/dev/null && { PATHS="$PATHS tools/launcher_gui"; HAS_GUI=yes; }
  as_owner git -C "$REPO" archive --format=tar "$TAG" $PATHS | tar -x --no-same-owner -C "$TMP"
  printf '%s %s\n' "$TAG" "$COMMIT" > "$TMP/VERSION"
  UPDATE_KEY=/etc/machinemusume/update-signing.key
  SIGN_PASS=""
  PASS_ARGS=()
  if [ -f "$TMP/launcher/make_update.py" ]; then
    if [ -f "$UPDATE_KEY" ]; then
      if [ "$(head -c 7 "$UPDATE_KEY")" = 'mmkey1$' ]; then   # 암호로 보호된 서명 키(C-49 D①): 암호는 표준 입력의 첫 줄(터미널이면 입력)로만 받는다
        if [ -t 0 ]; then IFS= read -rs -p "서명 키의 암호: " SIGN_PASS || true; echo; else IFS= read -r SIGN_PASS || true; fi
        if [ -z "$SIGN_PASS" ]; then
          echo "서명 키의 암호가 필요합니다: 표준 입력의 첫 줄에 주세요 (printf '%s\\n' \"\$암호\" | sudo server/deploy/deploy.sh $TAG). 배포를 시작하지 않았습니다." >&2
          rm -rf "$TMP"; exit 1
        fi
        printf '%s\n' "$SIGN_PASS" | python3 -B -I "$TMP/launcher/make_update.py" pubkey "$UPDATE_KEY" --passphrase-stdin >/dev/null 2>&1 \
          || { echo "서명 키의 암호가 맞지 않습니다. 배포를 시작하지 않았습니다." >&2; rm -rf "$TMP"; exit 1; }
        PASS_ARGS=(--passphrase-stdin)
      fi
      printf '%s\n' "$SIGN_PASS" | python3 -B -I "$TMP/launcher/make_update.py" build --root "$TMP" --version "$TAG" --commit "$COMMIT" --key "$UPDATE_KEY" "${PASS_ARGS[@]}" \
        || { echo "[경고] 클라이언트 업데이트 목록을 만들지 못했습니다. 서버는 배포하지만 업데이트는 제공하지 않습니다." >&2; rm -rf "$TMP/update"; }
      if [ "$HAS_GUI" = yes ] && [ -f "$TMP/launcher/bootstrap.py" ]; then  # 런처 자신의 코드 묶음(채널 code, launcher/SELF_UPDATE.md). 실패해도 클라이언트 업데이트는 그대로다
        printf '%s\n' "$SIGN_PASS" | python3 -B -I "$TMP/launcher/make_update.py" build --channel code --root "$TMP" --version "$TAG" --commit "$COMMIT" --key "$UPDATE_KEY" "${PASS_ARGS[@]}" \
          || { echo "[경고] 런처 코드 묶음을 만들지 못했습니다. 런처 코드 업데이트는 제공하지 않습니다." >&2; rm -rf "$TMP/update-code"; }
      fi
      unset SIGN_PASS    # 쓴 뒤에는 지운다
    else
      echo "[경고] 서명 키($UPDATE_KEY)가 없어 클라이언트 업데이트를 제공하지 않습니다. (launcher/README.md 의 '서명 키 만들기')" >&2
    fi
  fi
  rm -rf "$TMP/tools"  # tools/launcher_gui 는 위에서 쓰고 끝났다
  chown -R root:root "$TMP"
  chmod -R a+rX,go-w "$TMP"
  mv "$TMP" "$DEST"
  echo "릴리스를 풀었습니다: $DEST"
fi

# 워커 실행 환경: 이 릴리스에 워커가 있을 때만. 고정(requirements)의 해시가 바뀌었을 때만 다시 설치한다.
HAS_WORKER=no
[ -f "$DEST/server/deploy/$WORKER.service" ] && [ -f "$DEST/server/worker/requirements.txt" ] && HAS_WORKER=yes
if [ "$HAS_WORKER" = yes ]; then
  WANT="$(sha256sum "$DEST/server/worker/requirements.txt" | cut -d' ' -f1)"
  HAVE="$(cat "$VENV/.requirements.sha256" 2>/dev/null || true)"
  if [ ! -x "$VENV/bin/python" ] || [ "$WANT" != "$HAVE" ]; then
    echo "워커 실행 환경을 만듭니다: $VENV (pip 로 설치하므로 인터넷이 필요합니다)"
    [ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
    "$VENV/bin/pip" install --no-cache-dir --disable-pip-version-check --only-binary=:all: -q -r "$DEST/server/worker/requirements.txt"
    printf '%s\n' "$WANT" > "$VENV/.requirements.sha256"
    chmod -R a+rX,go-w "$VENV"
  fi
fi

ln -sfn "$DEST" "$APP/current.new"
mv -T "$APP/current.new" "$APP/current"
echo "current -> $(readlink "$APP/current")"

install -m 0644 -o root -g root "$DEST/server/deploy/$LOBBY.service" "/etc/systemd/system/$LOBBY.service"
if [ "$HAS_WORKER" = yes ]; then
  install -m 0644 -o root -g root "$DEST/server/deploy/$WORKER.service" "/etc/systemd/system/$WORKER.service"
fi
systemctl daemon-reload

systemctl enable "$LOBBY" >/dev/null 2>&1
systemctl restart "$LOBBY"
if [ "$HAS_WORKER" = yes ]; then
  systemctl enable "$WORKER" >/dev/null 2>&1
  systemctl restart "$WORKER"
elif [ -f "/etc/systemd/system/$WORKER.service" ]; then
  echo "이 릴리스($TAG)에는 워커가 없어 워커 서비스를 멈춥니다."
  systemctl disable --now "$WORKER" >/dev/null 2>&1 || true
fi
sleep 2

status=0
for svc in "$LOBBY" $([ "$HAS_WORKER" = yes ] && echo "$WORKER"); do
  if systemctl is-active --quiet "$svc"; then
    echo "서비스 실행 중: $svc ($(cat "$DEST/VERSION"))"
  else
    echo "서비스가 시작되지 못했습니다. journalctl -u $svc -n 30 --no-pager" >&2
    status=1
  fi
done

# DuckDNS 갱신(5분마다 이 서버의 공인 IP 를 도메인에 등록). 서비스를 다시 시작한 **뒤**에 하고 실패해도 배포를 실패로 치지 않는다.
# 설정 파일(/etc/machinemusume/duckdns.env: 이름과 토큰)이 있을 때만 타이머를 켠다. 없으면 켜지 않는다(server/deploy/README.md "DuckDNS 갱신").
DDNS=machinemusume-duckdns
if [ -f "$DEST/server/deploy/$DDNS.service" ] && [ -f "$DEST/server/deploy/$DDNS.timer" ] && [ -f "$DEST/server/deploy/duckdns-update.sh" ]; then
  install -m 0644 -o root -g root "$DEST/server/deploy/$DDNS.service" "/etc/systemd/system/$DDNS.service" || true
  install -m 0644 -o root -g root "$DEST/server/deploy/$DDNS.timer" "/etc/systemd/system/$DDNS.timer" || true
  systemctl daemon-reload || true
  if [ -f /etc/machinemusume/duckdns.env ]; then
    if systemctl enable --now "$DDNS.timer" >/dev/null 2>&1; then
      echo "DuckDNS 갱신 타이머: 켜짐"
    else
      echo "경고: DuckDNS 갱신 타이머를 켜지 못했습니다. systemctl status $DDNS.timer" >&2
    fi
  else
    echo "DuckDNS 갱신 타이머: 설정 파일(/etc/machinemusume/duckdns.env)이 없어 켜지 않았습니다. 켜는 방법은 server/deploy/README.md \"DuckDNS 갱신\""
  fi
elif [ -f "/etc/systemd/system/$DDNS.timer" ]; then
  echo "이 릴리스($TAG)에는 DuckDNS 갱신이 없어 타이머를 멈춥니다."
  systemctl disable --now "$DDNS.timer" >/dev/null 2>&1 || true
fi
# 포트 매핑 점검(2분마다 공유기의 TCP 7979 매핑이 이 PC 의 현재 내부 주소를 가리키는지 보고 아니면 다시 등록). 서버 PC 의 내부 주소가 DHCP 로 바뀌어도
# 접속이 끊긴 채 있지 않게 한다(docs/collab S-38). 설정 파일이 필요 없다. 서비스를 다시 시작한 **뒤**에 하고 실패해도 배포를 실패로 치지 않는다.
PMAP=machinemusume-portmap
if [ -f "$DEST/server/deploy/$PMAP.service" ] && [ -f "$DEST/server/deploy/$PMAP.timer" ] && [ -f "$DEST/server/deploy/portmap-keeper.py" ]; then
  install -m 0644 -o root -g root "$DEST/server/deploy/$PMAP.service" "/etc/systemd/system/$PMAP.service" || true
  install -m 0644 -o root -g root "$DEST/server/deploy/$PMAP.timer" "/etc/systemd/system/$PMAP.timer" || true
  systemctl daemon-reload || true
  if systemctl enable --now "$PMAP.timer" >/dev/null 2>&1; then
    echo "포트 매핑 점검 타이머: 켜짐"
  else
    echo "경고: 포트 매핑 점검 타이머를 켜지 못했습니다. systemctl status $PMAP.timer" >&2
  fi
elif [ -f "/etc/systemd/system/$PMAP.timer" ]; then
  echo "이 릴리스($TAG)에는 포트 매핑 점검이 없어 타이머를 멈춥니다."
  systemctl disable --now "$PMAP.timer" >/dev/null 2>&1 || true
fi
exit $status
