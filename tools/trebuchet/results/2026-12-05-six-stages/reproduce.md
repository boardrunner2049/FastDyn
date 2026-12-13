# Reproduce the six Trebuchet comparisons

For the December 5 results, check out FastDyn commit
`4851a81596b1fde32023a6c447a2c994a770c3e8` before running these commands.
That checkout contains the original `--emulator-profile` guest builds.
Current Trebuchet builds use FirmBOLT `-O4-emu`. [Exact reproduction scripts](https://github.com/boardrunner2049/FastDyn/tree/4851a81596b1fde32023a6c447a2c994a770c3e8/tools/trebuchet/experiments/six_stages)

Run the commands from the FastDyn checkout containing this evaluation on an x86-64 Linux host. The scripts build the five FreeRTOS images and the Courbet ArduCopter image, train both optimizers, qualify each execution mode, and write fresh timing records. They need permission to disable ASLR, select CPU affinity and observe the vCPU process through `/proc`. The flight model also needs local UDP ports 13651–13653 and 5461. Choose a local filesystem that supports sparse 2 GiB cache files and a short work path for Unix sockets. [Measured results and estimator](../2026-12-05-six-stages.md)

## Build dependencies

Use the FastDyn development environment with Python 3.12, GCC 13, GNU Arm embedded GCC 13.2.1, newlib and the Cortex-M4 hard-float C++ multilib. Install Git, Meson, Ninja, GNU gold, glib headers, CMake 3.31 or newer, zlib, Zstandard, GDB, and the FastDyn flight/FMU build dependencies including OpenModelica. Install MAVProxy, pymavlink, pexpect, dronecan, future, `empy==3.3.4`, pyelftools, capstone, tomli-w and matplotlib in the appropriate FastDyn/firmware build environments. The stock timing arm uses Ubuntu QEMU 8.2.2 at `/usr/bin/qemu-system-arm`. FirmBOLT needs read access to the pinned repository and LLVM source. [FastDyn setup](../../../../README.md) · [Courbet build prerequisites](../../firmware/arducopter/README.md)

```bash
set -euo pipefail
export WORK=/tmp/treb-six
mkdir "$WORK"
repo=$PWD
export PATH="$repo/fastdyn-env/bin:$PATH"
py="$repo/fastdyn-env/bin/python"
"$py" -m pip install -e tools/hostsym -e tools/scopt
methods="$repo/tools/trebuchet/experiments/six_stages"
scripts="$repo/tools/trebuchet/experiments/o4_fixed_point"
pin=51ae96fed4afb2bfb05538c27c509d3d98c1c34f
git clone --no-checkout https://github.com/boardrunner2049/qemu.git "$WORK/qemu-pin"
git -C "$WORK/qemu-pin" checkout --detach "$pin"
export QEMU_SRC="$WORK/qemu-eval"
git -C "$WORK/qemu-pin" worktree add --detach "$QEMU_SRC" "$pin"
git -C "$QEMU_SRC" apply "$repo/tools/scopt/patches/qemu-memory-specialization.patch"
for src in "$WORK/qemu-pin" "$QEMU_SRC"; do
    mkdir -p "$src/build"
    (cd "$src/build" && ../configure --target-list=arm-softmmu --enable-plugins --disable-docs && ninja qemu-system-arm)
done
export PIN_QEMU="$WORK/qemu-pin/build/qemu-system-arm"
meson setup "$WORK/release-build" -Drelease=true -Ddevice_models=true \
    -Denable_phy=true -Denable_fmu=true -Denable_flight_controllers=true -Dqemu_path="$QEMU_SRC"
ninja -C "$WORK/release-build"
(cd "$WORK" && "$methods/firmbolt-build-recipe.sh")
export FIRMBOLT_SRC="$WORK/firmbolt"
mkdir "$WORK/stock-sdk"
curl -fLsS https://raw.githubusercontent.com/qemu/qemu/v8.2.2/include/qemu/qemu-plugin.h \
    -o "$WORK/stock-sdk/qemu-plugin.h"
echo "c53a2af163e80e3f4bc6c60dbdfc84003db329d757e37cd8a16a77e1d82606ff  $WORK/stock-sdk/qemu-plugin.h" | sha256sum -c -
cc -std=gnu11 -O2 -Wall -fPIC -shared -I"$WORK/stock-sdk" "$scripts/stock_window.c" -o "$WORK/stock-window.so"
```

The original guest-side FreeRTOS training also uses the development plugin at `build/libfastdyn.so` from FastDyn setup. The timed arms use the same release plugin. The FirmBOLT builder checks out `7be4aa08016479dbab3bc96687adfaab5e3eb230` and verifies LLVM `7864c0736a8a09670dfbfc513f1e9649799f2486`. This revision selects its emulator policy with `--emulator-profile`.

## Run the primary campaign

Use physical cores selected for your host. The paper used logical CPU 24 for FreeRTOS, CPUs 5–6 and observer 7 for the original flight cohort, and CPUs 12–13 and observer 14 for the rewritten cohort. The command below runs both flight cohorts sequentially. To match the paper's allocation, set the optional rewritten-cohort variables as shown.

```bash
export BENCH_CPU=24 FLIGHT_CPUS=5,6 OBSERVER_CPU=7
export REWRITTEN_FLIGHT_CPUS=12,13 REWRITTEN_OBSERVER_CPU=14
"$methods/freertos.sh"
"$methods/courbet.sh"
"$py" "$scripts/stage_report.py" --freertos "$WORK/freertos-pin-six/summary.json" \
    --flights "$WORK/arducopter/original-pin-final/summary.json" \
    --flights "$WORK/arducopter/rewritten-pin-final/summary.json" --output "$WORK/results"
"$py" "$scripts/stage_figure.py" "$WORK/results/six-comparisons.json" "$WORK/results/throughput.pdf"
```

The FreeRTOS script uses the fixture's pinned sources and generated training/final splits. It collects each split's result registers directly from distro QEMU and checks them against uncached clean-pin FastDyn. It profiles the three training inputs per workload, rewrites and checks each ELF, captures and profiles both versions separately, builds four-partition WHOPR O4 with its maximal native helper inliner, then runs the six arms on the three final inputs in 12 balanced blocks. It writes the 1,080 timing rows to `$WORK/freertos-pin-six/samples.csv`. Each timed row must return its expected register words. The clean fork also generates its own ordinary warm cache.

**Capture admission.** The measured FreeRTOS command uses `--chain-memory-bl`. The compiler binds the input to the QEMU helper contract, processor, observed modes, complete cold capture, board, device and memory map, normalized machine settings, hooks, firmware and plugin. Fresh training can yield a different rewritten ELF. Rebuilding the plugin can also change its digest. When admission rejects a new identity, use the new workload's `bundle.json`, `runtime-v2.json`, `capture/run.toml`, snapshot and actual ELF to review those inputs before adding a supported combination to `tools/scopt/scopt/memory_bl_contract.py`. Confirm the hook PCs, helper semantics, single vCPU, clock/IRQs, private RAM banks, and absence of debug/MPU history for this target. A mismatched identity can prevent full-O4 reproduction on a different host. Keep a rejected compilation out of that arm's timing. [Contract and evidence requirements](../../../scopt/docs/closed-memory-helpers.md)

Courbet builds relocation-bearing ArduCopter 4.6.2 with the pinned ChibiOS, tunes on a five-waypoint mission, and retains the fixed peripheral hook owners and compact unwind groups. It verifies the rebased guest's peripheral binding tables before flight. The clean pin runs the original, FirmBOLT-only and unoptimized warm arms. Both scopt arms keep the IRQ-safe profile, instruction counting at shift 4, and their own firmware-matched cache. Each configuration must land after reaching the final waypoint. Both three-arm cohorts run six balanced flight blocks. Per-flight observations, callback counts, time samples and cache qualification receipts are generated under `$WORK/arducopter`. The flight build accepts `ARM_LIBRARY_DIR` for cross-toolchains that require an explicit hard-float C++ library path.

If IRQ return specialization exceeds the default 600-second offline deadline, the reproduction driver checks the rejection, then repeats the normal full compilation with a 3,600-second limit for that pass and runs independent immutable-cache flight qualification. The measured retry additionally reused a verified, byte-identical native prefix to save offline work. Freshly collected profiles can differ across runs, as guest timing affects training. The final tables describe the newly qualified images, artifacts and host.
