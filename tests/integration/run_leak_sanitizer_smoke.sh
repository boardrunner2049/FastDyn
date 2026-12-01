#!/usr/bin/env bash
# Run from an activated FastDyn environment with a built plugin and ARM QEMU.
set -euo pipefail

if (( $# < 1 || $# > 2 )); then
    echo "Usage: $0 NEW_OUTPUT_DIR [PINNED_FREERTOS_KERNEL_DIR]" >&2
    exit 2
fi

mkdir -- "$1"
workdir=$(cd -- "$1" && pwd)
if (( $# == 2 )); then
    kernel=$(cd -- "$2" && pwd)
else
    kernel="$workdir/FreeRTOS-Kernel"
    git init -q "$kernel"
    git -C "$kernel" fetch --depth 1 https://github.com/FreeRTOS/FreeRTOS-Kernel.git dbf70559b27d39c1fdb68dfb9a32140b6a6777a0
    git -C "$kernel" checkout -q --detach FETCH_HEAD
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
bash tests/integration/heap_sanitizer/build-queue.sh "$kernel"
# QEMU requires the per-process no-randomize personality to load its supercache.
if ! setarch "$(uname -m)" -R python tests/integration/leak_sanitizer/check.py "$workdir/checks" --kernel "$kernel"; then
    shopt -s nullglob
    for log in "$workdir/checks"/*.log; do
        echo "$log" >&2
        tail -n 40 "$log" >&2
    done
    exit 1
fi
