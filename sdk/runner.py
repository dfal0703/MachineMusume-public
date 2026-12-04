"""wasmtime 샌드박스에서 모델 번들을 실행한다. 서버 경기 워커와 클라이언트의 로컬 시험이 같은 코드를 쓴다.

설계는 docs/MODEL_INTERFACE.md. 요약:
- 가져오기(import)를 하나도 주지 않는다. 모델은 파일, 네트워크, 시계, 난수에 닿을 수 없다.
- 호출마다 연산량(fuel)을 채워 주고, 다 쓰면 트랩으로 멈춘다. (시계가 아니라 명령어 수라서 서버가 바빠도 결과가 같다)
- 메모리는 한도까지만 늘어난다.
- 스레드, relaxed-SIMD 등 결과가 달라질 수 있는 기능은 끄고, NaN 은 정규화한다.
- 모델이 낸 행동은 믿지 않는다: NaN/무한대는 0 으로, 범위는 [-1, 1] 로 자른다.
"""
from dataclasses import dataclass

import numpy as np
import wasmtime

from .bundle import ABI_VERSION, Bundle, read_bundle

_I32_MIN, _I32_MAX = -(2 ** 31), 2 ** 31 - 1


class PolicyError(Exception):
    """모델을 실행할 수 없다. code 는 짧은 영문 식별자다."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Limits:
    """실행 한도 (docs/MODEL_INTERFACE.md 의 제안값. 시험하며 조정한다)."""
    step_fuel: int = 5_000_000          # 제어 스텝(step 호출) 한 번에 쓸 수 있는 연산량
    init_fuel: int = 100_000_000        # 인스턴스화와 init 에 쓸 수 있는 연산량
    memory_bytes: int = 64 * 1024 * 1024


UPLOAD_MAX_FUEL_PER_STEP = 1_000_000
"""업로드 시험(trial_run)에서 스텝당 연산량이 이 값을 **넘는** 모델은 대표 모델로 등록할 수 없다.

