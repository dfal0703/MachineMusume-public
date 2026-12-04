"""머신무스메 물리 시뮬레이션. 클라이언트의 훈련장과 서버의 경기 워커가 **같은 코드**를 쓴다. 설명은 sim/README.md.

저장소 루트가 import 경로에 있으면 `from sim import arena, training, race` 로 쓴다. (common/, sdk/ 와 같은 방식)
이 패키지는 Qt 를 쓰지 않는다. `arena`, `training`, `replay` 는 mujoco 와 numpy 만 필요하고, `race` 는 sdk(wasmtime)도 쓴다.

아래 상수는 모델과 맺는 **계약**이다. 바꾸면 이미 올라간 모델이 깨지므로 INTERFACE_VERSION 을 올린다.
모델 번들의 manifest.json 의 "interface" 가 이 값과 같아야 경기에 들어올 수 있다.
"""

INTERFACE_VERSION = 1

PHYSICS_DT = 0.005        # 물리 스텝 (초). 200Hz
CONTROL_HZ = 50           # 모델이 행동을 바꾸는 주기
SUBSTEPS = 4              # 제어 1회당 물리 스텝 수 (PHYSICS_DT * SUBSTEPS * CONTROL_HZ == 1)

# 관측·행동 벡터 길이. 구성은 sim/README.md 의 표와 arena.OBS_LAYOUT.
OBS_DIM = 38
ACT_DIM = 10

assert abs(PHYSICS_DT * SUBSTEPS * CONTROL_HZ - 1.0) < 1e-12
