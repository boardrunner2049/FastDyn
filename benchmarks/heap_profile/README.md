# Multi-RTOS allocator investigation — 2026-12-02

This is the original eight-build pilot. The [expanded census](ExpandedAnalysis.md)
contains 138 distinct firmware binaries attempted, 66 verified workloads, two
complete product missions, and explicit accounting for unverified/build-filtered
cases. The guarded memory sweep below remains the measured sanitizer comparison.

The measurements support **small absolute cost for bounded, low-allocation
epochs**, not a general low-overhead claim. Most observed requests fit in 4 KiB,
but the tail matters: RT-Thread requests up to 12,291 bytes. More importantly,
the current guarded backend retains backing after free. Cumulative successful
allocation count determines its memory demand even when peak live count stays
small.

This delivery adds entry profiling for six RTOS families and fixes native GIC
dispatch so NuttX and RT-Thread boot correctly. It does not extend guarded
allocator replacement or complete leak-root coverage beyond FreeRTOS. See
[HeapProfile.md](../../docs/HeapProfile.md) for coverage, SDK integration and
the build recipe, and [the separate generic review](../../docs/reviews/NativeDeviceFallback.md).

## Census

There are eight source-built firmware/application variants, ten workload
scenarios, and three repetitions per scenario. Counts below refer to the named
entry, **not inferred successful objects**. Wrapper layers are never summed.

| Workload | Allocation entry | Calls per run | Largest request | Interpretation |
|---|---|---:|---:|---|
| FreeRTOS LED tasks | `pvPortMalloc` | 6 | 512 B | Persistent startup objects; repeated task delays observed |
| FreeRTOS queue extension | `pvPortMalloc` | 9,766–9,862 | 512 B | Introduced queue workload; bounded host-wall observation |
| ThreadX upstream eight-thread sample | `_tx_byte_allocate` | 10 | 1,024 B | Also one block-pool allocation, whose size is not an argument |
| Zephyr synchronization sample | declared heap entries | no linked entries | — | Heap disabled; scheduler activity verified, no active-heap evidence |
| Zephyr dynamic zbus channel | `k_malloc` | 16 | 16 B | All 16 messages delivered and freed; 48 channel publications |
| ChibiOS generic Cortex-M4 demo | `chCoreAllocFromTop` | 0 | — | Static sample; context switches verified, no active-heap evidence |
| NuttX NSH boot | `mm_malloc` | 18 | 4,096 B | Shell prompt reached |
| NuttX plus 20 `hello` commands | `mm_malloc` | 98 | 4,096 B | All 20 commands acknowledged; 80 free-entry calls |
| RT-Thread shell boot | `rt_malloc` | 192 | 12,291 B | Shell reached; absent SD filesystem explicitly reported |
| RT-Thread plus 20 inspection commands | `rt_malloc` | 212 | 12,291 B | All 20 commands acknowledged; 173 free-entry calls |

For the RT-Thread boot, 178/192 requests are below 4 KiB, two equal 4 KiB,
and 12 exceed it. For NuttX boot, 16/18 are below 4 KiB and two equal it.
All known-size ThreadX and Zephyr dynamic-channel requests are below 4 KiB.
These are per-workload observations, not population estimates for firmware.
The profiler records failures only as attempts; return outcomes and live counts
remain unknown in this census. FreeRTOS's guarded runs below use the real ledger.

Wall-window counts depend on emulator execution rate and are not allocation
rates on a physical MCU. Command acknowledgements and fixed-work queue counts
provide stronger workload denominators. RT-Thread's missing SD device means
these results do not cover successful filesystem/DMA activity.

The original NuttX boot panicked because native GIC reads were intercepted as
generic fallback reads. It was repaired and rerun; its truncated count was not
treated as a successful workload. Three later Zephyr preflight attempts named
an unavailable activity symbol; they are preserved in `excluded.jsonl.gz` and
replaced by runs using the actual `zbus_chan_pub` boundary. No failed attempt
was converted into zero allocation activity.

## Guarded allocation scaling

The controlled queue workload uses the actual FreeRTOS kernel/queue API and
checks every queue's send/receive result. It is an introduced workload, not an
unmodified production application. The sweep covers 64, 640, 6,400 and 32,000
queue creations, with 1, 8 or 64 queues retained at a time. Six startup objects
remain live. Every baseline/left/right comparison uses the same ELF and
completes the same number of operations.

The table shows medians of three separate memory runs for **left placement,
one queue at a time, peak live objects = 7**. QEMU RSS is its sampled kernel
high-water mark. Whole-run memory here means simultaneous frontend + QEMU PSS
during QEMU execution, not reserved virtual space. The frontend's startup PSS
is also retained separately in the raw data. All measurements are sampled
lower bounds; the final short-lived peak can be missed.

