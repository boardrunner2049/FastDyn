#!/bin/sh
# Build the native backend used by Trebuchet. With no argument, clone in the current directory.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
pin=$(git -C "$repo" rev-parse HEAD:third_party/firmbolt)
if [ "$#" -eq 0 ]; then
    git clone --no-checkout https://github.com/boardrunner2049/firmbolt.git firmbolt
    git -C firmbolt checkout --detach "$pin"
    set -- firmbolt
fi
if [ "$#" -ne 1 ]; then
    echo "usage: $0 [pinned-firmbolt-checkout]" >&2
    exit 2
fi
cd "$1"
if [ "$(git rev-parse HEAD)" != "$pin" ]; then
    echo "expected FastDyn's FirmBOLT pin $pin" >&2
    exit 1
fi
git submodule update --init --recursive --depth=1
tool/preflight/apply-llvm-integration.sh
cmake -S third_party/preflight/llvm-project/llvm -B third_party/preflight/llvm-build -G Ninja \
  "-DFIRMBOLT_NATIVE_SOURCE_DIR=$PWD/src/PLO" -DCMAKE_BUILD_TYPE=Release \
  -DLLVM_ENABLE_ASSERTIONS=ON -DLLVM_ENABLE_ZLIB=FORCE_ON -DLLVM_ENABLE_ZSTD=FORCE_ON \
  -DLLVM_ENABLE_PROJECTS=bolt '-DLLVM_TARGETS_TO_BUILD=ARM;X86;AArch64;RISCV' \
  -DLLVM_INCLUDE_TESTS=OFF -DLLVM_INCLUDE_BENCHMARKS=OFF -DLLVM_INCLUDE_EXAMPLES=OFF \
  -DLLVM_USE_LINKER=gold -DLLVM_PARALLEL_LINK_JOBS=1
# Supply pinned main's missing enum definition for GCC 13.
python3 "$here/firmbolt-gcc-include.py" third_party/preflight/llvm-build/build.ninja
ninja -C third_party/preflight/llvm-build -j "${NINJA_JOBS:-22}" llvm-bolt
third_party/preflight/llvm-build/bin/llvm-bolt --version
