# Debugging the ArduCopter task-throughput regression

The eight-block production comparison measured 3.19% lower throughput than plain FastDyn on the five-waypoint Courbet mission. Percentages below use completed callbacks per active host second. Brackets give paired 95% bootstrap intervals. [Production comparison](2026-11-30-arducopter-optimizer-fixes.md)

Redirecting retained calls to optimized copies changed fixed-mix throughput by -1.53% [-2.05%, -1.01%]. Those calls changed which guest PCs shared QEMU jump-cache slots, increasing slow dispatches in both dominant callbacks. Enlarging the jump cache improved both guest images. In the repeated-block analysis it changed the FirmBOLT/plain ratio by -0.63% [-3.13%, +1.42%]. That experiment identifies a dispatch cost without assigning the complete performance gap to conflicts. In the separate scopt experiment, enabling regions in the same artifact changed throughput by +0.55% [-1.53%, +2.69%].

## Selecting the optimized copies

The original O0 guest and the ChibiOS preprocessing output have byte-identical loadable segments. A separate native FirmBOLT build disabled only retained-call redirection. Its data and emitted code were byte-identical to the release. The audit verified every difference in the original flash segment against its Thumb call relocation. Exactly 18,951 direct calls selected the original function or its optimized copy. Four AB/BA pairs on production FastDyn measured the effect of that selection.

| Comparison | AHRS | Flight mode | Fixed task mix |
|---|---:|---:|---:|
| Retained calls redirected to optimized bodies vs. the original entries | -2.96% [-3.36%, -2.55%] | -3.23% [-3.97%, -2.65%] | -1.53% [-2.05%, -1.01%] |

Switching those targets back reduced slow lookups from 1,261 to 1,173 per AHRS update and from 891 to 819 per flight-mode update. The diagnostic used 6,500 complete sweeps on the route-disabled control. Plain FastDyn measured 1,148 and 811, respectively.

## Guest dispatch cost

FastDyn’s QEMU hashes each guest PC into a 4,096-entry direct-mapped translation-block jump cache. When another PC occupies the required slot, the lookup falls through to guest address translation and the global TB hash table. The counters distinguish PC conflicts, translation-key mismatches, empty slots and new translations. The table gives events per completed callback, averaged over two diagnostic flights per firmware image. Each flight sampled 6,500 complete scheduler sweeps after the AUTO start marker. The counters excluded interrupts and other guest threads.

| Callback and guest | All TB lookups | Slow lookups | Slot occupied by another PC | Slow lookups finding no TB |
|---|---:|---:|---:|---:|
| AHRS, plain | 4,611 | 1,148 | 1,147 | 0.28 |
| AHRS, FirmBOLT | 4,613 | 1,261 | 1,260 | 0.33 |
| Flight mode, plain | 3,139 | 811 | 810 | 0.70 |
| Flight mode, FirmBOLT | 3,099 | 891 | 890 | 0.75 |

## Changing the lookup cache

Two FastDyn diagnostic executables used the same QEMU source and compiler. The `helper_lookup_tb_ptr` and `tb_htable_lookup` machine-code bytes in the 4,096-slot timing build matched production. The single configuration change between timing builds was `TB_JMP_CACHE_BITS`, from 12 to 16. QEMU uses half those bits for the within-page index, so both capacity and indexing change. Timed flights ran without lookup counters.

| Comparison | AHRS | Flight mode | Fixed task mix |
|---|---:|---:|---:|
| FirmBOLT vs. plain, 4,096 slots | -4.16% [-5.08%, -3.22%] | -4.52% [-5.19%, -3.47%] | -2.77% [-3.70%, -1.70%] |
| FirmBOLT vs. plain, 65,536 slots | -7.36% [-13.28%, -2.37%] | -6.45% [-10.40%, -2.76%] | -7.18% [-12.04%, -2.85%] |
| Larger cache vs. ordinary, plain guest | +17.98% [+17.26%, +19.24%] | +17.86% [+17.34%, +18.50%] | +19.09% [+18.02%, +20.73%] |
| Larger cache vs. ordinary, FirmBOLT guest | +14.04% [+7.00%, +19.53%] | +15.46% [+9.96%, +20.29%] | +13.68% [+7.70%, +18.81%] |
| Change in FirmBOLT/plain throughput ratio | -3.34% [-10.29%, +1.76%] | -2.03% [-7.28%, +2.35%] | -4.54% [-10.70%, +0.46%] |

| Counting build | Callback | Slow lookups per callback | Mean hit time (ns) | Mean slow lookup time (ns) |
|---|---|---:|---:|---:|
| 4,096 slots, plain | AHRS | 1,150 | 32.0 | 137.1 |
| 4,096 slots, plain | Flight mode | 812 | 28.9 | 136.9 |
| 4,096 slots, FirmBOLT | AHRS | 1,265 | 31.6 | 136.6 |
| 4,096 slots, FirmBOLT | Flight mode | 893 | 29.3 | 134.4 |
| 65,536 slots, plain | AHRS | 101 | 38.1 | 199.8 |
| 65,536 slots, plain | Flight mode | 89 | 35.4 | 190.4 |
| 65,536 slots, FirmBOLT | AHRS | 125 | 38.3 | 199.2 |
| 65,536 slots, FirmBOLT | Flight mode | 92 | 36.6 | 201.9 |

The first 65,536-slot FirmBOLT flight retained 96.03% of observed scheduler ticks and spent 0.87% of wall time waiting on the Linux run queue. The primary estimates above include it. I repeated its entire four-arm block in the original order and at the original sampling density. Substituting that independent repeat gave +18.03% [+17.54%, +18.52%] for enlarging the cache on the plain guest and +17.29% [+14.36%, +19.74%] for the FirmBOLT guest. At the larger size, FirmBOLT versus plain was -3.71% [-6.42%, -1.81%]. The change in their ratio was -0.63% [-3.13%, +1.42%]. All four repeat flights landed.

