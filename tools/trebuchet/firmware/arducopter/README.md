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

The guest stage uses FirmBOLT `-O4-emu` from FastDyn's pinned
`third_party/firmbolt` checkout. Initialize its submodules recursively, install
its Python dependencies and build its matching LLVM BOLT backend. To use an
external checkout, set `FIRMBOLT_SRC` and point `--bolt` at that build's
`llvm-bolt`. Make scopt from this FastDyn checkout and the FastDyn package
available to the interpreter selected by `TREBUCHET_PYTHON`. Configure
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

The guest stage runs the FirmBOLT `-O4-emu` release pipeline and verifies the
instructions at the existing peripheral bindings. The training stage captures
ordinary translations and exact dispatch and helper-call profiles on separate
complete flights. It runs scopt O4 with the IRQ-preserving four-partition WHOPR
planner, then flies the resulting cache once. A failed stage or invalid landing
stops the run.

The benchmark rotates four arms through each block. They are plain FastDyn,
FirmBOLT `-O4-emu` with SuperCache off, the same guest with an ordinary warm cache,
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

## Runtime passes and their switches

When training with `--lookup-state-reuse`, the selected QEMU executable must contain the named ARM lookup functions that scopt binds into the offline artifact. The trainer checks their presence before starting its first flight. The optimizer then authenticates the executable, captured addresses, CPU layout and helper ABI during publication. Ordinary TB-chaining and LLVM helper specialization have separate entry points.