| Successful allocations/epoch | Exact consumed payload backing | QEMU RSS baseline → guarded | QEMU increase | Frontend + QEMU PSS baseline → guarded | Whole increase |
|---:|---:|---:|---:|---:|---:|
| 70 | 0.273 MiB | 30.84 → 31.27 MiB | +0.43 MiB / **1.4%** | 113.54 → 114.23 MiB | +0.69 MiB / **0.6%** |
| 646 | 2.523 MiB | 30.96 → 33.70 MiB | +2.73 MiB / **8.8%** | 113.14 → 116.15 MiB | +3.01 MiB / **2.7%** |
| 6,406 | 25.023 MiB | 30.96 → 56.13 MiB | +25.17 MiB / **81.3%** | 113.14 → 138.56 MiB | +25.42 MiB / **22.5%** |
| 32,006 | 125.023 MiB | 30.96 → 157.66 MiB | +126.70 MiB / **409.2%** | 113.66 → 240.64 MiB | +126.98 MiB / **111.7%** |

![Resident memory versus cumulative successful allocations](results/memory.svg)

Both placements and every batch size are in `summary.json`. Increasing the
batch changes the peak live set from 7 to 14 to 70 objects, while cumulative
backing remains controlled by the number of successful allocations. The largest
case consumes about 375 MiB of guest slot space including guards; each sanitized
run reserves a 512 MiB guest/host arena. This reservation is not 512 MiB RSS.
The exact metadata and revoked-span totals are retained alongside the ledger.

The current standard 1,024-entry history limit would end a long churn run with
resource exhaustion. The sweep deliberately raises that limit and the arena
budget; it does not recycle addresses or disable revocation. Choosing shorter
safe epochs or implementing validated physical-backing reclamation can change
resident demand, while guest-address nonreuse still requires cumulative slot
space within each epoch. Neither change was used to improve these results.

Runtime is also sensitive to allocation count. In this **cold, supercache-off**
experiment the left-placement guest interval changes by approximately −3.4%,
+31.5%, +60.9% and +68.6% at the four counts above. Five timing repetitions per
mode and the min/max values are retained. The small negative result is not a
general speedup claim. Allocation/free/mapping work is included, and high churn
does not meet a negligible-runtime-overhead objective. Ordinary live accesses
still have no added sanitizer check; that structural fact does not eliminate
allocator-path cost. This study makes no new warm-supercache performance claim.

## Reproduction and evidence

`results/metadata.json` records the base revisions, native-library/QEMU hashes,
source hashes, upstream pins, compiler and host. The evaluated machine is listed
there; timing runs used CPU 3, and census runs CPU 4. Some preparation and checks
ran concurrently on other cores. Timing and memory diagnostics are separate.
No firmware, downloaded RTOS tree, build cache or console log is committed.

```sh
source fastdyn-env/bin/activate
ninja -C build
python benchmarks/heap_profile/build_corpus.py /tmp/corpus
taskset -c 4 python benchmarks/heap_profile/census.py /tmp/census \
  --binaries /tmp/corpus/binaries.json \
  --targets freertos-led freertos threadx zephyr zephyr-zbus chibios nuttx rtthread
taskset -c 3 python benchmarks/heap_profile/scale.py /tmp/scale \
  --kernel /tmp/corpus/freertos --repetitions 5
taskset -c 3 python benchmarks/heap_profile/scale.py /tmp/memory \
  --kernel /tmp/corpus/freertos --memory-only
python benchmarks/heap_profile/summarize.py benchmarks/heap_profile/results
```

The shell-command recipes are in `docs/HeapProfile.md`. The measured build
directories were `/tmp/heap-corpus`, `/tmp/heap-scale-release` and
`/tmp/heap-memory-release`; the kernel checkout was `/tmp/fastsan-kernel`.
Generated per-case configs and exact compiler commands remain below those run
directories. Portable recipes resolve addresses and paths afresh.

Raw retained data: 30 census results, 180 timing runs, 108 corrected memory runs,
12 size/count validation runs, and three explicitly excluded preflight errors.
Memory sampler v1 was rejected after it double-counted a transient pre-exec
Python address space. All reported memory values were rerun with sampler v2,
which samples the actual frontend/QEMU pair and records its members.

Validation: 435 unit tests, the allocator-entry guest ABI/arithmetic probe,
34 existing heap correctness cases including cached-access UAF, and the minimal
run all passed. NuttX and RT-Thread reach their shells and acknowledge the
command workloads after the generic dispatch fix. The profiler adds only
declared entry callbacks; no ordinary memory-access instrumentation was added.

This is useful multi-RTOS evidence and a reproducible scaling harness. It is
not yet a large, representative production-firmware corpus. The next evidence
needed is application and operation diversity—network traffic, storage, dynamic
task creation, larger buffers, and longer safe epochs—with complete allocation
outcomes where actual memory consumption is claimed. A low percentage from
static samples or a short epoch must not stand in for that evidence.
