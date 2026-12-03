# ARM predicate order at next-TB lookup

The Cortex-M state getter sets the existing `MVE_NO_PRED` translation flag when all three conditions hold. The existing implementation first rejects CPUs reporting MVE, then rejects nonzero VPR, then rejects LTPSIZE below four. The candidates test the two guest fields first and move the ISA query to the end. All three inputs remain live. A migrated or debugger-modified CPU can have different field values from a fresh Cortex-M4.

## Native work and correctness

At the eighth successful lookup for the same guest target, the reference executed 139 host instructions with 39 explicit memory-read operands. VPR first used 134 and 37. LTPSIZE first used 131 and 36. The reference queried two ISA registers and VPR before testing LTPSIZE. The observed M4 had LTPSIZE zero, so testing it first skips those three loads. The native calls, stores and implicit stack accesses on this path were unchanged.

For each of the three complete executables, a stopped Cortex-M4 called the actual ARM state getter with 180 combinations of the two ISA-register fields, VPR and LTPSIZE. Values included MVE present and absent, LTPSIZE 3, 4, 5 and the maximum unsigned value, and zero and nonzero VPR. All PC, flags, cflags and cs_base fields agreed with the old getter. All 540 MVE flag results also matched the original Boolean expression. Each executable completed 108 matched interrupts, reproduced 3,195 guest-register trace lines, and preserved the stacked fault state and write watchpoint. Cold and warm profile checks passed with the index on and off.

## Component throughput

Both candidates build on the complete packaged slot-prefetch variant of experiment 30. Rebuilding its original source reproduced the exact control SHA-256 `5eab3e20d0389f501ef71dba7c8e72ed83840ec10cd184bb2643c82636b30e68`. The eight-window guest replays the same 524,288 real ordered destinations four times. The two-target guest exposes repeated warm calls and returns. Each case used 16 matched blocks with reversed orders. The vCPU ran on CPU 1. Qualification required zero vCPU major faults, at most 5% runnable wait, 1% memory pressure, 20% sibling utilization and at most five percentage points of sibling spread within each block. Intervals use the paired log throughput ratios.

| Guest | Test order | First attempts | Qualified estimate, 95% interval |
|---|---|---:|---:|
| Eight mission windows | VPR first | +2.63% | +2.60% [+1.60%, +3.60%] |
| Eight mission windows | LTPSIZE first | +2.97% | +2.96% [+2.15%, +3.78%] |
| Two-target loop | VPR first | +13.76% | +13.72% [+12.37%, +15.08%] |
| Two-target loop | LTPSIZE first | +13.44% | +13.12% [+11.85%, +14.41%] |

These separate source links also changed instruction placement. Single-stepping establishes the work removed. The timings include any resulting placement effect. An end-to-end mission comparison would be needed to assign a gain to scheduler callbacks. [Timing blocks](2026-12-03-arm-predicate-blocks.csv) · [Preceding slot-prefetch study](2026-12-03-arm-early-index.md)


## Common-entry comparison

We linked the three compiled lookup-helper bodies into each of two executables, then reversed the body placement in the second. Within each executable, changing a single jump displacement at the common entry selects the predicate order. All other bytes, including the firmware index, flag calculation and TCG runtime, remain at identical addresses within each comparison. Each block uses the mean of the two placement log ratios. The six Cortex-M4 selections all matched the checked profile, debug and interrupt fixtures. Single-stepping each placement measured 141 host instructions for the common-entry control and 133 for LTPSIZE first.

