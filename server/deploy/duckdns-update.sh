#!/bin/bash
# DuckDNS 갱신: 이 서버의 공인 IP 를 DuckDNS 이름에 등록한다. 집 IP 가 바뀌어도 도메인이 서버를 가리키게 하려는 것이다(docs/collab C-38 §6).
# 서비스(machinemusume-duckdns)가 5분마다 부른다. DuckDNS 는 요청이 온 주소(이 서버의 공인 IPv4)를 그대로 등록한다(ip= 를 비워 둔다).
#
# 설정 파일(저장소 밖, root 전용 0600, 서비스가 systemd 자격 증명으로 읽는다): /etc/machinemusume/duckdns.env
#     DUCKDNS_DOMAIN=<이름의 앞부분>      (예: abcdef 이면 abcdef.duckdns.org. 전체 주소로 적어도 받는다)
#     DUCKDNS_TOKEN=<DuckDNS 계정의 토큰>
# 시험용 환경 변수: DUCKDNS_ENV_FILE(설정 파일 경로), DUCKDNS_URL(갱신 주소. 줄 때만 http 를 허용한다).
#
# **이름, 토큰, IP 는 출력하지 않는다**(저널에는 결과 한 줄만 남는다). 토큰은 명령행 인자로도 넘기지 않는다(curl 설정을 표준입력으로 준다: ps 로 보이지 않게).
# 종료 코드: 0 성공, 1 요청 실패나 DuckDNS 가 거절(KO), 2 설정 오류.
set -euo pipefail

CONF="${DUCKDNS_ENV_FILE:-${CREDENTIALS_DIRECTORY:+$CREDENTIALS_DIRECTORY/duckdns}}"
if [ -z "$CONF" ] || [ ! -r "$CONF" ]; then
  echo "[DUCKDNS] 설정 파일을 읽을 수 없습니다 (/etc/machinemusume/duckdns.env)" >&2
  exit 2
fi

domain=""
token=""
while IFS= read -r line || [ -n "$line" ]; do
  line="${line%$'\r'}"
  case "$line" in
    DUCKDNS_DOMAIN=*) domain="${line#*=}" ;;
    DUCKDNS_TOKEN=*) token="${line#*=}" ;;
  esac
done < "$CONF"
domain="${domain//\"/}"; domain="${domain//\'/}"; domain="${domain%.duckdns.org}"
token="${token//\"/}"; token="${token//\'/}"
if ! [[ "$domain" =~ ^[a-z0-9-]{1,63}$ ]]; then
  echo "[DUCKDNS] DUCKDNS_DOMAIN 이 없거나 모양이 올바르지 않습니다 (소문자, 숫자, - 만)" >&2
  exit 2
fi
if ! [[ "$token" =~ ^[A-Za-z0-9-]{8,64}$ ]]; then
  echo "[DUCKDNS] DUCKDNS_TOKEN 이 없거나 모양이 올바르지 않습니다" >&2
  exit 2
fi

URL="${DUCKDNS_URL:-https://www.duckdns.org/update}"
PROTO="=https"
[ -n "${DUCKDNS_URL:-}" ] && PROTO="=http,https"

# -4: IPv4 로 접속해서 DuckDNS 가 공인 IPv4 를 등록하게 한다. 이름과 토큰은 검사를 통과해 따옴표나 줄바꿈이 없다.
if ! body="$(printf 'url = "%s?domains=%s&token=%s&ip=&verbose=true"\n' "$URL" "$domain" "$token" \
             | curl -4 -fsS --max-time 20 --proto "$PROTO" -K - 2>/dev/null)"; then
  echo "[DUCKDNS] 요청에 실패했습니다 (네트워크나 DuckDNS 응답 오류). 다음 주기에 다시 합니다" >&2
  exit 1
fi
first="${body%%$'\n'*}"
if [ "$first" != "OK" ]; then
  echo "[DUCKDNS] 갱신이 거절됐습니다 (KO). 이름과 토큰을 확인하세요" >&2
  exit 1
fi
if [[ "$body" == *UPDATED* ]]; then
  echo "[DUCKDNS] 갱신함 (IP 가 바뀌어 새로 등록했다)"
elif [[ "$body" == *NOCHANGE* ]]; then
  echo "[DUCKDNS] 변경 없음"
else
  echo "[DUCKDNS] 갱신 OK"
fi
