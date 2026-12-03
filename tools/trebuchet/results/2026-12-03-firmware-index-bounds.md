# Fusing the firmware index's range and alignment checks

On the compact firmware index, replacing two membership tests with one unsigned comparison changed ordered ArduCopter lookup throughput by **−0.19% [−0.69%, +0.35%]**. The pointer-width index gained **1.00% [+0.56%, +1.45%]** in the same source crossover. Fixed-layout controls found no consistent benefit attributable to eliminating the parity branch. The experiment leaves the O4 configuration unchanged.

## What the code removes

The firmware index covers an even base and at most 16 MiB. For a guest PC, let `delta` be its unsigned distance from that base. Rotating `delta` right by one gives the halfword index for even PCs. Odd PCs move into the upper half of the integer range. Testing the rotated value against `ceil(byte_span / 2)` therefore gives both the original membership decision and the exact index to read. The prototype reused the metadata word that previously held the rounded page count. Full invalidation recovers the page count from the number of halfwords. The original byte span continues to define the last valid guest byte.

Z3 checked equivalence and allocation bounds for 32- and 64-bit address arithmetic. Live register and metadata injections exercised 1,851 boundary decisions in the compiled lookup path, including wraparound, disabled tables, partial leaves, odd lengths and the firmware size limit. Every accepted lookup produced the expected slot. Three builds also passed actual code modification, remapping and monitor/single-step checks. On both compact builds, increasing a 24-iteration loop to 88 iterations caused zero extra ordinary lookups with normal entries and 128 with deliberately unrepresentable entries.

## Source comparisons

The guest replayed 524,288 chronological lookups from eight flight windows, four passes per sample. Each executable restored a separately verified sealed cache. Estimates are geometric means of paired vCPU throughput ratios. Intervals are 95% paired bootstraps. In the second crossover, host memory pressure limited qualification to eight of 20 blocks. All 20 first attempts agreed on the direction of both regressions.

| Comparison | Qualified / planned blocks | Throughput change and 95% interval | All first attempts |
|---|---:|---:|---:|
| Rotate vs original range checks, compact slots | 17/20 | −0.19% [−0.69%, +0.35%] | +0.00% |
| Rotate vs original range checks, pointer slots | 17/20 | +1.00% [+0.56%, +1.45%] | +1.34% |
| Shift with a separate parity test vs original, compact slots | 17/20 | −1.15% [−1.95%, −0.39%] | −0.82% |
| Rotate vs shift with separate parity test, compact slots | 17/20 | +0.97% [+0.27%, +1.76%] | +0.82% |
| Rotate with firmware fallthrough hint vs original, compact slots | 8/20 | −2.22% [−2.85%, −1.63%] | −1.99% |
| Rotate with firmware fallthrough hint vs original, pointer slots | 8/20 | −2.40% [−3.18%, −1.68%] | −2.77% |
| Original membership test with fallthrough hint vs original, compact slots | 8/20 | −0.03% [−0.69%, +0.67%] | −0.58% |

## Why the reduced instruction count did not pay off

On the unhinted compact build GCC placed the firmware hit behind a taken branch. A source-level hint moved it to fallthrough and also changed register allocation and native instruction placement. That build lost 2.22%. The hint on the original membership test had little measurable effect. To isolate the parity branch, two additional experiments kept the linked layout fixed. In both next-TB helpers, a one-byte change selected SHR or ROR. On the single-test arm one length-matched architectural NOP replaced the redundant parity test and branch. Other code, targets, slot data and cold fills were identical.

| Fixed-layout change | Compact, 17/18 qualified | Pointer, 18/18 qualified |
|---|---:|---:|
| Rotate and remove parity branch vs shift and parity branch | −0.03% [−0.71%, +0.55%] | −0.63% [−1.20%, −0.13%] |
| Remove parity branch while retaining identical rotate | +0.24% [−0.57%, +1.06%] | −0.00% [−0.58%, +0.55%] |
| Change only SHR to ROR while retaining parity branch | −0.27% [−1.09%, +0.37%] | −0.63% [−1.20%, −0.12%] |

All recorded successful Thumb lookups have an even PC, so their parity branch repeatedly takes the same direction. Its removal saved little on this workload. The fixed-layout pointer trial assigns the observed cost to the change of shift encoding. The separated source-build regressions also include changes to instruction layout and register allocation; the exact microarchitectural cost of each change is unresolved. These measurements apply to ordered lookup replay. The pass was not advanced to mission timing.
