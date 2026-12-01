# ArduCopter for the Courbet benchmark

Run the builder in a disposable directory with Git, the Arm GNU 13.2 toolchain
(including the Cortex-M4 hard-float C++ multilib), ArduPilot's Waf dependencies,
and pyelftools available.

```sh
python3 tools/trebuchet/firmware/arducopter/build.py /tmp/courbet-build
```

The script checks out ArduCopter 4.6.2 and its pinned ChibiOS, sets the application
optimization level to `-O0`, retains static relocations, and verifies the vector
table and RAM origin in the linked ELF. The linker reserves 256 bytes after
`.ARM.exidx` for the index entries that FirmBOLT adds when it moves code. The
builder reconstructs static PREL31 relocations from the final, sorted unwind
entries and checks every loadable segment against the linker output. It writes `arducopter-courbet-o0.elf` in
the work directory. The simulated flash for the input extends from
`0x08004000` to `0x08400000`. This ELF exceeds the physical CubeBlack's flash
capacity. The ROM range from `0x08400000` to `0x08800000` is available to the
guest optimizer. Both ranges are inside Courbet's simulated flash mapping.

The output contains debug information for binding simulator peripherals. Cache
captures and profiles must match the exact ELF, QEMU, plugin, and simulator
configuration used in that run.

## Run the AUTO mission through Trebuchet

Use the same FastDyn release build, plugin, Courbet plant, GCS mission, and
pinned host CPU set for every timing arm. The baseline is the original O0 ELF
on FastDyn with SuperCache off. Use the Courbet O0 peripheral profile prepared
for that ELF. Set the file-backed RAM and QMP paths to private locations under
the benchmark work root. Use periodic IRQ 66 at 1 ms and instruction counting
at shift 4 with host sleep and alignment disabled.

The guest optimizer uses the FirmBOLT `feature/chibios-plo` branch at
`cb2d2b992941bef826794ddfa2967e0c95922c8d`. Build its matching LLVM BOLT
backend. The cache optimizer uses FastDyn's `scopt-bolt` branch at
`f521638527ad1c70e31440ac0456271b12b96c6c`. Make both Python packages and
FastDyn available to the interpreter selected by `TREBUCHET_PYTHON`. Configure
scopt's env layout and helper-effects directories for the measured QEMU binary.
Run from a FastDyn checkout with the Courbet FMU and MAVLink mission dependencies
installed. In this example `RUN` points to a fresh directory outside Git,
`O0_CONFIG` is the uncached mission TOML, and `O0_PROFILE` is its matching
Courbet peripheral descriptor.

```sh
treb=tools/trebuchet/trebuchet.sh
"$treb" arducopter guest --config "$O0_CONFIG" --profile "$O0_PROFILE" \
    --repo "$FASTDYN_ROOT" --bolt "$FIRMBOLT_BOLT" --output "$RUN/guest"
"$treb" arducopter train --config "$RUN/guest/uncached.toml" \
    --repo "$FASTDYN_ROOT" --runtime-source "$FASTDYN_SOURCE" \
    --work "$RUN/work" --output "$RUN/train"
taskset -c "$CPUS" "$treb" arducopter bench --o0-config "$O0_CONFIG" \
    --firmware-config "$RUN/guest/uncached.toml" --training "$RUN/train" \
    --repo "$FASTDYN_ROOT" --work "$RUN/work" --output "$RUN/bench" --blocks 8
```

The guest stage runs the native whole-image O4 release pipeline and verifies the
instructions at the existing peripheral bindings. The training stage captures
ordinary translations and exact dispatch and helper-call profiles on separate
complete flights. It runs scopt O4 with the IRQ-preserving four-partition WHOPR
planner, then flies the resulting cache once. A failed stage or invalid landing
stops the run.