사용자 결정(2026-11-16, 서버 PC의 제안 S-5/S-7을 따름). 경기 중의 한도(Limits.step_fuel, 5,000,000)와는 별개다:
등록 단계에서 무거운 모델을 미리 걸러 경기 시간이 늘어나는 것을 막는다. 256×256 MLP(스텝당 835,201)는 통과한다.
"""


@dataclass(frozen=True)
class TrialReport:
    steps: int
    max_fuel_per_step: int
    violations: int  # NaN/무한대를 낸 스텝 수


_engine = None


def _get_engine():
    global _engine
    if _engine is None:
        cfg = wasmtime.Config()
        cfg.consume_fuel = True
        cfg.cranelift_nan_canonicalization = True  # NaN 의 비트 패턴을 하나로 고정 (플랫폼 간 재현성)
        # 결과가 실행 환경에 따라 달라질 수 있거나, 우리가 쓰지 않는 기능은 모두 끈다.
        for name in ("wasm_threads", "wasm_relaxed_simd", "wasm_memory64", "wasm_multi_memory",
                     "wasm_component_model", "wasm_gc", "wasm_exceptions", "wasm_stack_switching",
                     "wasm_custom_page_sizes", "shared_memory"):
            setattr(cfg, name, False)
        _engine = wasmtime.Engine(cfg)
    return _engine


def _to_i32(n):
    return ((int(n) + 2 ** 31) % 2 ** 32) - 2 ** 31


def _trap_error(e, where):
    if isinstance(e, wasmtime.Trap):
        code = getattr(e.trap_code, "name", None)
        code = code.lower() if code else "trap"
        return PolicyError(code, f"{where} 중 트랩: {code}")
    return PolicyError("runtime_error", f"{where} 중 오류: {type(e).__name__}")


class PolicyRunner:
    """번들 하나를 인스턴스화하고 제어 스텝마다 관측 -> 행동을 계산한다. 경기마다 새로 만든다."""

    def __init__(self, bundle, seed=0, limits=Limits()):
        if not isinstance(bundle, Bundle):
            raise TypeError("Bundle 이 필요하다 (read_bundle 로 읽는다)")
        self.bundle = bundle
        self.limits = limits
        self.violations = 0
        self.last_fuel = 0
        engine = _get_engine()
        try:
            module = wasmtime.Module(engine, bundle.wasm)
        except Exception as e:
            raise PolicyError("bad_wasm", f"WASM 모듈을 읽을 수 없다 ({type(e).__name__})") from None
        if len(module.imports) != 0:
            names = [f"{i.module}.{i.name}" for i in module.imports][:3]
            raise PolicyError("imports_not_allowed", f"가져오기(import)를 요구하는 모듈은 실행하지 않는다: {names}")
        self._check_exports(module)

        store = wasmtime.Store(engine)
        store.set_limits(memory_size=limits.memory_bytes, table_elements=100_000,
                         instances=1, tables=8, memories=1)
        self._store = store
        store.set_fuel(limits.init_fuel)
        try:
            instance = wasmtime.Instance(store, module, [])
        except Exception as e:
            raise _trap_error(e, "인스턴스화") from None
        ex = instance.exports(store)
        self._ex = ex
        self._mem = ex["memory"]

        if bundle.data:
            self._load_data(bundle.data)
        if "init" in ex:
            store.set_fuel(limits.init_fuel)
            try:
                rc = ex["init"](store, _to_i32(seed))
            except Exception as e:
                raise _trap_error(e, "init") from None
            if rc not in (None, 0):
                raise PolicyError("init_failed", f"init 가 오류 코드 {rc} 를 돌려줬다")

        manifest = bundle.manifest
        abi = self._call("abi_version")
        if abi != ABI_VERSION or abi != manifest["abi"]:
            raise PolicyError("abi_mismatch", f"모듈의 abi_version 이 {abi} 이다 (기대: {ABI_VERSION})")
        self.obs_dim = self._call("obs_dim")
        self.act_dim = self._call("act_dim")
        if self.obs_dim != manifest["obs_dim"] or self.act_dim != manifest["act_dim"]:
            raise PolicyError("dim_mismatch", f"모듈의 차원 ({self.obs_dim}, {self.act_dim}) 이 manifest ({manifest['obs_dim']}, {manifest['act_dim']}) 와 다르다")
        self._obs_ptr = self._call("obs_ptr")
        self._act_ptr = self._call("act_ptr")
        mem_size = self._mem.data_len(store)
        for label, ptr, dim in (("obs", self._obs_ptr, self.obs_dim), ("act", self._act_ptr, self.act_dim)):
            if ptr < 0 or ptr % 4 != 0 or ptr + 4 * dim > mem_size:
                raise PolicyError("bad_pointer", f"{label}_ptr 가 메모리 밖이거나 4바이트 정렬이 아니다 ({ptr})")

    # ---------- 준비 ----------

    @staticmethod
    def _check_exports(module):
        exports = {e.name: e.type for e in module.exports}
        if not isinstance(exports.get("memory"), wasmtime.MemoryType):
            raise PolicyError("missing_export", "memory 를 내보내야 한다")
        sigs = {"abi_version": (0, 1), "obs_dim": (0, 1), "act_dim": (0, 1), "obs_ptr": (0, 1),
                "act_ptr": (0, 1), "step": (0, 0)}
        optional = {"init": [(1, 0), (1, 1)], "data_ptr": [(0, 1)], "data_len": [(0, 1)]}
        for name, (np_, nr) in sigs.items():
            t = exports.get(name)
            if not isinstance(t, wasmtime.FuncType):
                raise PolicyError("missing_export", f"{name} 를 내보내야 한다")
            if len(t.params) != np_ or len(t.results) != nr or any(str(v) != "i32" for v in list(t.params) + list(t.results)):
                raise PolicyError("bad_signature", f"{name} 의 시그니처가 ABI 와 다르다")
        for name, allowed in optional.items():
            t = exports.get(name)
            if t is None:
                continue
            if not isinstance(t, wasmtime.FuncType) or (len(t.params), len(t.results)) not in allowed \
                    or any(str(v) != "i32" for v in list(t.params) + list(t.results)):
                raise PolicyError("bad_signature", f"{name} 의 시그니처가 ABI 와 다르다")

    def _call(self, name, *args):
        self._store.set_fuel(self.limits.init_fuel)
        try:
            return self._ex[name](self._store, *args)
        except Exception as e:
            raise _trap_error(e, name) from None

    def _load_data(self, data):
        if "data_ptr" not in self._ex or "data_len" not in self._ex:
            raise PolicyError("no_data_support", "data.bin 이 있는데 모듈이 data_ptr/data_len 을 내보내지 않는다")
        ptr = self._call("data_ptr")
        cap = self._call("data_len")
        if len(data) > cap:
            raise PolicyError("data_too_large", f"data.bin ({len(data):,}바이트)이 모듈이 받을 수 있는 크기({cap:,}바이트)를 넘는다")
        if ptr < 0 or ptr + len(data) > self._mem.data_len(self._store):
            raise PolicyError("bad_pointer", f"data_ptr 가 메모리 밖이다 ({ptr})")
        self._mem.write(self._store, data, ptr)

    # ---------- 실행 ----------

    def step(self, obs):
        """관측(길이 obs_dim)을 넣고 행동(길이 act_dim, 값 [-1, 1])을 돌려받는다. 트랩이면 PolicyError."""
        arr = np.asarray(obs, dtype="<f4")
        if arr.shape != (self.obs_dim,):
            raise ValueError(f"관측은 ({self.obs_dim},) 모양이어야 한다 (받은 모양: {arr.shape})")
        store = self._store
        store.set_fuel(self.limits.step_fuel)
        self._mem.write(store, arr.tobytes(), self._obs_ptr)
        try:
            self._ex["step"](store)
        except Exception as e:
            raise _trap_error(e, "step") from None
        self.last_fuel = self.limits.step_fuel - store.get_fuel()
        raw = self._mem.read(store, self._act_ptr, self._act_ptr + 4 * self.act_dim)
        act = np.frombuffer(bytes(raw), dtype="<f4").astype(np.float32)
        bad = ~np.isfinite(act)
        if bad.any():
            self.violations += 1
            act[bad] = 0.0
        np.clip(act, -1.0, 1.0, out=act)
        return act


# ---------- 편의 함수 ----------

def load(blob, seed=0, limits=Limits()):
    """번들 바이트를 읽어 PolicyRunner 를 만든다. BundleError 또는 PolicyError."""
    return PolicyRunner(read_bundle(blob), seed=seed, limits=limits)


def trial_run(runner, steps=200, seed=0):
    """무작위 관측으로 steps 번 돌려 본다 (업로드 검증과 로컬 시험용). 트랩이면 PolicyError."""
    rng = np.random.default_rng(seed)
    max_fuel = 0
    for _ in range(steps):
        runner.step(rng.standard_normal(runner.obs_dim).astype(np.float32))
        max_fuel = max(max_fuel, runner.last_fuel)
    return TrialReport(steps=steps, max_fuel_per_step=max_fuel, violations=runner.violations)


def check_upload(report):
    """업로드 시험 결과(TrialReport)가 대표 모델 등록 기준을 넘으면 PolicyError("too_heavy")를 올린다.

    스텝당 연산량이 UPLOAD_MAX_FUEL_PER_STEP 를 넘는 경우다. 같은 값(1,000,000)이면 통과한다.
    서버의 업로드 검증과 클라이언트의 로컬 시험(`python -m sdk check`)이 같은 기준을 쓰도록 여기 둔다.
    """
    if report.max_fuel_per_step > UPLOAD_MAX_FUEL_PER_STEP:
        raise PolicyError(
            "too_heavy",
            f"스텝당 연산량 {report.max_fuel_per_step:,} 이 대표 모델 등록 기준 {UPLOAD_MAX_FUEL_PER_STEP:,} 을 넘는다. "
            "모델을 더 작게 만들어 달라 (경기 중 한도 5,000,000 과는 별개의 등록 기준이다)")
