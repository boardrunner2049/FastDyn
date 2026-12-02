# Allocator-call census and heap amplification

`heap_profile` is an opt-in diagnostic profiler for allocator **entry calls** on
single-vCPU, little-endian ARM32 firmware. Profiles cover FreeRTOS, ThreadX,
Zephyr, NuttX, RT-Thread, ChibiOS, RIOT and libc. The original allocators run normally;
indirect callers reach the same entry hooks. This broadens allocation-analysis
support. Guarded UAF/OOB replacement and complete leak-root support remain
validated for the existing FreeRTOS configuration only.

The investigation began at FastDyn `443e9d5ef2b490260f1a0563a3d73eff70c1e596`,
QEMU `2e22c0b9d9c813eb10747fb5a22dde364e83374d`, on `FastSan`. The sole initial
parent-tree difference was the patched QEMU checkout against the publicly
pinned dependency. The generated QEMU `.wraplock` was left untracked. No new
QEMU interface or patch is required. The separate
[native-device dispatch fix](reviews/NativeDeviceFallback.md) is necessary for
working NuttX and RT-Thread boots.

## What is counted

```toml
[CPU.cpu0.plugins.heap_profile]
enabled = true
allocator_model = "threadx"
activity_symbols = ["_tx_thread_sleep"]
```

Settings are disabled by default. `allocator_model` selects a verified argument
profile; optional `activity_symbols` names up to eight executable functions
whose entry counts provide evidence that the workload progressed. Missing
activity symbols fail preparation. Missing allocator symbols are listed in the
manifest; their absence is not a zero-allocation or complete-coverage claim.
An executable ELF with symbols is required. Inlined allocator bodies, stripped
entry points, custom pools, other pointer widths/endianness and multicore
execution are not covered by this initial profiler.

The plugin reuses the shared allocator descriptions and adds feature-owned
entry descriptions for calloc, realloc, aligned APIs and relevant lower layers.
It emits only allocator/activity instruction-entry rules through the SDK. There
are no memory callbacks, load/store helpers, provenance tracking or translation
hooks. It creates no allocation ledger; the sanitizer's ledger remains the
authoritative source of successful allocations and lifetimes.

`run-artifacts/heap_profile/manifest.json` records the binary hash, entries,
argument registers, observation layers and missing symbols. `counts.json`
records calls, requested bytes, zero/overflow/unknown sizes, maximum request,
logarithmic size bins and the sum of page-rounded positive requests. Register
reads are width-checked; calloc multiplication uses a checked guest-size result.
Unknown-size fixed-pool calls are not included in the size denominator.

These are **attempts**, including failures and `free(NULL)`. They cannot establish
successful allocation counts, peak live objects, double frees or leaks.
`realloc` entry does not prove a new allocation. Wrapper and inner-layer rows
must not be summed: Zephyr's 16 `k_malloc` calls also produce 16 `sys_heap_alloc`
calls; NuttX's `mm_zalloc` calls reach `mm_malloc`. Lower layers can include
allocator headers in their size arguments. The projected payload field means
"if every positive request at this entry succeeded with a fresh 4 KiB slot";
it is not measured resident memory. Configured custom APIs and omitted allocator
layers require an additional reviewed profile before broader claims.

The expanded Zephyr profile also observes libc and aligned `sys_heap` calls.
RIOT separates libc wrappers, TLSF, fixed-size memarrays and MicroPython GC.
Inlining can remove an entry symbol. TLSF `realloc` may call TLSF `malloc` even
within the same reported layer, so per-API counts also must not be blindly added.
GC reclamation need not call `gc_free`; these counts are not a GC lifetime ledger.

The [expanded campaign recipes](../benchmarks/heap_profile/Campaign.md) describe
application inventory, input/console evidence, and product-mission runs. The
[expanded report](../benchmarks/heap_profile/ExpandedAnalysis.md) records 138
executed binaries, 66 verified workloads and two product families. The earlier
eight-build results below remain a pilot.

The collector is a measurement mode with allocator-hook overhead. Its measured
wall window is not a production throughput benchmark. `observed` means its
counters were collected, not that all heap activity was covered. The census
runner additionally records run errors, guest panic signatures, unverified
activity, incomplete command stimulus and missing outputs. A killed emulator
with no output is an error, not zero activity.

## Memory hypothesis and measurement

For successful requests that each fit in one enforcement granule, the current
backend consumes approximately `G * cumulative_successful_allocations` of
payload backing per epoch, plus ledger/page-state overhead. It currently does
not reclaim revoked backing. This depends on cumulative allocation count, not
only the number simultaneously live. Guest slot demand additionally includes
two inaccessible guards per allocation. Those guards consume address space,
not payload backing. Sizes above `G` add more payload granules.

Consequently, a low whole-emulator percentage for a small heap is possible
alongside large amplification of requested heap bytes. It does not establish a
low percentage for a long-running epoch with allocation churn. Epoch duration,
allocation failures, physical-backing reclamation, and peak live count must be
reported separately. This study does not change protection, placement or reuse
rules to reduce measured consumption.

