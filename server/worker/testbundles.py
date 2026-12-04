"""시험용 모델 번들 만들기. 정상 모델과 규칙을 어기는 모델(무한 루프, NaN, 트랩, 차원 불일치...)을 WAT 으로 짠다.
워커 시험에서만 쓴다 (서버 동작에는 필요 없다)."""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _p in (_HERE, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import numpy as np  # noqa: E402
import wasmtime  # noqa: E402
from sdk import bundle  # noqa: E402

import sim  # noqa: E402

OBS_DIM, ACT_DIM = sim.OBS_DIM, sim.ACT_DIM  # 경기와 맺는 계약 (sim/__init__.py)
ACT_PTR = 512  # 관측(38 x 4바이트 = 152)이 끝난 뒤


def policy_bundle(step_body="", name="test", obs_dim=OBS_DIM, act_dim=ACT_DIM, extra=""):
    """step 의 본문(WAT 명령들)을 주면 ABI 를 갖춘 번들을 만든다. 행동은 메모리 512번지부터 f32 로 쓴다."""
    wat = f"""
    (module
      (memory (export "memory") 1)
      (func (export "abi_version") (result i32) i32.const 1)
      (func (export "obs_dim") (result i32) i32.const {obs_dim})
      (func (export "act_dim") (result i32) i32.const {act_dim})
      (func (export "obs_ptr") (result i32) i32.const 0)
      (func (export "act_ptr") (result i32) i32.const {ACT_PTR})
      {extra}
      (func (export "step") (local $i i32) {step_body}))
    """
    manifest = {"kind": "wasm", "abi": 1, "interface": 1, "name": name, "obs_dim": obs_dim, "act_dim": act_dim}
    return bundle.write_bundle(manifest, wasmtime.wat2wasm(wat))


def _store_all(value_wat, act_dim=ACT_DIM):
    return "".join(f"(f32.store (i32.const {ACT_PTR + 4 * k}) (f32.const {value_wat}))" for k in range(act_dim))


def good_bundle(value=0.3, name="good"):
    """모든 관절에 일정한 힘을 준다."""
    return policy_bundle(_store_all(value), name=name)


def spin_bundle():
    """step 에서 무한 루프 -> 연산량 한도에서 트랩."""
    return policy_bundle("(loop $l (br $l))", name="spin")


def burn_bundle(iterations, name="burn"):
    """step 마다 iterations 번 도는 루프로 연산량을 쓴다(트랩하지 않을 만큼). 값은 일정한 힘."""
    body = (f"(loop $l (local.set $i (i32.add (local.get $i) (i32.const 1))) "
            f"(br_if $l (i32.lt_u (local.get $i) (i32.const {iterations})))) " + _store_all("0.1"))
    return policy_bundle(body, name=name)


def nan_bundle():
    """행동에 NaN 을 쓴다 -> 러너가 0 으로 바꾸고 위반으로 센다 (실격은 아님)."""
    return policy_bundle(_store_all("nan"), name="nan")


def trap_bundle():
    return policy_bundle("unreachable", name="trap")


def wrong_dims_bundle():
    """관측 4, 행동 2 짜리 모델 (경기의 38, 10 과 다르다)."""
    return policy_bundle("", name="wrongdims", obs_dim=4, act_dim=2)


def grow_bundle():
    """step 마다 메모리를 엄청 늘리려 한다 -> 러너의 한도가 거부(-1)하고 모델은 계속 돈다."""
    return policy_bundle("(drop (memory.grow (i32.const 100000))) " + _store_all("0.2"), name="grow")


def mlp_bundle(hidden=(16,), seed=0, name="mlp"):
    """진짜 신경망 코어(sdk/core.wasm)에 무작위 가중치를 담은 번들 (경기의 관측 38, 행동 10)."""
    rng = np.random.default_rng(seed)
    dims = [OBS_DIM, *hidden, ACT_DIM]
    layers = [(rng.standard_normal((dims[k + 1], dims[k])) / np.sqrt(dims[k]), rng.standard_normal(dims[k + 1]) * 0.1, "tanh")
              for k in range(len(dims) - 1)]
    return bundle.pack_mlp(layers, name=name)