At the plain guest’s sampled hit and slow-path costs, the estimated penalty from FirmBOLT’s additional misses was approximately 12.0 µs per AHRS update and 8.8 µs per flight-mode update. For scale, the earlier eight-block uncached comparison recorded mean increases of 18.15 and 12.30 µs per update. These are separately instrumented flights. The calculation holds per-lookup cost fixed and does not decompose the production slowdown exactly.

The diagnostic builds sampled one in 256 lookups using `CLOCK_MONOTONIC_RAW`. These time estimates include timing-probe overhead. The separate uninstrumented comparison measures the application effect.

## Changing only FirmBOLT placement

An independent rebuild at the original base reproduced every loadable ELF segment byte for byte. At each alternative base the audit matched all 384,534 emitted instruction origins across 13,055 functions. Within the emitted functions, the only differing instruction encodings were 5,233 direct control transfers. Each decoded to the same logical target. All three placements are page-aligned and preserve the peripheral bindings.

| Comparison | AHRS | Flight mode | Fixed task mix |
|---|---:|---:|---:|
| Original O4 at 0x08400000 vs. plain | -4.25% [-4.56%, -3.83%] | -4.81% [-5.48%, -4.15%] | -3.96% [-4.69%, -3.27%] |
| O4 shifted 4 KiB vs. original O4 | +0.20% [-0.43%, +0.83%] | -0.33% [-0.90%, +0.21%] | +0.31% [-0.49%, +1.11%] |
| O4 shifted 32 KiB vs. original O4 | -0.46% [-1.00%, -0.10%] | -0.31% [-0.81%, +0.40%] | -0.02% [-0.99%, +1.42%] |

| Placement | AHRS PC conflicts per callback | Flight-mode PC conflicts per callback |
|---|---:|---:|
| Original | 1,260 | 890 |
| +4 KiB | 1,227 | 885 |
| +32 KiB | 1,266 | 872 |

## Isolating scopt

All arms used the same final FirmBOLT guest and training snapshot. The last two arms used the byte-identical scopt file, changing only the runtime `no-regions` switch. The helper-only and full artifacts have identical public host instruction bytes, addresses, sizes and chaining slots in all 52,911 records. Relative to the ordinary warm cache, 12 public TBs changed code and position.

| Comparison | AHRS | Flight mode | Fixed task mix |
|---|---:|---:|---:|
| Helper-only vs. ordinary warm | -0.25% [-2.72%, +2.06%] | -0.06% [-2.03%, +1.91%] | -0.07% [-1.85%, +1.89%] |
| Full file, regions off vs. helper-only | -0.93% [-2.98%, +0.42%] | -0.73% [-2.18%, +0.27%] | -0.83% [-3.30%, +0.72%] |
| Same full file, regions on vs. off | +0.66% [-1.02%, +2.37%] | +0.88% [-0.54%, +2.32%] | +0.55% [-1.53%, +2.69%] |
| Full scopt vs. ordinary warm | -0.53% [-1.98%, +1.30%] | +0.09% [-1.02%, +1.66%] | -0.36% [-1.22%, +1.19%] |

| Mission start to landing | Region entries | Guest-code hash checks | New region activations | Mapping invalidations |
|---|---:|---:|---:|---:|
| Regions on | 448,517 | 455,670 | 1 | 0 |
| Regions off | 0 | 7,708 | 0 | 0 |

An external observer also sampled the live region-entry and hash counters alongside the scheduler task. Over 8,228 ticks it attributed 12.17 region entries to AHRS and 1.38 to flight mode per sweep. Transitions between task states accounted for 11.12 unassigned entries per sweep. Even assigning every region entry in the mission to these two callbacks would give about 54.5 entries per pair of updates. The separate uncached diagnostic counted about 7,710 TB lookups per pair. Region entries and TB lookups are distinct events. This comparison describes their frequency.

On the safe restore path, `lookup_entry` verifies the public record’s guest bytes before `sc7_try_region` returns a previously prepared private entry. The runtime registers the entry in the host-PC search tree. The same-file switch measures the net effect of region entry costs and the work saved by running regions. Hashing alone was not timed.

## Measurement details

The three four-arm experiments and the two-arm retained-call experiment each ran four balanced blocks with two observer sampling densities. All 56 primary timed simulations completed the five-waypoint mission and landed. Flights were serialized on physical cores 8–11 with the active-task observer on core 12. The earlier production study used cores 2–5 and 6. Within each block, all arms were charged the same callback counts. The scopt experiment used ordinary warm counts. The cache-size and placement experiments used plain FastDyn counts. The retained-call comparison used counts from the firmware with redirection disabled. The interaction measures the paired change in the FirmBOLT/plain throughput ratio. Intervals resample complete paired blocks 10,000 times. Four blocks give limited precision. [Per-task timing procedure](../firmware/arducopter/README.md#per-task-service-throughput)

The deployed firmware SHA-256 was `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`. The production scopt artifact was `sha256:49dcb60ebaedd8ae3df1bd537b81cf6c3fe54a3b5518bb5022eb6cdb7f860ccf`. The native FirmBOLT build comparison used `--firmbolt-rebind-retained-calls=true` or false. The diagnostic QEMU source was `aacca05f691231799c5c2dddae8e17b9b009b8e8`. The counters were placed in `accel/tcg/cpu-exec.c` at the jump-cache hit and the fallthrough to `tb_htable_lookup`. The enlarged jump cache and alternate firmware placements were local diagnostic builds. [Paired block measurements](2026-11-30-arducopter-dispatch-debug.csv)
