# Inlining live QEMU compilation flags during next-TB lookup

The released lookup reads the vCPU’s current compilation flags through a C call. This trial inlined that function into the two generated-code lookup helpers while keeping the debugger, one-instruction TB and logging policies live. The baseline already included the firmware PC assertion on fill, the by-reference lookup key and the precomputed exact-PC mask. All percentages below are changes in checked guest operations per vCPU running second. [Baseline mask study](2026-12-03-lookup-cflags-mask.md)

## Packaged source comparison

The option is `CONFIG_TCG_INLINE_LIVE_CFLAGS=1`. Its shared header supplies the same calculation to the existing out-of-line function. Other TCG callers retain their existing function interface. The experiment remains off by default. Apply the patch after the mask study’s patches. [QEMU source patch](../../scopt/patches/qemu-lookup-live-cflags.patch)

| Guest | Sealed icount, option on vs off | Ordinary TCG without SuperCache, option on vs off |
|---|---:|---:|
| Two alternating destinations | +6.07% [+4.48%, +7.69%] | +7.29% [+5.88%, +8.71%] |
| 16 targets, 32 bytes apart | −2.33% [−4.50%, −0.11%] | −0.82% [−1.46%, −0.18%] |
| 128 targets, 64 bytes apart | +3.11% [+2.61%, +3.62%] | +4.50% [+3.44%, +5.58%] |
| 128 targets, 1,024 bytes apart | +3.19% [+2.29%, +4.09%] | +4.44% [+3.04%, +5.85%] |

Each of 16 paired blocks ran four million guest iterations per arm and layout. Tests pinned QEMU and the sampler to the same physical core and used the vCPU’s running time between guest markers. Every sealed arm used an independently produced and restored cache. The run repeated a complete block if host memory pressure exceeded 1%, peak ten-second pressure reached 5%, or swap-out reached 16 MiB. The original source-only prototype and the packaged option ran in independent series. Both reproduced the 16-target slowdown. The packaged source comparison accepted all 16 blocks on their first attempt. [Checked guest and driver](../experiments/firmware_index/compare.py)

## What caused the 16-target regression

The loop visits the same guest targets and calculates the same flags in both configurations. A fixed-layout test kept the entire generic lookup and data placement identical. It steered one jump to either the original C function or the compiler’s caller-specific flag instructions. Reversing the physical positions of those two diagnostic bodies yielded −2.15% [−3.26%, −1.03%] and −2.04% [−2.44%, −1.64%] on the sealed 16-target guest.

A second test used the exact same native entry address for three implementations. The reference called QEMU’s ordinary function. One alternative copied the release calculation into place and routed its exits back into the lookup. The other used the instructions GCC generated when integrating the calculation into the lookup. The two emit different conditional-branch arrangements and make different use of caller registers. We also changed just the call and return into direct jumps while holding the release calculation and its instruction addresses fixed.

| Sealed guest | Release calculation at the common entry | GCC’s integrated calculation at that entry | Change just the call/return pair to jumps |
|---|---:|---:|---:|
| Two alternating destinations | +5.84% [+4.91%, +6.77%] | +14.92% [+14.01%, +15.83%] | +1.06% [−0.07%, +2.21%] |
| 16 targets, 32 bytes apart | +0.11% [−0.44%, +0.66%] | −1.20% [−1.68%, −0.71%] | +0.88% [+0.40%, +1.36%] |
| 16 targets, 64 bytes apart | +0.14% [−0.63%, +0.92%] | −1.14% [−1.96%, −0.31%] | +0.58% [+0.16%, +1.00%] |
| 16 targets, 1,024 bytes apart | −0.47% [−1.11%, +0.17%] | −1.29% [−1.94%, −0.64%] | +0.32% [−0.44%, +1.08%] |
| 128 targets, 32 bytes apart | +3.58% [+2.43%, +4.74%] | +9.54% [+8.25%, +10.85%] | +0.55% [−0.46%, +1.56%] |
| 128 targets, 64 bytes apart | +2.74% [+1.87%, +3.62%] | +9.05% [+7.16%, +10.97%] | −0.63% [−1.93%, +0.68%] |
| 128 targets, 1,024 bytes apart | +2.90% [+1.82%, +3.99%] | +8.70% [+7.69%, +9.72%] | −0.28% [−1.08%, +0.53%] |

The loss follows GCC’s integrated instruction sequence on all three 16-target sealed guests, including when the helper entry and the surrounding executable stay fixed. The release calculation at that same entry was indistinguishable from the external call in all three. Changing only the nested call/return pair to jumps improved the 16-target, 32-byte guest. This isolates the loss to executing the integrated host sequence in this workload. The results distinguish the number of targets from their spacing at the tested sizes. They do not isolate a particular processor predictor or cache event.

We also tried branchless composition of the three policy masks, a separate cold single-step path, and one combined branch for the exceptional modes. All three retained negative point estimates on the sealed 16-target guest. In particular, the combined branch gained 8.55% on the two-target guest and lost 5.79% on the 16-target guest. The current full-mission comparison therefore retains the preceding mask optimization.

## Correctness and reproducibility

Native breakpoints exercised 80 combinations of live single-step flags, one-instruction TB mode, the no-chaining log bit and base compilation flags. The host debugger restored the original state after checking the result at the next instruction. Both packaged configurations passed all 80 cases and the guest completed. Separate real QEMU launches used all four combinations of `one-insn-per-tb` and `-d nochain`. All 12 diagnostic and source executables produced identical guest traces and identical compilation flags for every combination. Additional cold and warm runs covered guest invalid-target and MPU faults, ordered execution and guest GDB breakpoints/single-step with ordinary, explicit exact-PC and sealed icount replay.

The option-on QEMU SHA-256 is `1f52a19ae5b5f39cdc303dcc3b3d18cd50c7d61617054e41cfb29f489453cc6e`. Option-off is `1a18f114d3155d87ae39de186bb5c2ca6182bc032eb0c0e9d93e9c3426178430`. The two touched TCG compilation units also compiled in user mode with each setting.
