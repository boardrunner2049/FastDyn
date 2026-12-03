# Sharing a data-TLB translation in a general Thumb LDM

ArduCopter’s three-word copy in `Vector3<float>::operator*(float)` improved **1.90% [1.14%, 2.66%]** in an isolated replay. The complete multiply, including its original constructor call, measured **−0.16% [−1.03%, +0.53%]**. A separate flight-navigation copy gained **1.28% [0.69%, 1.85%]**. The full Vector3 call interval spans zero. The experimental transformation edits emitted x86-64 code in place. Each comparison uses the same guest, QEMU executable, native block addresses and restore metadata. [All timed pairs and host-quality measurements](2026-12-03-adjacent-word-loads-blocks.csv)

| Cortex-M4 replay | Work per arm | Qualified pairs / attempts | Changed throughput | First attempts |
|---|---:|---:|---:|---:|
| Original 16-byte copy and reload sequence at `0x0842db88` | 2,097,152 checked calls | 16 / 42 | +1.899% [+1.135%, +2.657%] | +1.766% [+0.998%, +2.516%] |
| Original 118-byte multiply and 42-byte constructor | 786,432 checked calls | 16 / 37 | −0.163% [−1.029%, +0.534%] | −0.306% [−1.101%, +0.551%] |
| Original 40-byte copy from the navigation filter | 524,288 checked copies | 15 / 43 | +1.283% [+0.686%, +1.846%] | +1.393% [+0.748%, +2.058%] |

All three guests use the original linked instruction bytes and addresses. The complete function uses the Cortex-M4 hard-float ABI. It calls the constructor at `0x08404ec4`, then executes the copy in its original caller. Eight inputs exercise the three output lanes, including signed zero. Separate negative controls changed one expected bit in each lane and the guest rejected all three. The endpoint is checked calls per native vCPU second. The paired intervals resample complete blocks. All runs used FastDyn QEMU `b478075de2229a1d2ef2ae34c02b796b7c12051801dbf9c21f7064384d24b9c5` with immutable sealed icount replay.

## What changed inside the complete call

The native code uses the first guest address to index QEMU's primary data TLB and checks the last word against its read tag. A successful comparison proves that all the words occupy one normally mapped guest page. The hot path uses its host addend for the original scalar loads. The comparison replaces the first scalar test. For a miss, MMIO, watchpoint or page crossing, the cold path invokes the original memory helpers in guest order, including the register updates between words. Every explicit fault restore address and guest search row retains its original offset. [Page and tag proof](2026-12-03-stack-load-tlb.md)

At `0x0842db8c`, the guest loads R0, R1 and R2 from an address initially held in R2. The later two checks disappear. The warm native sequence shrank from 31 instructions to 13. Only 131 native bytes in one 1,016-byte block changed across the 276-record full-function cache. Its guest register updates and the following three word stores still execute. A separate diagnostic counted **786,432 grouped RAM visits in 786,432 full calls** after warmup.

The complete multiply and constructor execute 55 guest instructions, including three floating-point multiplies and 31 word accesses. The isolated replay saved a median of 0.64 native ns per checked call. The full comparison saved a median of 0.31 ns against a 91.83 ns median control and had larger paired variation. The last qualified pair measured −5.05% with zero measured sibling occupancy. Omitting any one pair moved the aggregate estimate between −0.28% and +0.17%. These measurements show the work removed and how little of the complete call it occupies. They do not establish a regression or a whole-mission speedup.

## Faults and profile coverage

The guest warmed a three-word SRAM read, then denied only the third word using a 32-byte MPU region. The grouped path reported the original guest PC `0x0842db8c` and faulting address `0x20005200`. R0 and R1 held the first two values, 77 and 88. R2 still held the original guest base `0x200051f8`. The destination buffer retained its previous contents because the following store instruction had not executed. A separate read watchpoint on the third word stopped at the same PC with the same registers. Native debugger breakpoints counted 64 warm RAM hits. One true MMIO access, one cross-page read and the MPU denial each took the generic route.

The steady mission capture contains 412 non-return LDM occurrences at 262 distinct guest PCs. The conservative native proof admitted 224 occurrences at 150 guest PCs, representing 3,026,901 weighted block entries and 5,594,865 potential word checks beyond the first. In the independently qualified O4 cache with multi-register return specialization, 174 of these occurrences had a completely byte-identical native body and search table under their final placement. They account for 4,907,909 of the weighted additional checks. The other 50 had changed native code or search data and require a fresh proof on the final code. A block entry is an exposure estimate for an interior instruction.

Three earlier broad-memory O4 mission profiles supplied 21,974 active callback instruction-pointer samples. Of those, 66 landed inside the admitted guest instructions and 14 inside the native windows for their later words. That count includes the actual load which the rewrite preserves. The complete call and mission samples give a narrower basis for judging this pass than the raw number of training opportunities.

## Changing the warm-path placement

A second layout lets a RAM hit fall through the first branch and uses a short jump after the last word. The original layout takes the first branch directly to the RAM code. The guest instruction still has one page test in both, and neither layout changes the length or placement of the rest of the native block. In the entire multiply both layouts used the grouped path on all 786,432 checked calls in separate diagnostic runs. Both passed the third-word fault, read watchpoint, MMIO and page-crossing checks.

| Independent three-arm comparison | Qualified triples / attempts | Original layout vs unchanged | Fallthrough vs unchanged | Fallthrough vs original layout |
|---|---:|---:|---:|---:|
| Isolated copy | 15 / 61 | +1.625% [+0.843%, +2.456%] | +1.596% [+0.534%, +2.703%] | −0.029% [−0.744%, +0.646%] |
| Complete multiply and constructor | 16 / 54 | +0.142% [−0.526%, +0.920%] | +0.206% [−0.277%, +0.759%] | +0.064% [−0.564%, +0.677%] |

Each comparison registered 18 blocks and capped attempts at eight per block. The direct layout comparisons were close to zero in both guests. Changing this branch placement did not recover a material advantage in the complete multiply.

## Navigation filter copy

The other firmware fragment is 24 original instruction bytes at `0x080b84b0` inside `NavEKF3_core::calcOutputStates()`. It copies 40 bytes through three interleaved LDM/STM pairs. The first four-word LDM and final two-word LDM share their respective RAM translations. The middle LDM retained its individual word checks because its live native registers fell outside the proof. Hardware breakpoints in a separate execution observed the warm path at both rewritten instructions. All 232 record headers and search tables matched. Each iteration checked ten result words and the two address writebacks against independent expected values. This gives a second positive local result with the intervening stores intact.

Across the three guests, removing repeated checks helped both copy fragments. The entire multiply provided no reproducible throughput gain, and the active mission samples put little time in the affected code. The general LDM emitter stays experimental pending evidence of a benefit to full-mission task throughput.
