# Starting the firmware-index lookup from the live guest PC

Computing the guest PC first, prefetching its firmware-index slot and completing the translation key improved a lookup replay by **8.08% [+7.67%, +8.50%]**. The replay covered eight windows from an ArduCopter flight. The control used the direct ARM state writer, the index assertion on fill and the lookup key passed by reference. The candidate reads the actual TB pointer after calculating the compilation flags, then performs the original tag and invalidation checks. Its whole-mission throughput remains unmeasured.

## What the controls showed

The first prototype attempted to hide latency by reading the TB pointer before the two compilation-flag calls. In a fixed-layout executable, swapping that load with an equal-sized NOP changed the initial chronological replay by +0.06% [−0.80%, +0.92%]. An extra slot prefetch in the shorter interval gave −0.07% [−1.25%, +1.12%]. Starting before the full ARM state calculation creates a longer interval. The first implementation read the live PC twice on a warmed path. Giving the compiler separate operations for reading the PC and finishing the remaining fields removed that redundant read. All live flag inputs still come from the current vCPU. An active breakpoint list follows QEMU’s ordinary path.

The same-image comparison placed four complete lookup bodies in each of two QEMU executables. Each executable changed only the four displacement bytes selecting the body at a common entry. The second executable reversed the body order. With the original warm PC replay, the whole slot-prefetch candidate gained +8.10% [+7.20%, +9.00%]. One source-linked early header-prefetch implementation regressed on the tight two-target loop. It duplicated the guest-PC load and changed register allocation and code placement. Finishing the fields without rereading the PC recovered +5.61% [+4.33%, +6.91%] in the corresponding two separately linked header-prefetch builds. In a same-image comparison the header-prefetch candidate still gave −3.77% [−4.56%, −2.97%] on two targets, while the slot-prefetch candidate gained +1.77% [+0.65%, +2.90%]. The timings do not identify a hardware cache-miss or branch-miss count. [Full source, instruction-scheduling and equal-address comparisons](2026-12-03-arm-early-index-comparisons.csv)

## Eviction during lookup

A debugger stopped a real Cortex-M4 on its eighth lookup of guest PC `0x08004800` and called QEMU’s jump-cache flush between the early read and consumption. The flush cleared the index slot while the old TB’s compilation flags remained valid. The late-load control, early slot hint and early header hint with a fresh pointer read each took the real fallback exactly once and republished the TB. Both prototypes that reused an early TB pointer skipped the fallback and left the slot empty. All five returned the same executable entry because the diagnostic kept the guest mapping fixed. The general release candidate retains the original consuming load. QEMU’s MPS2-AN521 board can notify an IOMMU unmap from another CPU, so a cleared slot can matter independently of the old TB’s invalidation bit.

The checked source and layout builds reproduced the short guest’s indexed TB keys and edges. The IRQ and watchpoint fixture reproduced 3,195 register observations, 108 SysTicks, the saved-PC checksum and the original faulting instruction.

## Eight windows distributed across the flight

A separate sealed broad-O4 flight landed after all five waypoints. All 14 WHOPR regions activated and zero live guest hashes ran. Capture started at scheduler offsets 256, 1,280, 2,304, 3,328, 4,352, 5,376, 6,400 and 7,424 after mission start, within two ticks of each requested offset. The reader matched 132,212 dispatcher events to their logged guest PCs and counted 1,686,491 successful lookup events. Taking the first 65,536 lookup destinations per window yielded 524,288 entries at 5,957 distinct PCs. Their little-endian u32 stream SHA-256 was `1d22cd9357228e3c3b6b3caf448e690e48672dce23eed42c6c31626850380e48`. The Cortex-M4 guest replays the target sequence using four sweeps with one guest indirect transfer per entry. It checks an order-sensitive checksum and its stack pointer. The replay times lookup work and omits the application instructions executed between lookups. [Replay builder](../experiments/firmware_index/lookup_replay.py)

| Comparison on the eight-window replay | Qualified blocks | Fixed-layout throughput change, paired 95% interval |
|---|---:|---:|
| Compute index address before compilation flags, load pointer at consumption | 16 | +1.96% [+1.57%, +2.34%] |
| Read PC once, prefetch slot early, load pointer at consumption | 16 | **+8.08% [+7.67%, +8.50%]** |
| Read PC once, prefetch TB header early, reload pointer at consumption | 16 | +6.63% [+6.29%, +6.97%] |
| Enable only the slot prefetch in the single-PC-read candidate | 15 | **+1.38% [+0.81%, +1.94%]** |

The last comparison replaced only the prefetch instruction(s) with equal-size NOPs in both placements. Its 16 original attempts estimated +1.61% [+1.11%, +2.10%]. Most of the lookup-replay gain comes from restructuring the lookup around the early PC. Each block combined the forward and reversed layouts. Qualification required zero major faults, at most 5% vCPU runnable wait, 1% system memory pressure, 20% sibling activity and a five-point maximum sibling activity difference across arms. Each placement had at most four attempts. [Eight-window timings, including original attempts](2026-12-03-arm-early-index-flight-blocks.csv)
