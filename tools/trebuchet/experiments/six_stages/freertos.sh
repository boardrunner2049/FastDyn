#!/usr/bin/env bash
# Regenerate the corpus, independent oracles, guest rewrites, caches and six-arm timings.
set -euo pipefail
source "$(dirname "$0")/common.sh"
: "${BENCH_CPU:?Set BENCH_CPU to the logical CPU for timed FreeRTOS runs}"
workloads=(compute fwbench kernbench libbench algobench)
wl_args=()
for wl in "${workloads[@]}"; do wl_args+=(--workload "$wl"); done
tools/trebuchet/trebuchet.sh fixture firmware
for wl in "${workloads[@]}"; do
    TREBUCHET_WORKLOAD="$wl" tools/trebuchet/trebuchet.sh fixture build
done
original="$WORK/release-original"
"$py" "$scripts/ordinary.py" --corpus "$TREBUCHET_WORK" --work "$original" --qemu "$TREBUCHET_QEMU" \
    --plugin "$RELEASE_PLUGIN" --capture-only "${wl_args[@]}"
for split in train final; do
    "$py" "$here/oracle.py" --corpus "$TREBUCHET_WORK" --launch "$original" --qemu "$STOCK_QEMU" \
        --fastdyn "$PIN_QEMU" --split "$split" --out "$WORK/stock-$split.json"
done
for wl in "${workloads[@]}"; do
    d="$WORK/freertos-full/$wl"
    mkdir -p "$d"
    "$py" tools/trebuchet/lib/gen_toml.py "$TREBUCHET_WORK/$wl/fw/O0/RTOSDemo.out" "$d/input.toml" \
        "$wl" --plugin "$repo/build/libfastdyn.so"
    sed '/^icount =/d' "$d/input.toml" > "$d/ordinary.toml"
    fastdyn compile-launch -c "$d/ordinary.toml" -o "$d/launch" --no-build-fmu
done
"$here/profiler.sh"
"$py" "$here/freertos_profile.py" --jobs 4
"$py" "$here/freertos_rewrite.py" --jobs 4
rewritten="$WORK/release-rewritten"
mkdir "$rewritten"
for wl in "${workloads[@]}"; do
    rw="$WORK/rewrite-capture-$wl"
    "$py" "$scripts/ordinary.py" --corpus "$TREBUCHET_WORK" --work "$rw" --qemu "$TREBUCHET_QEMU" \
        --plugin "$RELEASE_PLUGIN" --workload "$wl" --guest-elf "$GUEST_WORK/$wl/O0-fb/RTOSDemo.out" --capture-only
    for root in "$original" "$rw"; do
        "$py" "$scripts/recompile.py" --root "$root" --workload "$wl" --arm O4-memory --pipeline O4-emu -- --chain-memory-bl
    done
    ln -s "$rw/$wl" "$rewritten/$wl"
done
"$py" "$scripts/stage_warm.py" --launch-root "$original" --corpus "$original" \
    --fastdyn-reference "$PIN_QEMU" --oracle "$WORK/stock-final.json" --out "$WORK/raw-pin-warm"
"$py" "$scripts/stages.py" --root "$original" --rewritten "$rewritten" --warm-root "$WORK/raw-pin-warm" \
    --oracle "$WORK/stock-final.json" --observer "$WORK/stock-window.so" --fastdyn-reference "$PIN_QEMU" \
    --out "$WORK/freertos-pin-six" --cpu "$BENCH_CPU" --blocks 12
