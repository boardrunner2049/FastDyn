# Host fused multiply-add in the Cortex-M4 pipeline

QEMU's ARM single-precision fused multiply-add helper calls a generic arithmetic function with a constant operation-flags argument of zero. On the measured x86-64 host the ordinary arithmetic fast path then calls `fmaf@plt`. The resolved libm implementation consists of a function-entry marker, one `vfmadd213ss` instruction and a return. In the three optimized ArduCopter profiles, 415 of 21,974 active-task samples stopped in `float32_muladd`, 137 in the ordinary ARM wrapper and 14 in that libm routine. In the recorded whole-run helper census, 28,158,142 calls used the ordinary wrapper and 708,023 used generated wrappers. The sampled time and whole-run call counts cover different populations. [Mission profile](2026-12-03-arducopter-post-memory-profile.md)

The best fixture result came from selecting the **entire ARM helper** at load time and passing its known zero flags into QEMU's own implementation. With the final experiment patch, a Cortex-M4 guest performing normal fused arithmetic gained **2.16× [2.14×, 2.18×]** over the released emulator. Its forced-generic version gained **24.74%** on the same processor. The firmware mission results for both options are pending.

## Two independently selectable source changes

| Experiment | Build option | What the option does |
|---|---|---|
| 24 | `-DCONFIG_FASTDYN_F32_FMA=1` on `fpu/softfloat.c` | GCC emits generic and FMA implementations of `float32_muladd`. The ELF loader selects one. Existing generated helper wrappers can use the selected implementation. [QEMU patch](../../scopt/patches/qemu-f32-fma-multiversion.patch) |
| 25 | `-DCONFIG_FASTDYN_F32_FMA_ENTRY=1` on the three affected C files | The ARM helper resolves once to a full implementation accepting QEMU's original four helper arguments. The compiler folds its constant operation flags in both implementations. The TCG call pool points directly to the selected function. SuperCache binds the resolved helper address into its existing cold runtime signature. Existing generated wrappers that call the general arithmetic entry still use that entry. [QEMU patch](../../scopt/patches/qemu-f32-fma-tcg-entry.patch) |

The alternatives were built separately against the same source release for Linux x86-64 with GNU ELF indirect functions and GCC. Omit the respective definition to disable the experiment. QEMU retains its normal operand classification, guest rounding, flush, exception flag and software fallback behavior. Both builds use QEMU’s normal IEEE arithmetic configuration. The resolved hardware target in experiment 25 received all 96 ordinary TCG calls in a short guest. Forcing generic selection sent all 96 to the generic target. In both runs the actual translated x86 indirect call loaded the selected function's address directly from its TCG literal pool.

## Timing results

Each comparison uses paired geometric throughput ratios and a two-sided 95% t interval on their logarithms. Each arm ran the same Thumb guest. The guest checked the accumulator and FPSCR and issued semihosting reads around the timed region. Each loop iteration performed 32 fused operations. The source comparisons timed 38.4 million operations per arm using vCPU running time. They counterbalanced 16 blocks and allowed up to six attempts per block. Filters required at most 1% memory pressure, no vCPU major faults, at most 5% vCPU runnable delay, at most 20% sibling occupancy, and at most five percentage points of sibling-occupancy difference across the block. The separate observer ran on CPU 5. Experiments 24 and 25 used physical CPUs 3 and 1, respectively. [All timing attempts](2026-12-03-arducopter-fma-blocks.csv)

| Comparison versus release | Normal arithmetic | Forced software arithmetic |
|---|---:|---:|
| Replace only the 5-byte libm call with its exact 5-byte hardware instruction | +45.92% [+43.73%, +48.14%], 14 pairs | −0.01% [−0.91%, +0.90%], 16 pairs |
| Experiment 24, source-level automatic selection | +25.73% [+24.79%, +26.69%], 16 blocks | +2.44% [+2.00%, +2.88%], 16 blocks |
| Experiment 24, force the generic function in the same source layout | −8.69% [−9.39%, −7.99%], 16 blocks | −0.72% [−1.23%, −0.20%], 16 blocks |
| Experiment 25, helper-entry selection before binding the cache signature | 2.15× [2.13×, 2.17×], 12 blocks | +6.95% [+6.04%, +7.87%], 11 blocks |
| Experiment 25, final helper and cache binding | **2.16× [2.14×, 2.18×], 15 blocks** | **+7.25% [+6.60%, +7.91%], 16 blocks** |
| Experiment 25, force the final generic helper | +24.74% [+23.70%, +25.79%], 15 blocks | +2.41% [+1.56%, +3.26%], 16 blocks |

