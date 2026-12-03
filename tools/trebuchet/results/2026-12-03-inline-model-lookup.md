# Folding Cortex-M4 features into the inlined ARM lookup key

The compiled Cortex-M4 lookup removed four host instructions and one explicit memory read on a verified firmware-index hit. The general-purpose executable with cold model selection ran **3.89% slower** than the preceding packaged runtime on the ordered ArduCopter lookup replay. At the exact original native entry address, with a direct call and every other function held fixed, the folded body gained **0.82%**, with a paired 95% interval of **−0.01% to +1.65%**. Keep the preceding runtime as the deployment baseline. These are lookup-component measurements. Mission task throughput remains unmeasured. [Individual timing attempts](2026-12-03-inline-model-lookup-blocks.csv)

## Which state can be folded?

The earlier model-selected getter uses an ARM target callback. The inlined fieldwise getter used by the newer firmware-index path bypasses that callback. This experiment applies the Cortex-M4 feature facts directly inside the native lookup used by generated guest code. The reference includes firmware-slot prefetch, the exact-PC compilation-flag mask, LTPSIZE-first ordering, per-vCPU compilation flags and the scalar hit path. Its independent rebuild reproduced SHA-256 `7e7bc462b6b7c6d2c9776991481f9c740ebf7db59da9cfa5f14a8810708f465f`. [Scalar and per-vCPU reference](2026-12-03-scalar-and-mode-flags.md)

In the experiment, `QEMU_TCG_INLINE_M4_LOOKUP=on` requested cold binding. The machine-init-done callback required a supported single-vCPU, non-hotpluggable machine, exactly one realized `cortex-m4-arm-cpu` and the complete guest feature word `0x150102c2e8`. Initialization selected the ordinary implementation by default. The selected M4 body treats `ARM_FEATURE_M` as true and `ARM_FEATURE_M_SECURITY` and `ARM_FEATURE_XSCALE` as false. Security-state reads used to select live FP register banks remain in the code. The AArch64-state branch, Thumb and IT state, single-step state, FPCCR, CONTROL, LTPSIZE, VPR, MVE predicate and ISA reads retain their original semantics. Breakpoints use the original slow path. Refill, hash fallback, interrupts and MPU handling still run when required.

With the switch on, an M4 with DSP disabled (feature word `0x140102c2e8`), an M3, an M55 and the two M33 vCPUs on AN521 selected the ordinary body. With the switch off the exact M4 also selected the ordinary body. A diagnostic build compared all four key fields across 32,768 mutations of live state and 579 guest runtime observations, including 174 exception-handler observations. The native dual-body images, original runtime and fixed-address intervention produced identical 3,195-row guest register traces, 108 SysTicks and stacked-PC checksum `0x5d7cc1be`. The MPU fault, FP, MMIO, self-modification fixture and guest debugger watchpoint at `0x08004404` passed.

## Where the regression comes from

The cold-selected native executable has a public helper entry consisting of `endbr64` and an indirect tail jump to the selected C function. There is no runtime test of the CPU model during a lookup. The extra indirect transfer still costs time. Reversing the two C functions also changed the effect of folding when calls passed through this entry.

| Ordered replay comparison | Throughput change | Paired 95% interval | Qualified / attempted pairs |
|---|---:|---:|---:|
| Folded vs ordinary, same native entry, ordinary body placed first | −0.08% | −1.55% to +1.41% | 16 / 27 |
| Folded vs ordinary, same native entry, folded body placed first | +1.66% | +0.55% to +2.79% | 16 / 21 |
| Cold-selected folded executable vs packaged reference, ordinary body first | **−3.89%** | **−5.33% to −2.43%** | 16 / 23 |
| Cold-selected ordinary executable vs packaged reference, ordinary body first | −2.86% | −4.05% to −1.66% | 16 / 21 |
| Directly bound folded vs ordinary, ordinary body first | +1.53% | +0.65% to +2.42% | 16 / 21 |
| Directly bound folded vs ordinary, folded body first | +1.61% | +0.54% to +2.69% | 16 / 18 |
| Directly bound folded executable vs packaged reference, ordinary body first | −1.78% | −3.08% to −0.46% | 16 / 21 |
| Direct binding vs indirect tail jump to the **same ordinary body**, ordinary body first | **+2.64%** | **+1.26% to +4.04%** | 16 / 21 |
| Folded vs ordinary at the original packaged entry, all other executable bytes fixed | **+0.82%** | **−0.01% to +1.65%** | 16 / 23 |

For the direct-binding intervention, the fixture stopped at a semihosting read and independently confirmed the actual process's cold-selected target. It verified each of 11,916 aligned eight-byte TCG pool words and their native call references. Only those data words in the private test process were rebound to the selected C body before timing. Every call instruction, TB address, native function and saved input cache stayed at the same address within each placement. Bypassing the extra transfer to the identical ordinary C code recovered 2.64%. The ordinary C body's 88 executed instruction mnemonics matched the packaged reference in order. The remaining whole-image difference includes changed addresses and code layout.

For the original-entry intervention, relocating the 1,370-byte ordinary C body back to the reference entry at ELF address `0x2e64b0` reconstructed the entire reference executable byte-for-byte. The 1,018-byte folded body changed just 853 bytes in that existing function, with all 14 external references resolved to the matching original symbols. The original TB call site and every other byte of the executable remained unchanged. Comparing this M4-only diagnostic to the restored ordinary executable removed the observed whole-image regression. The interval includes zero. The data do not isolate individual instruction-cache or branch-predictor effects.

| Native work on the eighth warmed lookup for guest PC `0x08004800` | Executed instructions | Explicit reads | Explicit writes |
|---|---:|---:|---:|
| Packaged reference body | 88 | 28 | 1 |
| Dual image, ordinary body including its entry jump | 90 | 29 | 1 |
| Dual image, folded body including its entry jump | 86 | 28 | 1 |
| Folded body after direct entry | 84 | 27 | 1 |

A hardware breakpoint and host single-step captured the path to the translated-code return address. Both body placements returned the same cached translation. Subtracting the two verified instructions and one read in the entry gives the last row.

## Measurement

Each timed guest replayed four passes over 524,288 lookup destinations in their observed ArduCopter order across eight windows. The destination sequence SHA-256 is `1d22cd9357228e3c3b6b3caf448e690e48672dce23eed42c6c31626850380e48`. The worker ran on logical CPU 17, the controller on CPU 3, and physical sibling CPU 1 was monitored. The endpoint was guest work divided by scheduled vCPU time between the guest-ready and guest-done markers. Each comparison used sixteen balanced paired blocks and independent warm caches with the same guest and translated-code geometry. The first two series tested opposite body placements. The final series used the original ELF placement.

All attempts are included in the linked CSV. The preregistered gates required zero vCPU major faults, runqueue delay of at most 5% of wall time, system memory pressure of at most 1%, sibling occupancy at most 20%, and at most five percentage points of sibling occupancy difference within a pair. Intervals use the paired log throughput ratio with a Student-t critical value. These measurements give no production speedup for the cold-selected implementation.