| Pass or mode | Enable | Control used in the measurements |
|---|---|---|
| TCG helper specialization | Build QEMU with an LLVM helper catalog. O4 selects `--helper-spec` by default on that binary. For a manual producer, set `QEMU_TCG_HELPER_SPECIALIZE=on` before creating the sealed cache. | Capture, train and replay the control with `--no-helper-spec` and `QEMU_TCG_HELPER_SPECIALIZE=off`. Both arms use the same QEMU binary. |
| Direct-call TB chaining for eligible off-page Thumb `BL` | Set `QEMU_TB_DIRECT_BL=on` for capture, profiling, O4 qualification and replay. | Set `QEMU_TB_DIRECT_BL=off` throughout and build a separate cache. Off is the default. |
| Direct calls at the end of multi-instruction TBs | With `QEMU_TB_DIRECT_BL=on`, pass `--chain-multi-bl` to `arducopter train`. Scopt checks the call target and the outgoing ARM state offline. | Omit `--chain-multi-bl` and use the same QEMU, firmware and capture. |
| Relocate packed direct callers | Add `--relocate-packed-bl` to allow proven multi-instruction callers to move when their direct jump and cold reset need more space. This enables `--chain-multi-bl`. | Pass `--chain-multi-bl` alone to keep those callers at their original addresses. |
| Direct calls after a guest RAM load | With `QEMU_TB_DIRECT_BL=on`, add `--chain-ram-bl` to `arducopter train`. The compiled fast path chains on a normal RAM read. The memory helper returns to the ordinary lookup. | Omit `--chain-ram-bl` and keep the other call-chaining options fixed. |
| Direct calls after one or more guest loads or stores | With `QEMU_TB_DIRECT_BL=on`, add `--chain-memory-bl` on the reviewed Cortex-M4 QEMU and board. Both the TLB-hit path and a verified normal memory-helper return can reach the installed jump. | Omit `--chain-memory-bl` and keep the same runtime, capture and single-load setting. |
| Unconditional direct branches | On the same reviewed runtime, use `--chain-direct-b` with `QEMU_TB_DIRECT_BL=on` for verified off-page Thumb `B` and `B.W` exits. | Omit `--chain-direct-b` while retaining the same call-chaining flags. |
| Compact firmware PC index | Build QEMU with `--enable-tcg-compact-firmware-index` on a 64-bit host. This uses four-byte TB offsets and retains normal invalidation and cold lookup. Train the sealed cache on that executable. [Replay and footprint](../../results/2026-12-03-compact-firmware-index.md) |
| Firmware TB entry calculation | Build 64-bit system QEMU with `--enable-tcg-compact-firmware-index --enable-tcg-firmware-entry-bias`. At insertion QEMU verifies the descriptor-to-code geometry. Warm hits compute the executable entry from the four-byte slot; private and distant entries use the normal small jump cache. Train the sealed cache on that build. | Leave `--enable-tcg-firmware-entry-bias` unset for the original compact lookup. [Controls and ArduCopter status](../../results/2026-12-03-firmware-index-code-entry.md) |
| Empty AioContext timer notifications at instruction-count deadlines | Build QEMU with `--enable-tcg-icount-aio-deadlines` and train the sealed cache on that executable. QEMU can skip waking an I/O context whose virtual timer list is empty. [Measurements and tests](../../results/2026-12-03-icount-aio-deadlines.md) | Use the default build or `--disable-tcg-icount-aio-deadlines`. |
| Discover expired timers on the single-I/O-context icount runtime | Build QEMU with `--enable-tcg-icount-aio-scan`. This enables empty-list filtering and specializes the deadline scan when the registered virtual lists fit. [Option and measurements](../../results/2026-12-03-icount-deadline-scan.md) | Disable the scan and enable `--enable-tcg-icount-aio-deadlines` to compare against filtering alone. |
| Instruction-counted sealed pre-JIT | Prepare the full coverage cache, use `arducopter train --sealed-icount` to compose it with hot O4 code, and set `QEMU_SC_SEALED=icount` for replay. | Leave `QEMU_SC_SEALED` unset and replay the matched hot O4 cache. The exact-PC producer settings for this control are described below. |
| WHOPR firmware regions (`firmware-inline`) | The scopt `-O4 --o4-runtime irq` pipeline builds four partitions. Leave `QEMU_SC_V7_EXPERIMENT` unset for ordinary region entry. | Set `QEMU_SC_V7_EXPERIMENT=no-regions` when replaying the same optimized cache to isolate region entry. |
| SuperCache placement near host helpers | Set `QEMU_SC_NEAR_HELPERS=1` when producing a fresh cache on x86-64 Linux. QEMU keeps the helper-call encoding used by scopt and falls back to ordinary placement if the preferred address is occupied. | Create a separate cache with the option unset. Restoring an existing cache always retains its recorded address. [ArduCopter placement measurements](../../results/2026-12-03-near-helper-cache.md) |
| Immutable firmware restore | Set `QEMU_SC_IMMUTABLE_FIRMWARE=1` for a qualified fixed-ROM image to skip live guest-byte hashing. | Both optimized arms in this study use immutable restore. |

The direct-call pass and sealed replay can be enabled independently. With sealed replay enabled, a missing translation key stops the run. The direct-call pass installs a jump only after validating the destination and uses the complete destination entry on subsequent calls.

## Qualify sealed icount with scopt O4

