# Direct host helper calls after scopt linking

On the release QEMU, `--relax-helper-calls` increased throughput **8.17% [7.17%, 9.18%]** on a replay of ArduCopter indirect destinations. The complete Vector3 multiply and constructor changed **+0.58% [−0.16%, +1.33%]**. These estimates compare two already-near, sealed caches produced by the scopt linker. The eight-pair ArduCopter task-throughput study measures the separate cache-placement option. Full-mission throughput for this additional pass remains unmeasured. [Cache placement study](2026-12-03-near-helper-cache.md)

## What changed in the timed caches

The baseline used near placement, pooled helper calls and every lookup-state rebinding accepted by scopt. The candidate ran the same linker and added the optional final pass. This replaces a six-byte x86-64 indirect call through a pool word with a six-byte direct call to its final function. Every modified call pushes the same return address. The pool, metadata, TB entry positions, instruction boundaries and search/unwind data remain intact. Acceptance requires a trusted executable mapping and captured site, a live pool word with a proved writer when rebound, a valid function entry and a signed displacement in range. The pass skips unproved changes, private owners and out-of-range sites. It is off by default. [Pass and command-line options](../../scopt/docs/O4.md)

| Release workload | Guest work per sample | Validated restored records | Edited call sites | Accepted lookup rebindings in both arms |
|---|---|---:|---:|---:|
| Recorded indirect destinations | Four traversals of 524,288 recorded destinations | 11,934 | 23,849 | 0 |
| Vector3 multiply and constructor | 786,432 calls with checked inputs and outputs | 276 | 205 | 7 |

The ordered cache changed 11,916 generic next-TB lookup calls, 11,925 scalar memory slow-path calls and eight exception specializations. The repeated dispatch between many guest destinations directly exercises the lookup calls. Vector3 executes a full arithmetic kernel over a much smaller set of TBs. Its 205 candidates include 128 scalar memory slow-path calls, entered only when QEMU’s fast memory check transfers to the helper. Seven edits use scopt’s rebound lookup targets, including two distinct live-Thumb wrappers. A further 41 reach existing exception specializations. The emitter counted static sites. Those counts do not measure invocations or instruction cycles. The two intervals establish a gain for the ordered replay and leave the smaller Vector3 effect unresolved. [Guest and encoding controls](2026-12-03-near-helper-cache.md)

A separate byte comparison covered every published record in each fixture. Outside the listed call instructions, both input and output caches had identical public record, code, pool and search bytes. For every changed instruction it decoded the candidate, resolved the control’s actual pool word and compared both the target and the return address. On Vector3 that check included all seven rebound values. Repackaging at final FastDyn commit `666e5f7d3356e068c25dd3fa1083454c6a583ef0` reproduced the complete timed candidate cache byte for byte for both workloads. Both artifact manifests verified. Every timed guest completed its fixed-work barrier and exited successfully. On the original far-placement Vector3 capture all seven lookup rebindings applied and the additional pass made zero edits.

## Paired measurements

Each row uses a separate registered schedule of 16 balanced, randomized block orders. The primary endpoint was fixed guest work per vCPU thread CPU second between barriers. The estimates use paired log throughput ratios and two-sided 95% Student t intervals. Original first attempts and the earliest qualifying attempt per block are shown separately. vCPU and emulator I/O threads were pinned to CPUs 24 and 26. During the work interval each arm required at most 5% run-queue wait, 1% memory pressure stall time, zero major faults, at most 20% use on the two siblings and at most five percentage points difference in sibling use within the pair. The cap was six attempts per block. [All 117 measured pairs with exclusion reasons](2026-12-03-late-helper-call-blocks.csv)

| QEMU and workload | Qualified blocks | Attempts | All 16 first attempts | Qualified primary throughput |
|---|---:|---:|---:|---:|
| Release, ordered | 16/16 | 29 | +7.82% [6.76%, 8.90%] | **+8.17% [7.17%, 9.18%]** |
| Release, Vector3 | 15/16 | 36 | +0.55% [−0.10%, +1.21%] | **+0.58% [−0.16%, +1.33%]** |
| Earlier executable, ordered | 16/16 | 22 | +8.02% [6.86%, 9.19%] | +7.81% [6.54%, 9.09%] |
| Earlier executable, Vector3 | 16/16 | 30 | +0.40% [−0.78%, +1.58%] | +0.37% [−0.53%, +1.27%] |

For release Vector3, all six attempts for block 2 exceeded the sibling-load difference limit. The first also exceeded the memory-pressure limit. All twelve guest executions in that block completed. The release wall-time throughput cross-check was +7.98% [6.80%, 9.17%] for ordered and +0.66% [−0.14%, +1.47%] for Vector3. The release ELF SHA-256 was `9248ecf36fc0c99aa00f950a9afedaf40160bd83e0007a460d3c9c4e2a6672a8`. The earlier executable beginning `004104f5` lacked the grouped-read ABI required by the full O4 mission. Its measurements are an independent component replication.

Across three full FreeRTOS programs, the incremental change measured −0.89% [−2.96%, +1.22%] over near-address full O4 in 108 paired runs. [Application results, dynamic exposure and slow-run investigation](2026-12-03-freertos-public-helper-calls.md)