See [the measured report](../benchmarks/heap_profile/README.md), raw data and
`summary.json`. The corpus contains upstream examples, shell operations and a
clearly introduced FreeRTOS queue workload. It is a multi-RTOS pilot, not a
representative production-firmware survey. Repeating one workload or sweeping
its count parameter increases measurement confidence and stress; it does not
increase independent application diversity. Static/idle examples stay visible
and do not contribute evidence about active-heap overhead.

## Reproduce

Activate `fastdyn-env` and build `ninja -C build`. Debian/Ubuntu build prerequisites
include `gcc-arm-none-eabi`, `libstdc++-arm-none-eabi-newlib`, `cmake`, `ninja-build`,
`make`, `git`, `kconfig-frontends`, `genromfs`, and `lsof`. In the environment
install `west==1.5.0`, `SCons==4.10.1`, `cxxfilt`, `pyelftools`, `psutil` and
`matplotlib`. The evaluated compiler is GCC ARM 13.2.1. Build dependencies can
be large; the repository receives source recipes, not downloaded trees or ELFs.

```sh
python benchmarks/heap_profile/build_corpus.py /tmp/heap-corpus-new
python benchmarks/heap_profile/census.py /tmp/heap-census-new \
  --binaries /tmp/heap-corpus-new/binaries.json \
  --targets freertos-led freertos threadx zephyr zephyr-zbus chibios nuttx rtthread
python benchmarks/heap_profile/scale.py /tmp/heap-scale-new \
  --kernel /tmp/heap-corpus-new/freertos --repetitions 5
```

The builder pins all upstream revisions, records actual ELF hashes and compiler
commands, and builds Zephyr's synchronization and dynamic-channel examples.
RT-Thread generates a MAC header from the build host; its contents are recorded.
Debug paths and upstream build timestamps can change ELF hashes on rebuild.
Firmware hashes identify each actual run; no bit-identical build is claimed.
The RT-Thread example reaches its shell without an SD image and reports that
missing filesystem; these results do not exercise successful SD/DMA transfers.

For command-driven operation boundaries:

```sh
python -c 'from pathlib import Path; Path("/tmp/hello.txt").write_text("hello\n" * 20)'
python benchmarks/heap_profile/census.py /tmp/nuttx-hello-new \
  --targets nuttx --binaries /tmp/heap-corpus-new/binaries.json \
  --commands /tmp/hello.txt --prompt 'nsh> ' --seconds 15
python -c 'from pathlib import Path; Path("/tmp/rtthread.txt").write_text("list_thread\nlist_device\n" * 10)'
python benchmarks/heap_profile/census.py /tmp/rtthread-shell-new \
  --targets rtthread --binaries /tmp/heap-corpus-new/binaries.json \
  --commands /tmp/rtthread.txt --prompt 'msh />' --seconds 15
```

The runner uses the public `run_config` API in fresh processes, private RAM and
serial/QMP paths, and a private monitor port. It waits for each shell prompt
before issuing the next command and records acknowledged operations and input
hashes. Ordinary census windows include boot and are stopped explicitly; they
are not completed-operation counts. Runtime manifests and reports use the
plugin artifact API. Benchmark outputs and raw evidence belong to the caller's
new output directory. `configs/heap_profile/threadx.toml` is also runnable via
`fastdyn run`; Ctrl-C ends its open observation window and writes the counters.

The scaling driver builds identical binaries for each baseline/left/right
comparison, resolves symbols afresh, and checks the exact allocation/free
history against the sanitizer ledger. It varies cumulative queue creations
(64, 640, 6,400, 32,000) and concurrently retained queues (1, 8, 64), exercises
queue send/receive/deletion and stops at a shared completion hook. Each run has
six persistent startup allocations. Diagnostic profiling and memory samples
are separate from timing repetitions. Every case uses a fresh epoch. This
experiment uses cold ordinary TCG with supercache off in all modes; it makes
no claim about warm optimized-path overhead.

Memory sampler version 2 reports QEMU's sampled kernel RSS high-water mark,
frontend PSS separately, and aggregate PSS while the actual QEMU executable is
running. It excludes the pre-exec clone, which can temporarily expose the same
Python address space twice through `/proc` and inflate a naive PSS sum. All
sampled peaks can miss the final short-lived peak. Reserved guest/host address
space and exact consumed payload/guard spans are reported separately.

```sh
python tests/integration/heap_profile/check.py /tmp/heap-profile-probe-new
python tests/integration/heap_profile/check.py /tmp/heap-profile-probe-zephyr --model zephyr
python tests/integration/heap_profile/check.py /tmp/heap-profile-probe-riot --model riot
python -m pytest -q tests/unit
python tests/integration/heap_sanitizer/check.py /tmp/heap-regression-new
fastdyn -q run -c configs/minimal.toml
```

The guest probe tests entry registers, indirect calls, original-body execution,
nested wrappers, zero requests, the 4 KiB boundary, oversized requests, calloc
overflow, realloc size decoding and `free(NULL)`. Existing heap tests cover
guard faults, warmed UAF, misuse, nonreuse and exhaustion. Source inspection
confirms the new profiler registers only entry callbacks, leaving ordinary
live-memory access instrumentation unchanged.