The per-task comparison used scopt compiler revision `faca869d6ed7087de66671b021fed3e4cb48f9e5`. The producer, QEMU and FastDyn plugin must match the cache being staged. [Compiler source](https://github.com/boardrunner2049/FastDyn/tree/faca869d6ed7087de66671b021fed3e4cb48f9e5/tools/scopt)

`arducopter train --sealed-icount` uses a verified immutable firmware image,
`-O4 --o4-runtime irq` and four WHOPR partitions in `firmware-inline`. The
runtime option is `QEMU_SC_SEALED=icount`. A missing guest PC or execution
context stops the sealed replay. IRQ polls, instruction deadlines and precise
state recovery remain active. This contract requires a matching sealed-capable
QEMU, its scopt envlayout and helper effects, and the producer's original
plugin, FMU, ELF and machine settings.

Start with the cached mission TOML for the FirmBOLT firmware. Set
`[Machine].supercache` to an absolute path in a new private producer directory,
with `supercache_flat = false`. Use the same RAM backing paths, work root,
port environment and native options throughout. For example, when enabling
direct-call TB chaining, export `QEMU_TB_DIRECT_BL=on` before capture and
keep it set during qualification and replay.

The following produces a coverage certificate from the Courbet mission.
Set `PRODUCER` to the directory holding its TOML and `ELF` and `QEMU` to
the same executables named there. The example expects the producer cache at
`$PRODUCER/warm.sc`. The live application context `10:800400` is specific
to this Cortex-M4 mission and image. The verifier checks the executable
ranges, the observed additional context pages and the captured records.

```sh
treb=tools/trebuchet/trebuchet.sh
RANGES=$(python3 -c 'import sys; from pathlib import Path; from scopt.formats.sealed_firmware import executable_ranges,range_argument; print(range_argument(executable_ranges(Path(sys.argv[1]))))' "$ELF")
QEMU_SCOPT_SEALED_RANGES="$RANGES" QEMU_SCOPT_SEALED_TRACE="$PRODUCER/coverage.trace" \
    QEMU_SCOPT_SEALED_CONTEXT=10:800400 QEMU_SCOPT_SEALED_THUMB_IT=1 \
    QEMU_SCOPT_SEALED_CONTEXT_PAGES=1 "$treb" arducopter mission \
    --config "$PRODUCER/machine.toml" --repo "$FASTDYN_ROOT" \
    --work "$PRODUCER/work" --output "$PRODUCER/capture"
python3 tools/scopt/scripts/verify_sealed_firmware.py --elf "$ELF" --qemu "$QEMU" \
    --cache "$PRODUCER/warm.sc" --trace "$PRODUCER/coverage.trace" \
    --out "$PRODUCER/coverage.json"
```

Supply these files to a fresh training directory. The default fingerprint
sidecar is `<producer-cache>.fastdyn.json`. Use `--producer-sidecar` to
supply a saved copy. `--config` accepts the producer TOML directly or its
uncached equivalent. FastDyn checks the staged fingerprint before each
flight.

```sh
"$treb" arducopter train --sealed-icount --config "$PRODUCER/machine.toml" \
    --repo "$FASTDYN_ROOT" --runtime-source "$FASTDYN_SOURCE" \
    --work "$PRODUCER/work" --output "$RUN/sealed-train" \
    --producer-config "$PRODUCER/machine.toml" --producer-cache "$PRODUCER/warm.sc" \
    --producer-coverage "$PRODUCER/coverage.json" --producer-trace "$PRODUCER/coverage.trace"
```

The cold and warm captures reserve the producer's native address range. The
runner removes the reservation and verifies the association of every captured
translation with its native bytes before collecting edge and helper profiles.
It publishes the hot O4 artifact, reinstates the verified coverage and flies
the composed cache through waypoint 5 and landing with strict sealed icount.
The printed `sealed/` directory contains `cache.sc`, its staging fingerprint
and `qualification.json`. The receipt binds the composed bytes to the
producer certificate, the O4 artifact and the runtime evidence. The adjacent
`ordinary.sc` holds the exact-PC hot control. The runner restores that
control to `active.sc` on exit. To replay the sealed output, stage its
`cache.sc` and `cache.sc.fastdyn.json` at the corresponding `active.sc`
paths and run `arducopter mission` against the generated `warm.toml` with
`QEMU_SC_SEALED=icount QEMU_SC_IMMUTABLE_FIRMWARE=1`.

### Reproduce individual pass timings

Each flight's `result.json` records the pilot's GPS and EKF readiness outcome before AUTO as `preflight_readiness` (`ready`, `timeout` or `unreported`). The pilot can finish the mission after a readiness timeout. Retain those flights in the planned comparison and report whether task throughput changes when both paired flights reached readiness before AUTO. The same field can be reconstructed from an archived `mission.log` with `arducopter_mission.preflight_readiness`.

`arducopter task-sample` times one complete AUTO mission between mission start and confirmed landing with the same callback observer as `arducopter tasks`. Its `plain` mode takes an uncached O0 TOML. The `open` and `sealed` modes take a completed O4 training directory. Open exact-PC replay also takes the producer’s coverage and trace. Both optimized modes stage a sparse copy under the original training lock, restore immutable firmware, and then restore the ordinary training cache. A separate `--diagnostic` flight writes region and restore counters. The normal timed command disables V7 counters.

For the five-arm comparison, prepare two training outputs with the combined QEMU and plugin using the sealed-icount training instructions above. Set `TRAIN_OFF` and `TRAIN_ON` to those outputs and `PRODUCER_OFF` and `PRODUCER_ON` to the matching producer directories. Set `WORK_OFF` and `WORK_ON` to the original plugin work directories. The O0 TOML in `O0_CONFIG` must use the same QEMU, plugin, mission and shift-4 clock as the two optimized guests. Use the original `O0_ELF`, matching `ENVLAYOUT_JSON`, and `FASTDYN_ROOT` from the task-measurement command above. Set `OUTPUT` to a new results directory. Supply the same port exports used when producing each cache in `PORTS_OFF` and `PORTS_ON`. An empty shell file uses the environment’s existing ports.

The following Bash loop runs two open-mode diagnostics and the 25 timed flights. Each arm visits each of the five positions once. The sealed training qualifications contain the corresponding sealed diagnostics.

```bash
mkdir -p "$OUTPUT"
common=(--repo "$FASTDYN_ROOT" --debug "$O0_ELF" --envlayout "$ENVLAYOUT_JSON" --observer-cpu "$OBSERVER_CPU")
sample() (
    label=$1
    destination=$2
    shift 2
    direct=off
    training=$TRAIN_OFF producer=$PRODUCER_OFF work=$WORK_OFF ports=$PORTS_OFF
    case $label in
        *-on) direct=on; training=$TRAIN_ON; producer=$PRODUCER_ON; work=$WORK_ON; ports=$PORTS_ON ;;
    esac
    source "$ports"
    case $label in
        plain)    options=(--mode plain --config "$O0_CONFIG") ;;
        open-*)   options=(--mode open --training "$training" --coverage "$producer/coverage.json" --trace "$producer/coverage.trace") ;;
        sealed-*) options=(--mode sealed --training "$training") ;;
    esac
    taskset -c "$CPUS" "$treb" arducopter task-sample "${common[@]}" "${options[@]}" \
        --work "$work" --direct-bl "$direct" --output "$destination" "$@"
)
for arm in open-off open-on; do sample "$arm" "$OUTPUT/diag-$arm" --diagnostic || exit 1; done
order=("open-off open-on plain sealed-off sealed-on" "open-on sealed-off open-off sealed-on plain"
       "sealed-off sealed-on open-on plain open-off" "sealed-on plain sealed-off open-off open-on"
       "plain open-off sealed-on open-on sealed-off")
for i in "${!order[@]}"; do
    block=$(printf '%02d' "$((i + 1))")
    for arm in ${order[i]}; do
        sample "$arm" "$OUTPUT/block-$block-$arm" --step-ns "$((3500 * (1 + i % 2)))" \
            --seed "$((9341 + 101 * i))" || exit 1
    done
done
"$treb" arducopter pass-report --campaign "$OUTPUT" --expect-blocks 5 --factorial \
    --comparison open-off,open-on --comparison sealed-off,sealed-on \
    --comparison open-off,sealed-off --comparison open-on,sealed-on \
    --comparison open-off,sealed-on --comparison plain,open-off \
    --comparison plain,sealed-on --prefix "$OUTPUT/throughput"
```

The report includes per-task invocation counts, callbacks per active host second, active nanoseconds per call, fixed-mix throughput, and paired 95% t intervals and block ratios. Factorial estimates use the same tasks and the ordinary direct-call-off invocation mix in each block. For a PC-relative direct-call pair, use `--mode open` with its ordinary O4 training output and omit the exact-PC coverage and trace arguments. [Per-flight measurement](../../runner/arducopter_task_sample.py) · [Pass report](../../runner/arducopter_pass_report.py)
