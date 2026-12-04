# 경기 워커를 가두는 격리 프로필 (systemd 속성). 사용법과 시험 결과는 WORKER_ISOLATION.md.
#
#   source server/deploy/worker-profile.sh      # PROFILE 배열과 W 함수가 생긴다 (W 는 root 로 실행해야 한다)
#   W $WORKER_PY -I -c "..."                    # 격리 프로필 아래에서 mmworker 계정으로 실행
#
# 같은 속성을 상시 서비스(machinemusume-worker.service)에 쓸 때는 "-p " 를 떼고 [Service] 항목으로 옮기면 된다.
# 일부러 넣지 않은 것: MemoryDenyWriteExecute (wasmtime 의 JIT 이 막힌다), ~@resources (numpy 의 mbind 가 막힌다).
PROFILE=(
  -p User=mmworker -p Group=mmworker
  -p NoNewPrivileges=yes -p CapabilityBoundingSet=
  -p ProtectSystem=strict -p ProtectHome=yes -p PrivateTmp=yes -p PrivateDevices=yes -p PrivateNetwork=yes
  -p ProtectKernelTunables=yes -p ProtectKernelModules=yes -p ProtectKernelLogs=yes -p ProtectControlGroups=yes
  -p ProtectClock=yes -p ProtectHostname=yes -p ProtectProc=invisible -p ProcSubset=pid
  -p RestrictNamespaces=yes -p RestrictRealtime=yes -p RestrictSUIDSGID=yes -p LockPersonality=yes
  -p RestrictAddressFamilies=AF_UNIX -p SystemCallArchitectures=native
  -p SystemCallFilter=@system-service -p "SystemCallFilter=~@privileged"
  -p MemoryMax=2G -p MemorySwapMax=0 -p CPUQuota=100% -p TasksMax=32 -p LimitNOFILE=256 -p LimitCORE=0
  -p UMask=0077
)
WORKER_PY=/opt/machinemusume/worker-venv/bin/python
W() { systemd-run --wait --collect --pipe "${PROFILE[@]}" "$@"; }
