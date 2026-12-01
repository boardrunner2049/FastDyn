# Leak detector measurements at `eeeff85`

These historical A–E measurements used the first snapshot format and the unmodified FreeRTOS queue firmware. The hardened release uses private SRAM, validates additional evidence and prepares the producer before guest execution. Its separate report includes elapsed time through the final analysis drain. [Current measurements](hardening/README.md)

The raw files are gzip-compressed JSON Lines. The commands below regenerate firmware, caches and finding snapshots. To reproduce this historical series, use FastDyn revision `eeeff85f01dbc2bd1b70f8d395272237d2bc0a7f`.

## Results

Times below are means in milliseconds. The completion interval starts at reset and ends after the final scan drains. Whole-command time includes the Python frontend, preflight, worker startup, QEMU, draining and cleanup. Standard deviations and every sample are in `summary.json` and the raw files.

| Placement / cache | Mode | Guest interval | Through final drain | Whole command | Total CPU seconds |
| --- | --- | ---: | ---: | ---: | ---: |
| left / cold | A | 5.921 | 5.921 | 978.82 | 0.8885 |
| left / cold | B | 5.029 | 5.029 | 991.52 | 0.9014 |
| left / cold | C | 5.020 | 5.306 | 1083.67 | 0.9966 |
| left / cold | D | 6.014 | 6.021 | 1106.57 | 1.0167 |
| left / cold | E | 5.068 | 6.175 | 1085.53 | 1.0051 |
| left / warm | A | 0.834 | 0.834 | 896.14 | 0.8796 |
| left / warm | B | 1.312 | 1.312 | 901.29 | 0.8930 |
| left / warm | C | 1.518 | 1.673 | 1000.27 | 0.9913 |
| left / warm | D | 2.591 | 2.597 | 1001.19 | 0.9950 |
| left / warm | E | 1.516 | 2.193 | 1017.35 | 1.0023 |
| right / cold | A | 5.798 | 5.798 | 997.29 | 0.9039 |
| right / cold | B | 4.990 | 4.990 | 1016.24 | 0.9103 |
| right / cold | C | 5.091 | 5.313 | 1076.80 | 0.9917 |
| right / cold | D | 6.166 | 6.174 | 1093.81 | 1.0088 |
| right / cold | E | 5.304 | 5.931 | 1101.34 | 1.0088 |
| right / warm | A | 0.835 | 0.835 | 897.57 | 0.8832 |
| right / warm | B | 1.310 | 1.310 | 901.31 | 0.8944 |
| right / warm | C | 1.459 | 1.653 | 1002.01 | 0.9947 |
| right / warm | D | 2.679 | 2.685 | 1014.20 | 0.9927 |
| right / warm | E | 1.443 | 2.114 | 986.48 | 0.9837 |

A uses the original allocator. B uses the guarded allocator without leak checks. C copies/transports without traversal. D analyzes synchronously. E analyzes asynchronously. C is an incomplete diagnostic, never a clean leak-check result.

Relative to B, E adds **19–23% to the cold completion interval** and **61–67% to the warm completion interval** on this small workload. In absolute terms, the warm interval grows from about **1.31 ms to 2.11–2.19 ms**. Whole-command overhead is **8–13%**, largely preparation/worker startup. The guest interval before final drain increases by about **0.13–0.20 ms in warm runs**. These costs are not zero; asynchronous analysis does not remove capture, transport or the last scan.

The asynchronous median capture pause is **19.9 µs left / 20.6 µs right**; p95 is about **33 µs**. Each execution transfers roughly **14.7–14.9 KiB across two snapshots**. The worker consumes approximately **1.36–1.47 ms of CPU after startup** for both snapshots, including validation/reporting. Two slots are occupied at peak. The real workload has only two boundaries, so it does not saturate the queue beyond those slots; the native transport test forces and measures blocking at a third boundary.

Both placements finish 64 queue operations, 70 allocations and 64 frees with six live task objects. Peak live requested bytes are 2,024 across eight objects. The arena consumes 860,160 guest bytes, reserving 16 MiB of guest and host backing; peak live payload mapping is 32 KiB. Retired backing is not reclaimed in this backend. Ledger capacity is 6 KiB. Neither benchmark nor capture scans the inaccessible remainder of the arena.

## Memory diagnostics

`memory.jsonl.gz` contains three separate sampled runs per mode. The sampler observes `/proc` and PSS/USS; these are separate from timing runs. Peaks below are sampled lower bounds, with kernel VmHWM read before process exit. Summed PSS accounts for shared pages at each sample.

| Mode | QEMU peak RSS MiB | Worker peak RSS MiB | Whole process-tree peak PSS MiB |
| --- | ---: | ---: | ---: |
| A | 30.45 | 0.00 | 115.03 |
| B | 30.90 | 0.00 | 115.74 |
| C | 30.94 | 18.64 | 127.95 |
| D | 30.94 | 18.65 | 127.96 |
| E | 30.94 | 18.65 | 127.96 |

