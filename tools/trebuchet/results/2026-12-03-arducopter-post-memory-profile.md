# Where ArduCopter spends active task time in next-TB lookup

Three paired missions used the same QEMU executable and independently qualified O4 caches. In the two pairs meeting the host-quality limits in both arms, the share of active samples with lookup on the stack fell by **8.76 and 7.35 percentage points** after matching the task mix. With broad memory-call TB chaining enabled, guest returns accounted for **77.14%–77.39%** of verified lookup samples across the three flights. The independent throughput experiment measured **+9.30%**. [Eight paired throughput blocks and lookup census](2026-12-03-arducopter-memory-bl.md)

## Native execution samples

| Pair | Memory-call TB chaining | Active samples | Lookup helper itself | Lookup on stack | Translated code itself | Verified caller / lookup stack | Returns / verified caller | Host memory stall | Swap out |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Off | 8,164 | 34.92% | 3,384 (41.45%) | 34.88% | 3,357 (99.20%) | 1,666 (49.63%) | 20.96% | 505.6 MiB |
| 1 | On | 7,306 | 28.26% | 2,419 (33.11%) | 40.61% | 2,379 (98.35%) | 1,841 (77.39%) | 0.17% | 0.0 MiB |
| 2 | On | 7,193 | 28.63% | 2,358 (32.78%) | 42.37% | 2,336 (99.07%) | 1,802 (77.14%) | 0.22% | 0.7 MiB |
| 2 | Off | 7,906 | 35.19% | 3,284 (41.54%) | 33.77% | 3,257 (99.18%) | 1,606 (49.31%) | 0.01% | 0.0 MiB |
| 3 | Off | 7,861 | 35.34% | 3,294 (41.90%) | 34.60% | 3,271 (99.30%) | 1,648 (50.38%) | 0.04% | 0.0 MiB |
| 3 | On | 7,475 | 29.85% | 2,562 (34.27%) | 41.15% | 2,534 (98.91%) | 1,957 (77.23%) | 0.09% | 0.0 MiB |

A guest return here includes an LR return and a PC loaded from the guest stack. In the first control, 855 verified lookup samples ended in `BX LR` and 811 ended in other recognized return instructions. Together they accounted for 1,666 of the 3,357 verified calls. In the same control, 1,505 ended in a static call or branch, 110 in an indirect multiway transfer, and 76 in a fallthrough. This is sampled execution cost. A costly transfer can appear in more samples per execution.

## Within-pair task mix

Each row uses tasks with at least 20 observations in each flight, weighted by their average share across the two flights. Coverage is the fraction of original samples retained in each arm. Each pair constitutes one repeat.

| Pair | Tasks | Coverage off / on | Lookup on stack, off / on | Difference | Both meet throughput-study host limits |
|---:|---:|---:|---:|---:|---|
| 1 | 18 | 97.17% / 97.29% | 41.26% / 32.94% | -8.33 percentage points | No |
| 2 | 13 | 95.79% / 96.04% | 41.47% / 32.71% | -8.76 percentage points | Yes |
| 3 | 18 | 97.35% / 97.12% | 41.52% / 34.17% | -7.35 percentage points | Yes |

## Sampling and validation

Both arms use the same Cortex-M4 firmware (`650b343f…`), deployed QEMU (`5829863d…`) and five-waypoint mission. The sealed O4 caches are `2527d466…` with broad memory-call TB chaining off and `aefb3d0d…` with it on. Each accepted flight lands at waypoint five, activates all 14 WHOPR regions, performs zero live guest-code hash checks and supplies at least 2,000 active samples. The firmware, QEMU and cache digests are checked offline.

The observer interrupts the vCPU at randomized intervals of 0.39–1.20 ms between mission start and landing. It records the x86-64 instruction pointer, two stack registers and 256 stack bytes when an AP_Scheduler callback is active on the guest main thread outside an exception. The observer uses CPU 0 and the vCPU uses CPU 2 in the observed window. The three registered seeds are 97743, 137011 and 214057. Arm order is off/on, on/off and off/on.

Native instruction-pointer ranges identify self samples. QEMU ELF unwind tables identify active lookup frames and the return address in translated code. The inclusive fraction is a lower bound because truncated stacks and frames outside QEMU can hide a parent lookup. To attribute a caller, the analyzer requires a unique committed SuperCache record, a matching firmware byte hash and instruction count, the x86 indirect call followed by its tail jump, and a literal-pool target that resolves to a lookup entry in this exact executable. Guest terminal instructions are classified with scopt’s Thumb decoder.

The host columns cover mission start through landing. The separate throughput study uses an average memory stall at or below 1%, a peak ten-second value below 5%, and less than 64 MiB of swap out. The first control crossed all three limits. Two optimized launches lost their mission client to its initial-heartbeat timeout before the mission started. The first virtual board became ready 145 seconds after launch, past the original 120-second client limit. Both attempts are excluded. Extending that client timeout in the configuration changed the cache fingerprint. Sealed startup rejected the launch before the CPU executed the mission. Subsequent comparisons restore the original configuration byte for byte, retain the 120-second limit and serialize whole-flight launches to reduce concurrent paging.
