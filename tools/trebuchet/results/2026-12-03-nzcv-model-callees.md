# Inlining the Cortex-M4 translation-flag rebuild callees

The checked Cortex-M4 `VMRS APSR_nzcv,FPSCR` loop gained **21.38% [+20.48%, +22.28%]** when LLVM could optimize all four runtime callees with the existing model-specialized rebuild. At a common entry point with two reversed native code placements, the gain was **21.87% [+21.17%, +22.58%]**. Both comparisons use the deployed Cortex-M4 model specialization as their reference. The full five-waypoint ArduCopter measurements are pending. [Previous helper and admission contract](2026-12-03-arducopter-model-features.md) · [Paired measurements](2026-12-03-nzcv-model-callee-blocks.csv)

## Where the native work went

The reference specialized helper writes the condition flags, then jumps to a function that recomputes QEMU's cached translation state. The old model optimization supplied LLVM with the rebuild and two support functions. Four additional public functions still executed on the sampled warm path. The ordinary model calls the MMU-index function, which itself calls the NVIC priority function. The debug-step and secure-register tests also execute. A normal call to the final secure-register test still loads the CPU feature word even though this Cortex-M4 lacks EL3.

| Additional source definitions available to LLVM | Warm host instructions | Native calls on that path | Loop throughput vs deployed model, paired 95% interval |
|---|---:|---:|---:|
| Existing model | 150 | 4 | Reference |
| Debug single-step | 141 | 3 | +2.83% [+2.25%, +3.41%] |
| MMU index and NVIC negative priority | 123 | 2 | +3.36% [+1.67%, +5.08%] |
| All three above, `--helper-model-callees runtime` | 110 | 1 | +7.98% [+7.03%, +8.93%] |
| Secure-register selector alone, `--helper-model-callees secure-reg` | 134 | 3 | +5.59% [+4.86%, +6.33%] |
| All four, `--helper-model-callees all` | 94 | 0 | **+21.38% [+20.48%, +22.28%]** |

Instruction counts begin at the specialized wrapper's tail jump and end at the caller's continuation. The first two component estimates use 12 qualifying four-arm blocks out of 16. The three option estimates use an independent 16 qualifying four-arm blocks. Its direct comparison of `all` against `runtime` measured **+12.41% [+11.12%, +13.71%]**. With specialization disabled, the same control and all-callee executables gave +0.30% [−0.71%, +1.31%]. The original isolated LLVM prototype retained the secure-register implementation from the hflags module. Its instruction count of 134 describes a different build. A fresh rebuild of the deployed reference reproduced the complete reference ELF byte for byte.

