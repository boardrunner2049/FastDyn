# Folding the Cortex-M4 feature mask in generic next-TB lookup

The feature mask saved one load and three branches on a measured Cortex-M4 lookup. The alternating two-target guest gained **2.51%** over the same LLVM O3 getter with live features. The 128-target guest gained **1.27%**. The larger effects against FastDyn's original getter include the change of compiler. These are component measurements. ArduCopter task throughput remains unmeasured for this change.

## Throughput

| Getter comparison | Two targets | 128 targets |
|---|---:|---:|
| Original GCC → LLVM O3, live features | +26.25% [23.97, 28.58] | +5.46% [3.54, 7.40] |
| LLVM O3, live features → LLVM O3, folded features | +2.51% [2.12, 2.90] | +1.27% [0.83, 1.72] |
| Original GCC → LLVM O3, folded features | +29.42% [27.20, 31.69] | +6.80% [4.81, 8.83] |

Each timed process ran one checksum-checked guest on logical CPU 1, with the firmware index, helper specialization and icount enabled. The two-target guest completed eight million iterations. The 128-target guest completed four million. Timing used vCPU thread running nanoseconds between guest ready and done handshakes. Median costs were 30.61, 24.03 and 23.49 ns per iteration for two targets, and 27.24, 25.97 and 25.54 ns for 128 targets. Each iteration includes guest work, outgoing lookup and return.

The binaries contained all three getter bodies. In each of two layouts, changing the Cortex-M CPU operations pointer selected the body, with its corresponding PIE relocation addend updated. The layouts reversed the order of the LLVM bodies. Twelve paired blocks covered all six arm orders twice in each layout. The primary endpoint was folding versus live LLVM O3 on two targets. Each reported interval uses the paired log ratio, averaged over both layouts within each block, with a two-sided 95% Student interval over the twelve blocks.

A separate 12-block diagnostic copied each self-contained getter body into the same 502-byte function slot. Capstone verified that every branch target stayed inside its function and that none used external PC-relative data. The indirect target, caller and other host code consequently retained identical addresses. The live LLVM body gained 32.05% [29.40, 34.75] over GCC on two targets and 2.62% [2.28, 2.96] on 128. The additional model-folding effects were +0.55% [−4.69, 6.09] and +1.56% [1.18, 1.95]. In the former, one folded observation took 30.99 ns per iteration compared with a 23.56 ns median. All twelve pairs remain in the estimate. These measurements leave the same-entry two-target increment unresolved. They do establish that getter placement alone cannot explain the larger GCC-to-LLVM difference.

## Code and correctness

The baseline was the original GCC body of QEMU’s `arm_get_tb_cpu_state`. The source and configured compiler arguments reproduced the build's complete native hflags object byte for byte. Two independently named LLVM 20 O3 clones used identical frontend IR and optimization settings. One replaced only the verified 64-bit load of `CPUARMState.features` at offset `0x132e8` with the realized Cortex-M4 mask `0x150102c2e8`. Neither clone has unresolved native callees. Live PC, Thumb, IT, security/FP banks, lazy FP state, MVE state, cached flags and PSTATE single-step still contribute to the full result as prescribed by QEMU.

| Native execution at the same guest target | GCC | LLVM O3 live | LLVM O3 folded |
|---|---:|---:|---:|
| Executed host instructions, including return | 65 | 59 | 51 |
| Conditional and unconditional jumps | 13 | 11 | 8 |
| Loads of the feature word | 1 | 1 | 0 |
| Getter text, bytes | 488 | 502 | 290 |

Host single-stepping yielded identical 24-byte keys. LLVM changed branch layout, selected a conditional move in predication handling and shortened the return sequence. The folded body further removed live tests of M-profile and M-security. Instruction counts cover one taken path. They do not assign cycles to individual instructions.

