# Direct call chaining across TCG temporary spills

The opt-in `--chain-spill-bl` pass published **255 additional direct call sites** on the ArduCopter broad-memory O4 cache with floating-point call chaining. These sites accounted for **925,030 successful lookups** in the training trace. The full-mission throughput estimate is pending.

| Additional sources after existing O4 passes | Sites | Sites with steady hits | Successful steady lookups | In place | Relocated |
|---|---:|---:|---:|---:|---:|
| Calls following verified guest memory operations | 9 | 7 | 9,325 | 9 | 0 |
| Calls following verified floating-point helpers | 246 | 165 | 915,705 | 170 | 76 |
| Total | 255 | 172 | 925,030 | 179 | 76 |

The compiler first reproduced all 714 existing FP call sites on the corrected 53,215-TB release. The 14 WHOPR regions retained their original ownership. The independent production traversal accepted exactly the 255 remaining native call sites from the offline census. Three other FP callers still had an unresolved I/O-enable state at a guest memory access. The pass leaves those lookups in place. The edit digest was `3f8d691fd5b3ffc389605d1e84af280a25d2eac7a894a8bbfafed685a2a51e43`.

## What the verifier previously missed

Some guest instructions leave a value live across a guest load, store or scalar FP helper. QEMU’s register allocator can save it in its native temporary frame and load it back later. One observed firmware sequence at guest PC `0x084315da` loads two FP values, subtracts, stores the result, copies it into the next call's argument register, and executes a direct BL. It had 23,703 steady lookup hits. The former verifier rejected the first x86-64 store to `[rsp+128]`.

A capture of the running release dispatcher reproduced the 45-byte prologue in the optimizer input. Six saved registers and a 1,160-byte reservation surround 128 outgoing argument bytes, 1,024 TCG temporary bytes, and eight bytes of padding. The capture, executable hash, CPU layout and original return entry are checked before the compiler uses these bounds. The native spill instructions still execute. The optimization removes the final lookup when QEMU arms the verified public destination. [Frame proof and option contract](../../scopt/docs/closed-memory-helpers.md)

On a fault, QEMU uses the original host return PC, guest instruction search rows and already-committed CPU state to restore PC, conditional execution state, exception syndrome and icount. The subsequent nonlocal exit abandons the native TCG frame. On the normal path the two branches of a soft-MMU access rejoin with the same RSP. The verifier retains both branches, checks the helper's original calling convention, rejects escaping addresses and requires a same-width defining write for every frame read.

## Runtime qualification

A Cortex-M4 guest kept an actual QEMU-generated FP result live across a guest store. Its native code stored EAX at `[rsp+128]` at host offset 256 and reloaded EBX at offset 308. Hardware breakpoints observed **100 warmed public jumps and one dispatcher reset**. The control and candidate produced the same **108 SysTick interrupts** and stacked-PC checksum `0x5d7cc1be`. They agreed on FP and memory values, the one-shot MMIO write replay, RAM code invalidation, and the precise MPU fault. A guest debugger stopped at the original write watchpoint. The earlier pass rejected this caller. [Maintained fixture](../../scopt/tests/qemu/memory_bl.py)

## Timed firmware slice

The six-instruction sequence at `0x084315da` gained **52.31% [+50.75%, +53.88%]** in a standalone loop that executes the original call and its return four million times per arm. The median changed from **30.53 to 20.27 vCPU ns per iteration**. All 16 balanced pairs are included. The geometric gain was 52.87% when control ran first and 51.74% when candidate ran first. The interval uses a paired log-scale Student t calculation. An independent 16-pair rerun of the maintained fixture reproduced the identical caller edit digest and measured **51.58% [+49.94%, +53.23%]**. [Per-pair vCPU times](2026-12-03-arducopter-tcg-spills-loop.csv)

Both arms used the release FastDyn executable with firmware indexing enabled and restored all 30 TBs. The sole changed caller stayed at its original native address. Counter and FP/RAM result checks completed on every run. Separate hardware breakpoints observed the original lookup helper at 24 of 24 control transfers. The candidate made one dispatcher reset then 23 direct jumps to the complete public destination. The guest warmed the loop before releasing a semihosting timing gate. The endpoint measured CPU time on the single pinned vCPU between guest reads. The full mission contains many other instructions and callers. [Reproduction script](../../scopt/tests/qemu/tcg_spill_loop.py)

## Active-task exposure on the existing broad-memory release

Of 14,668 native samples in the two previously qualified broad-memory flights, 54 (0.37%) found a lookup frame whose return address identified one of the 255 new caller sites. These observations represent 1.10% of the 4,920 sampled lookup stacks, with 23 and 31 matching samples in the separate flights. The third broad-memory flight had 29 of 7,306 active samples at these sites. The compiler verified each original native body and its guest recovery rows against the sampled sealed cache. The large local improvement has limited exposure in this workload. Removing a lookup can still change code placement and costs elsewhere, so the paired mission remains the throughput measurement. [Parent sampling study](2026-12-03-arducopter-post-memory-profile.md)

## Mission measurement

The registered comparison uses the qualified FP-on cache as control, with the same firmware, release executable, helper variants and upstream pass choices in both arms. It follows the pre-existing FP and placement studies. Twelve counterbalanced pairs at observer cadences of 3.5 and 7 µs measure 83 scheduled callbacks. The report will include a fixed-reference-task-mix throughput estimate, a paired 95% interval, task results, retained tick coverage, and an independently counted flight showing actual transfer frequency. A potential lookup removal in the table above requires the source to execute and the runtime to install the direct link.

## Independent FMA result

The existing FMA wrappers carry a fourth SysV argument in RCX and pass it onward in R8. The regular release helper also calls `fmaf@plt`. The current FP proof does not admit those effects, so this spill pass adds **zero FMA sites**. A separate read-only analysis found that an independently qualified FMA normal-return effect and compatible wrapper proof could admit 154 FMA callers with 374,601 recorded steady lookups. Combining those prerequisites with the spill proof could admit 129 more callers with 341,005 lookups. These figures are outside the measured 255-site candidate.