| Guest and transfer workload | First attempts, 16 blocks | Qualified blocks in both placements | Qualified gain with LTPSIZE first, 95% interval |
|---|---:|---:|---:|
| Cortex-M4, eight mission windows | +1.60% | 15 | +1.73% [+0.89%, +2.57%] |
| Cortex-M4, BX, two targets | +3.21% | 14 | +3.29% [+2.34%, +4.26%] |
| Cortex-M55, eight mission windows | +1.33% | 6 | -0.24% [-1.07%, +0.59%] |
| Cortex-M55, BX, two targets | -1.40% | 5 | -0.10% [-1.72%, +1.54%] |
| Cortex-M55, MOV PC, two targets | -0.17% | 1 | — |
| Cortex-M55, MOV PC, two targets (quiet repeat) | -0.75% | 16 | -0.57% [-1.69%, +0.56%] |

On Cortex-M4 the placement-controlled replay retained a 1.73% improvement. The separate source builds measured 2.96% on that replay and 13.12% on two targets. Comparing both placements reduced the two-target estimate to 3.29%. The cost saved by testing LTPSIZE first is eight executed instructions in each measured M4 path, including three loads. [Per-block results for both candidate orders](2026-12-03-arm-predicate-layouts.csv)

Cortex-M55 provided an independent model with MVE present, LTPSIZE four and VPR zero at reset. The unmodified BX and POP guests take QEMU's exception-return-aware route on this model. Their ordinary destination leaves the TB for the main CPU loop after the translation tests the PC against the exception-return range. GDB saw just one generic helper entry for the selected target in the 20-iteration BX fixture. Replacing the test guest's indirect BX instructions with MOV to PC exercises the generic helper repeatedly. GDB reached the eighth matching lookup and measured **140 → 145 host instructions** and **37 → 39 explicit read operands** with LTPSIZE first. On this CPU the original feature test rejects immediately and the reordered path additionally reads LTPSIZE and VPR. All 180 deliberately perturbed full translation keys matched on this model as well.

Most initial M55 samples overlapped heavy host SMT sibling usage. The median sibling occupancy was 91% for the ordinary M55 test and 100% in the first MOV-to-PC comparison. One MOV-to-PC block qualified in both placements. A separately registered repeat used CPU 11 and sibling 27, with 700 ms of at most 10% sibling activity before each matched attempt. All 16 blocks qualified under the original timed-sample criteria. The interval for the M55 speed change includes zero. These data support an opt-in Cortex-M4 trial.

## Packaged option and mission

The QEMU build switch is `--enable-tcg-arm-ltpsize-first`. The default is off. Both switch settings configured successfully and reproduced the corresponding tested x86-64 executable byte for byte. The off and on SHA-256 values start with `5eab3e20` and `da006c68`. An independent wrapper test reproduced all 180 keys per model and restored the original guest state. The patch also applies to the ordered firmware-slot-prefetch source. [QEMU patch](../../scopt/patches/qemu-arm-ltpsize-first.patch) · [State verification tool](../experiments/firmware_index/check_mve_predicate.py)

Eight matched ArduCopter pairs are registered against the slot-prefetch O4 executable, with independent sealed training on the candidate, four WHOPR partitions and the same broad memory TB-chaining, helper specialization, and inlining settings. Both arms use the same firmware. The isolated candidate's 99 generated wrappers, 11 scalar MMU helpers, CPU layout and board configuration passed preflight. The primary endpoint is callback throughput at a fixed task mix, with the prespecified host and tick-retention requirements. The study design SHA-256 is `c39ab5f76c5ddb1c81b7d03dc0bb91488ecb986b145c09255ecc9c4568ea79a9`.


The candidate's independent exact-PC producer then completed all five waypoints and landed. Between mission start and landing, a read-only observer sampled realized Cortex-M4 state at randomized 4–10 ms host intervals. All **2,904** samples showed LTPSIZE zero, VPR zero and MVE absent. Of these, 2,675 sampled thread mode and 229 sampled an interrupt handler. The readings covered 20.566 of the 20.574 seconds between the mission markers. Sampling measures time spent in those states; the number of lookup executions can vary between observations. The independently validated full-capture result digest was `d209e73eb49735d720cbba6ac657f9d880bf3fc19784dfdab302db444e9a07cb`. Candidate O4 training is underway.