The benchmark rotates four arms through each block. They are plain FastDyn,
FirmBOLT O4 with SuperCache off, the same guest with an ordinary warm cache,
and the same guest with the scopt O4 cache. Every timed flight must complete
all five waypoints, exceed 10 m altitude, and land. The report records wall
time from process launch to landing, from mission start to landing, and for
simulated seconds 40 through 140. Speedup is the geometric mean of paired
baseline/candidate time ratios. The interval resamples complete blocks.
The benchmark writes the results to `bench/summary.json` and restores the
ordinary cache after the campaign.

## Firmware dispatch

FastDyn's Cortex-M QEMU sizes the live TB index when it loads the kernel.
For ELF firmware it uses the span from the first to the last file-backed
executable virtual address. For a raw kernel it uses the load address and
loaded byte count. A span of up to 16 MiB gets one slot per Thumb halfword.
Each lookup checks the translation flags and CPU context. Page and TB
invalidation retire affected entries. Addresses outside the span, oversized
images and failed allocations use the ordinary jump cache.

This applies to plain FastDyn and to Trebuchet. Set
`QEMU_TB_FIRMWARE_INDEX=off` in the launch environment to measure the old
lookup path in the same executable. After rebuilding QEMU, bind the scopt
layout and helper effects and train a cache for that executable.

Courbet's O4 qualification uses the immutable firmware option because the
mission runs the captured image with fixed executable bytes. Both cached arms
in `arducopter tasks` and `arducopter bench` inherit that qualification.
Each flight records the setting and zero live guest-code hash checks in
`restore.json`. Cache capture still records the original guest hashes.
To compare the same trained artifact with checks enabled, add
`--verify-guest-code` to `arducopter tasks` or `arducopter bench`. Supplying
it to `arducopter train` also enables checks during O4 qualification and sets
the checked policy for subsequent benchmarks. Older qualification receipts
use the checked policy. [scopt restore option](../../../scopt/docs/workflow.md#restoring-immutable-firmware)

On the indexed runtime this removed all 7,030 guest-code checks seen from
AUTO start to landing in a checked diagnostic flight. Across 18 timed flights,
the fixed-mix throughput change was +0.43% with a paired 95% interval of
−0.11% to +1.00%. [ArduCopter measurements](../../results/2026-12-01-arducopter-immutable-firmware.md)

## Per-task service throughput

The task campaign observes the existing ArduCopter scheduler and frozen cache
from a separate physical host core. Use the unstripped O0 ELF for the DWARF
layout and the scopt envlayout matching the measured QEMU SHA. The host needs
GDB, a C compiler, and Linux procfs access to its own QEMU child. Use the
same flight CPU set as the plain FastDyn control.

```sh
taskset -c "$CPUS" "$treb" arducopter tasks --o0-config "$O0_CONFIG" \
    --firmware-config "$RUN/guest/uncached.toml" --training "$RUN/train" \
    --debug "$O0_ELF" --envlayout "$ENVLAYOUT_JSON" --repo "$FASTDYN_ROOT" \
    --work "$RUN/work" --output "$RUN/tasks" --observer-cpu "$OBSERVER_CPU" --blocks 8
"$treb" arducopter task-report "$RUN/tasks" --output "$RUN/task-report"
```

Each work unit is one completed application scheduler callback during AUTO
flight. The observer reads the dispatch ID, the per-task completion stamps,
the ChibiOS current thread, the Cortex-M exception state, and the Linux vCPU
thread state. It counts completed scheduler sweeps and estimates active time
for each callback from randomized samples. Samples during other guest threads,
interrupt handlers, blocked host execution, or scheduler idle time accrue to
none of the application tasks. Linux runnable time includes host run-queue
wait, which the report measures separately using the kernel scheduler counters.

The CSV lists the median callback rate per active second for each configuration
and paired throughput changes. The fixed-mix comparison prices the plain
FastDyn callback counts at each configuration's measured time per callback.
The summary records the fraction of sweeps covered and compares two sampling
densities. The underlying firmware, emulator, and deployed cache are the same
binaries used by the flight benchmark.