The all-callee implementation still reads the live interrupt controller, privilege and floating-point state and writes both current translation-flag words. Function calls disappear on the measured warm path. Cold assertion and exception paths remain in the binary. LLVM checks which CPU reaches the folded debug and secure accessors. The NVIC source retains the live feature read through its owning CPU. All three public catalog settings reproduced the same specialized object bytes as the benchmark binaries. [Catalog options and source provenance](../../scopt/docs/helper-specialization.md#specialize-model-features-in-the-nzcv-helper)

## Placement and workload exposure

| Bodies in the same executable | Forward placement | Reversed placement | Combined within block, paired 95% interval |
|---|---:|---:|---:|
| Runtime group vs model | +12.68% | +7.01% | +9.81% [+9.12%, +10.50%] |
| All callees vs model | +22.88% | +20.87% | +21.87% [+21.17%, +22.58%] |
| All callees vs runtime group | +13.24% | +8.36% | +10.77% [+10.09%, +11.46%] |

Within each placement we changed only the displacement of the original wrapper's tail jump. The two placements reverse the order of the callee bodies. The three comparisons had 16, 15 and 16 qualifying blocks respectively. All 16 first attempts in the all-vs-model placement comparison gave +21.96% [+21.19%, +22.73%].

An earlier flight counted 10,978,923 uses of this helper inside scheduled callbacks. In the four-arm guest the median iteration took 13.95 ns with the model reference and 11.47 ns with all callees. Multiplying the paired mean reduction of 2.45 ns by that flight count gives **about 27 ms per mission if the isolated saving transfers**. Guest instruction mix and native code locality differ during the flight. Independent eight-pair mission studies are registered for the runtime group and all four callees against model-specialized broad-memory O4. Both require full WHOPR, helper inlining and specialization, lookup-state binding, immutable sealed caches and active-callback measurements. [Flight call counts](2026-12-03-arducopter-nzcv.md)

## Correctness and reproduction

The differential guest exercised real thread mode, SysTick, NMI, HardFault and FAULTMASK. We compared 512 combinations with stale cached flags, including varied privilege, alignment, floating-point access and negative interrupt priority. All six implementations agreed on the 24 distinct rebuilt keys. Every observed case preserved the rest of the CPU and NVIC state. The guest verified all 16 NZCV patterns. A separate debugger-injected MDSCR.SS case reached the same M-profile assertion in control and candidate. Fresh and restored execution both checked CPU model admission. [Maintained differential test](../../scopt/tests/qemu/helper_model_closure.py)

Build the benchmark for the original Cortex-M4 board with GNU Arm binutils.

```sh
arm-none-eabi-as --defsym iter=12000000 tools/trebuchet/experiments/nzcv/vmrs_loop.S -o guest.o
arm-none-eabi-ld -Ttext=0x08004000 -e reset guest.o -o guest.elf
```

We timed vCPU running time between the ready and done semihosting markers after 100,000 warmup iterations. The controller ran on CPU 10, the vCPU on CPU 11 and its SMT sibling was CPU 27. Each block allowed up to eight complete attempts and reversed arm order in the following block. Qualification required zero major faults, at most 5% runnable wait, 1% memory pressure and 20% sibling activity, and a maximum difference of five percentage points in sibling usage across arms. The CSV retains each arm in execution order, including every rejected attempt. Intervals use paired log throughput ratios with a two-sided Student t interval across blocks. [Guest source](../experiments/nzcv/vmrs_loop.S) · [Per-arm timings and quality counters](2026-12-03-nzcv-model-callee-blocks.csv)

## ArduCopter mission evaluation

On December 3, the four-callee runtime completed all five waypoints and landed during cache capture. The sealed-cache verifier found **1,887,191 of 1,887,191** required Thumb halfword entries across the two firmware ranges. It also verified 31,959 entries in additional execution contexts and 12,414 entries for Thumb IT blocks. The capture contained 1,977,907 total records, including 41,888 hot records with multiple guest instructions. The runtime exported all 32 lookup wrappers and all 99 generated helper entries. The verification receipt has SHA-256 `ab321967c8d727d7946aacbccf8f11c679a0bcb7150c9374bb8906bc60a8979c`. [Sealed cache verifier](../../scopt/scripts/verify_sealed_firmware.py)

| Registered mission comparison | Control QEMU SHA-256 prefix | Candidate QEMU SHA-256 prefix | Design SHA-256 prefix |
|---|---|---|---|
| Three callees (`runtime`) vs existing model specialization | `f2ef3d7c3354` | `4a2cf5328ee6` | `f57f97fa4003` |
| Four callees (`all`) vs existing model specialization | `f2ef3d7c3354` | `9b66225191ee` | `4329af2785c5` |

Each comparison has eight independently seeded mission pairs. The primary measure uses the control's task-call mix and active time per call across 83 scheduled tasks. Each arm must complete O4 compilation and sealed replay with active WHOPR regions, direct links, and zero guest-code hash checks before timing. As of 13:35 UTC on December 3, the four-callee capture had passed verification and full O4 training was underway. The paired mission throughput results are pending. [Sealed replay qualification](../runner/arducopter_sealed.py) · [Task sampler](../runner/arducopter_task_sample.py)