The final normal-arithmetic medians were 6.00, 4.83 and 2.77 ns per guest fused operation for the release, generic entry and hardware entry. All 16 first attempts gave 2.16× for the final hardware entry. One block exhausted its quality retries. The generic result measures fallback code on the FMA-capable measurement host. An older processor can have a different absolute time or relative gain.

### Why the first measurement missed the change

Writing the architectural inexact flag into FPSCR stores it in the emulated ARM register and clears the pending SoftFloat exception flags. The hardware arithmetic path reads the live SoftFloat flags. In the first exact-arithmetic guest, native breakpoints observed 96 calls to `float32_muladd`, all 96 taking the software fallback. The patched site received zero calls. The initial estimate was −0.36% [−0.88%, +0.15%].

The corrected guest executes an inexact division, 1/3, immediately after writing FPSCR. All 96 diagnostic fused operations then used the intended hardware path. Setting round-toward-zero sent all 96 through the software fallback even after priming. The fixed-layout result in the table measures the corrected guest. ArduCopter also reaches the hardware path as shown by the samples inside its resolved `fmaf`.

### Why the first portable fallback regressed

Experiment 24 changed the ordinary wrapper's tail jump from a direct jump to a jump through the procedure linkage table. A separate five-arm comparison held the caller, both callee bodies and their addresses fixed. Rewriting only the existing tail jump to point directly at the very same generic callee recovered **9.12% [+8.57%, +9.67%]** versus the indirect route. That direct generic path measured **+0.40% [−0.70%, +1.50%]** versus the release. Direct routing to the hardware clone gained **13.17% [+11.91%, +14.43%]** over its indirect route. Fourteen of 16 blocks qualified in each guest. Experiment 25 moves the selection to the original TCG helper entry and folds its zero flags. Its measured gain includes both changes.

## Consequences for TB chaining

On the earlier broad O4 cache, 283 additional off-page direct-call sources containing fused multiply-add accounted for 715,606 residual training lookups. Of these, 154 sources carrying 374,601 lookups passed the other native instruction and placement checks if a complete FMA helper contract is assumed. The remaining 129 first encountered the same native stack spill. In the software fallback, the memory-footprint checker still needs to prove a store through a pointer selected from a local array of temporary SoftFloat values. Generated helper variants also need exact argument and resolver bindings. The arithmetic experiments above leave those source TBs on their existing paths. Their reported gains measure arithmetic execution.

## Correctness and sealed replay

For each executable, the differential guest compared 7,472 operand triples under 32 FPSCR configurations and four fused instruction forms. Each case records the result bits and entire FPSCR. The inputs include signed zero, subnormals, extremes, infinities, NaNs, random bit patterns and a cancellation case that distinguishes a fused operation from a separately rounded multiply and add. Two runs, before and after priming the live inexact flag, checked **1,912,832 results per executable**. The reference, exact 5-byte change, source implementation, and forced-generic implementations agreed byte for byte. [Differential test](../experiments/softfloat_fma/differential.py) · [Timing guest](../experiments/softfloat_fma/loop.S)

The initial entry prototype exposed a cache correctness issue. A cache produced with the hardware binding and restored under forced generic binding still sent all 96 calls into the original hardware function. The reverse direction also retained the producer's function. The process executable was identical. Experiment 25 now includes the actual resolved entry address in SuperCache's startup signature. The final executable reused both matching caches, completing all 96 calls in the selected function, and rejected both mismatches before any guest FMA helper call. This check happens at cache open. [Cross-binding replay test](../experiments/softfloat_fma/check_replay.py)

The baseline independently rebuilt to `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f`. Experiment 24 is `1164f5b0031416a4014b0dc8fb5202caa7bf93f3283dc406c727ce239a7812bf`. Final experiment 25 is `86956527350e894bb3fa2237d55b6b96acca444cd44c99dde79214b08b3a95af`. The following commands run from the FastDyn checkout against locally built executables. The replay check uses the checked GCC resolver shape, GDB and an FMA-capable x86-64 host.

```sh
python3 tools/trebuchet/experiments/softfloat_fma/differential.py \
    "$release_qemu" "$multiversion_qemu" "$entry_qemu"
python3 tools/trebuchet/experiments/softfloat_fma/check_replay.py "$entry_qemu"
```

The full O4 mission comparisons keep the qualified broad memory-call TB chaining configuration, WHOPR, helper inlining and specialization. The first changed-runtime producer completed all five waypoints. The final entry runtime requires its own capture and sealed-cache qualification. The mission endpoint is per-task throughput from mission start to landing.