A separate oracle compared every returned member against both clones during 579 actual getter calls, including 174 in SysTick, while the guest executed conditional Thumb code and changed floating-point flags. Another 32,768 comparisons varied PC, Thumb, IT, security state, FP bank controls, lazy-state controls, predication, cached single-step and PSTATE. The oracle restored all mutated fields before returning to QEMU. The test passed in each layout. All three counter-free getters also passed the warmed guest breakpoint and single-step fixture, MPU execute denial, and 24 interrupts with the same stacked-PC checksum.

The experiment selected an ELF function pointer for a dedicated M4 run. In catalog-enabled mode the cold CPU check rejected a different realized M4 feature mask. Deployment additionally requires cold per-vCPU selection with ordinary fallback when the catalog is disabled or the getter lacks a matching model. The trial pointer patches are confined to this component experiment.

## Production selector

The linked implementation adds a cold, CPU-local function pointer for generic TB state reads. One executable and one cache can run all three getter implementations. An ordinary build retains the original operations-table dispatch and jump-cache layout. Opt in at configure time with `--enable-tcg-arm-tb-state`. In such a build, the ordinary getter remains selected by default and when a getter catalog lacks the realized CPU model. The runtime option and standalone guest regression are documented with the catalog. [Configuration](../../scopt/docs/helper-specialization.md#arm-translation-block-state-getter)

| Production comparison | Two targets | 128 targets |
|---|---:|---:|
| Previous release → routing-enabled executable with original getter | −4.80% [−8.54, −0.91] | +2.15% [1.01, 3.30] |
| Original → LLVM O3, same executable | +25.78% [22.74, 28.90] | +1.92% [1.06, 2.78] |
| LLVM O3 → model-folded LLVM O3, same executable | +2.54% [1.85, 3.23] | +0.81% [−0.01, 1.64] |
| Original → model-folded LLVM O3, same executable | +28.97% [25.28, 32.77] | +2.74% [1.51, 3.99] |
| Previous release → model-folded deployment | +22.78% [19.96, 25.67] | +4.95% [3.92, 6.00] |

Twelve counterbalanced four-arm blocks used the original component timer, Cortex-M4 guests and a single physical CPU. The released executable was `5829863d…` and the new executable was `38734414…`. The core catalog CLI generated getter bundle `f9fd5283…` from a real imported snapshot and matching source/IR. That bundle was linked alongside the released 99 helper variants.

An initial production implementation lost 29–34% in its ordinary mode. Disassembly showed that an inline C wrapper returned a second 24-byte structure by value. GCC introduced an extra vector load and store plus two scalar memory operations between the indirect call and the normal continuation. Returning only the method address lets the caller pass its original result buffer directly. Disassembly confirmed removal of all four memory operations, and that implementation produced the table above.

The remaining two-target default-mode difference crossed independently linked binaries. A diagnostic held every host address, call site, return address and native getter fixed. It changed only the target-pointer lookup inside a shared forwarding thunk. Reading the CPU-local method versus reading the class operations table measured −1.41% [−5.93, 3.33] on two targets and +1.59% [−0.13, 3.33] on 128. This limits attribution of the cross-build default-mode difference. The experiment did not establish a persistent penalty from the method lookup alone.

The maintained production regression verified actual selection by breaking on each native getter. It generated bare SC7 with the folded getter and replayed the same cache through all three modes, with real guest-hash checks. A Cortex-M3, a Cortex-M4 with a changed realized feature word, and a disabled helper catalog selected ordinary QEMU. A misspelled option produced a startup error. The full ArduCopter three-arm comparison is registered separately.


The final, default-off build gate leaves the measured routing-enabled executable byte-identical (`38734414…`). In the ordinary disabled build (`1e250f21…`), host single-stepping a warmed generic lookup produced the same sequence of 75 native instructions as the previous release, with the original indirect getter call and no new comparison. A fresh Cortex-M4 guest completed in ordinary mode. Both alternative settings produced a prelaunch message naming the required build option. This check runs in common TCG CPU realization for capability-disabled builds and for user emulation. The RISC-V-configured system and user common TCG execution and translation objects compiled with the capability both disabled and enabled. These last checks covered compilation, not whole-system RISC-V throughput.
