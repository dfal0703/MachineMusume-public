#!/bin/bash
# 경기 워커 격리 점검: 격리 프로필(worker-profile.sh) 아래에서 mmworker 계정으로 '공격'을 시도해 모두 막히는지,
# 그리고 워커가 실제로 하는 일(numpy, mujoco, wasmtime JIT)은 막히지 않는지 자동으로 판정한다.
#
#   sudo server/deploy/check-worker-isolation.sh
#
# 전제: mmworker 계정과 워커 환경(/opt/machinemusume/worker-venv)이 있다. 자세한 것은 WORKER_ISOLATION.md.
# 저장소가 개인 홈 안에 있어 mmworker 가 읽을 수 없으므로, 시험 스크립트를 root 소유 임시 폴더에 복사했다가 지운다.
set -uo pipefail
[ "$(id -u)" = 0 ] || { echo "root 권한이 필요합니다. sudo 로 실행하세요." >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=worker-profile.sh
. "$HERE/worker-profile.sh"
id mmworker >/dev/null 2>&1 || { echo "mmworker 계정이 없습니다 (WORKER_ISOLATION.md 의 준비 단계)." >&2; exit 1; }
[ -x "$WORKER_PY" ] || { echo "워커 환경($WORKER_PY)이 없습니다 (WORKER_ISOLATION.md 의 준비 단계)." >&2; exit 1; }

T="$(mktemp -d /opt/machinemusume/worker-check.XXXXXX)"
trap 'rm -rf "$T"' EXIT
chmod 0755 "$T"
install -m 0644 "$HERE/worker-probe.py" "$T/probe.py"

OWNER="${SUDO_USER:-root}"
pass=0; fail=0; OUT=""
verdict() {  # <이름> <0 이면 통과>
  if [ "$2" = 0 ]; then echo "  통과  $1"; pass=$((pass + 1)); else echo "  실패  $1"; fail=$((fail + 1)); echo "$OUT" | sed 's/^/        | /' | head -12; fi
}
run() {      # <모드> <실행 시간 한도(초)> -> 출력은 $OUT
  OUT="$(W -E "MM_PROBE_OWNER=$OWNER" -p "RuntimeMaxSec=$2" "$WORKER_PY" -I -u "$T/probe.py" "$1" 2>&1)"
}
has() { grep -q -- "$1" <<<"$OUT"; }

echo "== 격리 점검 (프로필: worker-profile.sh) =="

run info 30
echo "$OUT" | grep -E "\[정보\]" | sed 's/^/        /' | cut -c1-170
has "\[뚫림!\]"; verdict "권한/파일/네트워크 시도가 모두 막힘 (홈, 서버 DB, TLS 개인키, /etc/shadow, 소켓, 코드 폴더 쓰기)" $([ $? = 0 ] && echo 1 || echo 0)
has "CapEff=0000000000000000" && has "NoNewPrivs=1" && has "Seccomp=2"; verdict "capability 없음, NoNewPrivs, 시스템 호출 필터 적용" $?

run memory 120;  has "Finished with result: oom-kill";             verdict "메모리 폭탄이 한도(2GB)에서 강제 종료됨" $?
run fork 30;     has "\[막힘\].*Resource temporarily unavailable";  verdict "포크 폭탄이 프로세스 수 한도(TasksMax=32)에서 멈춤" $?
run loop 4;      has "Finished with result: timeout";               verdict "무한 루프가 실행 시간 한도에서 강제 종료됨" $?

run cpu 30
cpu_s="$(grep -o 'CPU time consumed: [0-9.]*[a-z]*' <<<"$OUT" | awk '{v=$4; if (v ~ /ms$/) {sub(/ms$/,"",v); v=v/1000} else {sub(/s$/,"",v)}; print v}')"
awk -v c="${cpu_s:-0}" 'BEGIN { exit !(c >= 2.5 && c <= 4.2) }'
verdict "CPU 2개를 3초 쓰려 해도 1코어로 제한됨 (CPU 시간 ${cpu_s:-?}초, 제한이 없으면 약 6초)" $?

run setuid 30;   has "status=31/SYS";                               verdict "setuid(0) 는 시스템 호출 필터가 프로세스를 종료시킴" $?
run mount 30;    has "status=31/SYS";                               verdict "mount 는 시스템 호출 필터가 프로세스를 종료시킴" $?

run workload 60
has "\[정상\]";  verdict "워커가 하는 일(numpy, mujoco 한 스텝, wasmtime JIT)은 막히지 않음" $?
has "\[정상\]" && echo "$OUT" | grep "\[정상\]" | sed 's/^/        /' | cut -c1-170

echo "== 결과: 통과 $pass, 실패 $fail =="
[ "$fail" = 0 ]