QEMU reserves two 1 MiB snapshot buffers. Its total virtual size is approximately 3 GiB, dominated by the existing TCG code reservation, with an additional 16 MiB guarded arena and 2 MiB snapshot buffers. The Python worker reserves about 25 MiB. Snapshot bytes, allocator ledger and mapped payload amplification are reported separately. The raw `getrusage().ru_maxrss` fields can inherit the launcher high-water mark across fork/exec on this host; use the separate `/proc` diagnostics for post-exec memory comparisons.

## Cache correctness and limits

Every timing run enables `supercache_flat = true`. Cold runs use new writable files; warm runs reuse mode-private files, excluding the first priming run from warm summaries. There are 10 cold and 9 measured warm repetitions per mode and placement, plus the retained priming samples: 200 executions total. Allocation histories and completed operation counts are checked on every B–E run.

The first audit found that fresh per-run manifest identities invalidated the cache fingerprint. The generic `cache_artifacts` contract fixes this: runtime-only plans and reports stay artifacts, while configuration, firmware, binaries and generated rules remain fingerprinted. Final measurements use that fix. `supercache.jsonl.gz` verifies loaded **version-5 cache headers for all A–E modes and both placements**. The v6-specific `loaded` field is false because these are v5 files. No v6 specialized artifact was available/generated; **v6 specialization is not validated by this experiment**. Capture does not disable optimized paths or remove mapping/TLB invalidations. Warm UAF regression cases pass with the cache fix.

The earlier heap-only cold speedup must not be generalized to every cache state. Here a warm original allocator run is about 0.83 ms, while the guarded baseline is about 1.31 ms. Those are separate allocator/protection costs; B is the relevant baseline for incremental leak cost. There is no equal-total-core-budget throughput advantage claim.

## Reproduction

Host: Intel Xeon w5-3435X, Linux, 32 logical CPUs. Foreground/vCPU pinned to logical CPU 3; the worker is pinned to CPU 4. These are separate cores. The host was not otherwise isolated. Counterbalanced order uses seed 174. The foreground gets the same resources in A–E; C–E add one worker core. Total child CPU seconds include the foreground, QEMU and worker. No per-access diagnostics are enabled in timing runs.

The firmware is built with Arm GCC 13.2.1 and FreeRTOS kernel `dbf70559b27d39c1fdb68dfb9a32140b6a6777a0`. Its SHA-256 is `3f66873f09d1c7b0ee90952cedda3363bd06cbc2bac7cd62434c245f886bb553`. A baseline rebuild in the measurement checkout reproduces that hash. DWARF paths can change ELF hashes in a different checkout location. Raw headers record engine revisions, dirty state through source/binary hashes, compiler, host, inputs and source fingerprints. Per-sample configuration hashes cover the actual generated TOML. Feature manifests explicitly identify their narrower heap/leak-table configuration hash scope.

```sh
source fastdyn-env/bin/activate
bash tests/integration/heap_sanitizer/build-queue.sh /tmp/fastsan-kernel
python benchmarks/leak_sanitizer/measure.py /tmp/leak-left --blocks 10 --vcpu-core 3 --worker-core 4
python benchmarks/leak_sanitizer/measure.py /tmp/leak-right --blocks 10 --placement right --vcpu-core 3 --worker-core 4
python benchmarks/leak_sanitizer/summarize.py /tmp/leak-left/samples.jsonl /tmp/leak-right/samples.jsonl
python -m pip install psutil
python benchmarks/leak_sanitizer/memory.py /tmp/leak-left /tmp/leak-memory
```

For the separate cache diagnostic, run each already-prepared mode with the existing QEMU diagnostic flag (it is not sanitizer configuration):

```sh
mkdir -p /tmp/leak-cache-stats
for mode in A B C D E; do
  QEMU_SC_V6_STATS=/tmp/leak-cache-stats/$mode.json taskset -c 3 fastdyn -q run \
    -c /tmp/leak-left/$mode.toml -o /tmp/leak-cache-stats/run-$mode
done
```

`validation.json` records the final detection/retention results. Fourteen real-firmware integration executions cover both placements, two cache states, introduced leaks, guarded bins and explicit incomplete captures. The introduced variant abandons two 24-byte allocations at queue deletion, with a separate wrapper source; the benchmark firmware remains unchanged. Both candidates are found at both checkpoints and deduplicated into two objects, while the task objects remain reachable. Saved snapshots replay to identical candidate identities/statuses. The full unit suite passes **402 tests**, plus **34 ordinary heap regressions**, **38 prepared-bin regressions**, and the ordinary FreeRTOS minimal example. The fuzzer change passes compilation/source audit and generic subscriber tests; the leak profile rejects fuzzing and uses fresh processes for reset.
