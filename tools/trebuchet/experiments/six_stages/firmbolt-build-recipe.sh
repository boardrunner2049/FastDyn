#!/bin/sh
# Run in a new directory with authenticated Git access to FirmBOLT, CMake >=3.31,
# Ninja, GCC/G++, GNU gold, zlib and Zstandard development packages.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
git clone --no-checkout https://github.com/boardrunner2049/firmbolt.git firmbolt
git -C firmbolt checkout --detach 7be4aa08016479dbab3bc96687adfaab5e3eb230
git -C firmbolt submodule update --init --depth=1 third_party/preflight/llvm-project
cd firmbolt
test "$(git -C third_party/preflight/llvm-project rev-parse HEAD)" = 7864c0736a8a09670dfbfc513f1e9649799f2486
tool/preflight/apply-llvm-integration.sh
cmake -S third_party/preflight/llvm-project/llvm -B third_party/preflight/llvm-build -G Ninja \
  "-DFIRMBOLT_NATIVE_SOURCE_DIR=$PWD/src/PLO" -DCMAKE_BUILD_TYPE=Release \
  -DLLVM_ENABLE_ASSERTIONS=ON -DLLVM_ENABLE_ZLIB=FORCE_ON -DLLVM_ENABLE_ZSTD=FORCE_ON \
  -DLLVM_ENABLE_PROJECTS=bolt '-DLLVM_TARGETS_TO_BUILD=ARM;X86;AArch64;RISCV' \
  -DLLVM_INCLUDE_TESTS=OFF -DLLVM_INCLUDE_BENCHMARKS=OFF -DLLVM_INCLUDE_EXAMPLES=OFF \
  -DLLVM_USE_LINKER=gold -DLLVM_PARALLEL_LINK_JOBS=1
# Supply pinned main's missing enum definition for GCC 13.
python3 "$here/firmbolt-gcc-include.py" third_party/preflight/llvm-build/build.ninja
ninja -C third_party/preflight/llvm-build -j22 llvm-bolt
third_party/preflight/llvm-build/bin/llvm-bolt --version
