#!/usr/bin/env python3
"""nn_core 를 WASM 으로 빌드해 sdk/core.wasm 과 sdk/core.wasm.sha256 을 만든다.

    python sdk/nn_core/build.py

필요한 것: Rust (rustup). 툴체인 버전은 rust-toolchain.toml 이 고정한다.
빌드 결과(sdk/core.wasm)는 저장소에 들어 있다. 일반 사용자와 서버는 Rust 가 필요 없다.
"""
import hashlib
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SDK = os.path.dirname(HERE)
BUILT = os.path.join(HERE, "target", "wasm32-unknown-unknown", "release", "mm_nn_core.wasm")
OUT = os.path.join(SDK, "core.wasm")


def find_cargo():
    found = shutil.which("cargo")
    if found:
        return found
    name = "cargo.exe" if os.name == "nt" else "cargo"
    candidate = os.path.join(os.path.expanduser("~"), ".cargo", "bin", name)
    if os.path.exists(candidate):
        return candidate
    sys.exit("cargo 를 찾을 수 없다. Rust 를 설치하라: https://rustup.rs")


def main():
    cargo = find_cargo()
    cmd = [cargo, "build", "--release", "--target", "wasm32-unknown-unknown"]
    if os.path.exists(os.path.join(HERE, "Cargo.lock")):
        cmd.append("--locked")  # 잠금 파일이 있으면 그대로 쓴다 (의존성이 없어서 사실상 형식적이다)
    subprocess.run(cmd, cwd=HERE, check=True)
    shutil.copyfile(BUILT, OUT)
    with open(OUT, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    with open(OUT + ".sha256", "w", encoding="ascii", newline="\n") as f:
        f.write(digest + "\n")
    print(f"{OUT}: {os.path.getsize(OUT):,} bytes, sha256 {digest}")


if __name__ == "__main__":
    main()
