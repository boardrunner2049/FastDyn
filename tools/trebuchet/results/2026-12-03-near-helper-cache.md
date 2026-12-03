# Placing the SuperCache near QEMU’s host helpers

The optional `QEMU_SC_NEAR_HELPERS=1` placement improved throughput by **15.84% [14.99%, 16.61%]** on a sealed replay of the ArduCopter mission’s lookup destinations. Both arms ran the final QEMU executable with exactly the same public record table, translated instruction bytes and exception-search data. The full five-waypoint O4 comparison is registered. A whole-mission speedup remains unmeasured.

The switch applies when creating a SuperCache on x86-64 Linux. QEMU tries one 2 MiB-aligned interval approximately 256 MiB above its own code using its existing non-replacing allocation routine. If occupied, it uses the ordinary allocator. Restoring an existing cache always uses the address in its header. At the preferred address the x86 emitter keeps helper calls in their original six-byte pooled encoding, preserving the annotations and instruction shape used by scopt. This decision occurs during translation. It adds zero instructions to generated guest lookup paths. [QEMU implementation](https://github.com/boardrunner2049/qemu/commit/09a2af872c31ba251c9cc1aa89f06feb5d294a26)

## Exact release binary

The final QEMU is `9248ecf36fc0c99aa00f950a9afedaf40160bd83e0007a460d3c9c4e2a6672a8`. It includes compact firmware-index slots, direct native-entry calculation, the dynamically exported grouped-read ABI and the placement option. Every pair below uses this same executable. The endpoint is checked throughput per active vCPU second between warmed guest barriers. Default and near captures restored independently. Across all three guests each pair had byte-identical native code, search data and record metadata, along with matching guest-visible results. Each also replayed successfully with either value of the placement switch.

| Workload | Qualified pairs | Near versus default placement |
|---|---:|---:|
| Ordered ArduCopter lookup destinations | 12/12 | +15.84% [+14.99%, +16.61%] |
| Vector3 multiply and constructor | 12/12 | -0.79% [-2.47%, +0.51%] |
| Finite FP additions | 12/12 | +1.51% [+0.08%, +2.92%] |

The ordered workload executes the same sequence of guest destinations gathered in eight mission windows. A timed run replays 524,288 destinations four times. It contains 11,934 translated records. The Vector3 workload instead executes 786,432 calls to the complete linked multiply and constructor with checked inputs and outputs; its 276 records occupy a much smaller working set. On that workload the final build’s estimate includes zero. The small positive FP result on this binary also varied across executable builds. On the earlier compatibility build, placement gained 15.36% [14.64%, 16.11%] on ordered dispatch, −0.11% [−0.72%, +0.48%] on Vector3 and −0.03% [−2.39%, +2.46%] on FP. Its missing grouped-read ABI made it unsuitable for the full O4 comparison. Both builds and their original quality data are identified separately in the measurements.

## How much comes from call encoding?

The control build reproduced the deployed parent byte for byte before any experimental source changes. It then compared four configurations of one instrument-free timed executable. The default mapping used indirect calls through constant-pool entries. The near mapping used the same bytes. A third arm changed only those six-byte calls to same-width x86 direct calls, preserving every native return address and pool word. A fourth let the ordinary QEMU backend generate its five-byte direct call and pack the remaining code naturally.

| Workload | Qualified quartets | Placement alone | Direct call at the same near address | Placement and same-width direct call together |
|---|---:|---:|---:|---:|
| Ordered ArduCopter lookup destinations | 12/12 | +15.51% [+14.83%, +16.18%] | +7.25% [+6.53%, +7.86%] | +23.89% [+23.30%, +24.44%] |
| Vector3 multiply and constructor | 12/12 | -0.64% [-1.31%, -0.00%] | +0.86% [+0.37%, +1.35%] | +0.21% [-0.64%, +0.92%] |
| Finite FP additions | 12/12 | -0.24% [-1.70%, +1.34%] | +0.26% [-1.45%, +1.93%] | +0.03% [-1.83%, +1.69%] |

A debugger observed the same first 48 dynamic helper return addresses, relative to the cache, on both six-byte near arms for each workload. It verified the real destination at helper entry and decoded the caller. The ordered replay changed 11,924 helper sites and 11,925 memory-slow-path sites. Vector3 changed 77 and 128, respectively; FP changed 135 and 46. Static site counts include slow paths whose dynamic executions may be rare. Taking the ordinary five-byte encoding reduced ordered public code from 2,100,441 to 1,802,387 bytes. Its throughput relative to the placement-matched six-byte direct build was −0.14% [−0.65%, +0.49%]. All four arms made exactly 5,977 full hash lookups in the ordered workload, 36 in Vector3 and 28 in FP, including startup. The measured dispatch gain cannot be attributed to eliminating those lookups.

## Address controls

A factorial comparison crossed near/far placement with two different patterns of the low 32 address bits, keeping every helper call pooled. The four arenas were `0x7ffff4c00000`, `0x5554f4c00000`, `0x7ffe65600000` and `0x555565600000`. All public bodies, search tables and record tables were byte-identical across all four for each guest. After workload completion, all four ordered arenas had 6 MiB resident in anonymous huge pages. Each Vector3 arena had 2 MiB resident in anonymous huge pages.

| Workload | Qualified quartets | Near vs far with low bits f4c00000 | Near vs far with low bits 65600000 |
|---|---:|---:|---:|
| Ordered ArduCopter lookup destinations | 12/12 | +15.78% [+14.68%, +16.84%] | +16.03% [+14.96%, +16.98%] |
| Vector3 multiply and constructor | 11/12 | -0.00% [-0.66%, +0.61%] | +0.11% [-0.57%, +0.78%] |

The matched-low-bit comparisons reproduce the large ordered-dispatch gain and the small Vector3 effect. On the ordered workload, placement retained its advantage at equal low address bits, with identical translated instructions and huge-page backing. The encoding comparison independently measured the benefit of direct calls at a fixed address. This experiment isolates a virtual-address placement effect. Processor-level attribution to branch prediction, caches or page walks requires additional counters. In particular, changing the call encoding was unnecessary for the 15.84% release-binary replay result.

## Why the production option preserves pooled calls

The current hot O4 ArduCopter artifact contains 10,871 broad memory-call chains, 1,864 simpler chains and 2,142 rebound lookup call sites. In the actual captured fixtures, scopt’s existing lookup-tail matcher recognized 11,916 ordered sites, 15 Vector3 sites and seven FP sites in both pooled placements. It recognized zero with the native five-byte encoding on the very same guest records. The offline state verifier independently still proved seven sites per Vector3 and FP workload across all encodings. The public writer applied seven rebindings with pooled calls and zero with natural direct calls. Generic helper decoding supported both encodings. All 19 internal edges in the published WHOPR regions use QEMU’s existing direct jump slots. This is a specific limitation of the current call-site matchers. The full O4 study retains the prior chains, helper inlining and four-partition WHOPR configuration.

The whole-training helper-site profile recorded 396,582,184 actual invocations. At the published ordinary hot artifact, 313,866,076 original calls mapped to surviving QEMU call sites, including 13,896,592 mapping to specialized lookup wrappers. Another 79,545,103 occurred at sites subsequently chained, 512,270 at 17 inlined helper sites and 2,658,735 at external FastDyn callbacks. These are input-profile counts before optimization. A separate diagnostic on the broad released O4 firmware observed 33,852,286 actual warm direct transfers from mission start to landing. The sealed public and private artifact contains 1,326,664 pooled calls to QEMU function entries. These observations explain why preserving the existing publication pipeline matters more than shrinking individual call instructions. [Whole-mission chaining measurement](2026-12-03-arducopter-memory-bl.md)

## Mission design and checks

Eight counterbalanced pairs compare the default and near placements on the same final binary, same FirmBOLT guest, five-waypoint mission and the #57 O4 option set. The comparison includes sealed immutable replay, helper specialization and inlining, four WHOPR partitions, memory-call TB chaining, both stack-return passes and grouped stack loads. Each arm must produce a separately qualified cache for its native address. Preflight validated the 24-byte grouped-read contract, 99 helper relocations, 32 lookup wrappers and 11 memory helpers. The first proposed runtime was withdrawn while both producers were waiting because it omitted that exported grouped-read marker. It flew zero missions. The amended registration retains the originally registered workload, pass set, ordering and quality gates. Both capture flights reached waypoint five and landed. The default capture mapped translated code at `0x7fff6b000000`. The near capture obtained `0x555565600000` and enabled the pooled helper encoding. Both observed QEMU at `0x555555554000` and the same native runtime signature `0x6d743528accc43d8`. These flights validate placement in ArduCopter. Per-task throughput requires the paired sealed O4 replays.

Twelve blocks were registered per component and comparison. The vCPU and I/O thread used separate physical cores. Both runnable waits had to be at most 5%, memory pressure at most 1%, major faults zero, physical-sibling activity at most 20%, and within-block sibling spread at most five percentage points. Intervals are 10,000 paired-block bootstrap resamples. The checked-in data retains every attempted arm and its order. [All component measurements](2026-12-03-near-helper-cache-blocks.csv)

Run the maintained integration check with the scopt Python environment, ARM binutils, a C compiler and the selected QEMU. It exercises creating and restoring both placements, verifies scopt’s pooled lookup sites and occupies the preferred range to test the allocator fallback. [Integration check](../experiments/firmware_index/check_near_helpers.py)
