# Publishing ARM lookup flags when execution settings change

The packaged per-vCPU option improved sealed lookup replay throughput by **2.67%** over the runtime that already prefetches the firmware slot, checks LTPSIZE first and applies the exact-PC flag mask. The 95% paired interval was **+1.93% to +3.41%** across 16 blocks. This measures lookup throughput on eight recorded ArduCopter windows. The separate full O4 trial uses five-waypoint flights and measures completed callbacks per active host second. [Previous runtime](2026-12-03-lookup-cflags-composition.md) · [Individual timing attempts](2026-12-03-lookup-mode-flags-blocks.csv)

## Change in the runtime

The previous generated-code lookup called QEMU’s `curr_cflags` on each transfer. That function reads base translation flags, single-step state, the one-instruction-per-TB setting and the logging mask. A single step sets all the bits that one-instruction mode and no-chaining logging could contribute. One-instruction mode sets all the bits that no-chaining logging could contribute. The original priority chain therefore yields the same word as the bitwise union of the independent contributions. A Z3 equivalence check covered arbitrary 32-bit base flags, raw debugger settings and SuperCache masks.

The `global` setting records the shared contribution when either the TCG accelerator property or the log mask changes. Initialization captures command-line logging options parsed before the accelerator starts. A mutex serializes the two setters and the lookup reads the published word atomically. The `vcpu` setting also publishes each CPU’s base and single-step contribution at its two writers. Both the ordinary and scopt-proven lookup routes use the new calculation before applying the existing SuperCache mask. Breakpoint handling, instruction-count deadlines and index validation follow their existing paths. [Optional QEMU source patch](../../scopt/patches/qemu-arm-lookup-mode-flags.patch)

| Eighth warm indirect lookup on Cortex-M4 | Preceding runtime | Global | Per-vCPU |
|---|---:|---:|---:|
| Executed host instructions | 124 | 112 | 110 |
| Explicit memory read operands | 36 | 35 | 34 |
| Explicit memory write operands | 8 | 9 | 9 |
| Native calls within the lookup | 1 | 0 | 0 |

Hardware breakpoints and host single-step traced the complete path back to the translated caller. All three returned the same warm target. The new source removes the 15-instruction out-of-line call and adds inline operations to form the same flags.

## Replay measurements and controls

Each run replayed 524,288 guest destinations in their observed order four times. All nine source and placement captures had 11,934 valid records and matching TB descriptors. Within each fixed code placement, the three arms had identical translated guest code and search data. The native executable selected among three separately compiled lookup bodies through one common entry. Reversing their positions tested sensitivity to host code placement. A positive percentage means the same guest work required less scheduled vCPU time. [Replay guest](../experiments/firmware_index/lookup_replay.py)

| Comparison against the preceding lookup | Global | Per-vCPU | Per-vCPU over global |
|---|---:|---:|---:|
| Source prototypes | +2.04% [+1.57%, +2.51%] | +2.74% [+2.07%, +3.41%] | +0.69% [+0.11%, +1.28%] |
| Common entry, forward placement | +4.90% [+3.75%, +6.05%] | +5.13% [+3.84%, +6.42%] | +0.22% [−0.52%, +0.96%] |
| Common entry, reversed placement | +3.99% [+3.13%, +4.85%] | +4.46% [+3.77%, +5.15%] | +0.45% [−0.39%, +1.30%] |
| Both placements, averaged within block | +4.44% [+3.78%, +5.11%] | +4.79% [+3.94%, +5.65%] | +0.33% [−0.22%, +0.89%] |
| Independent packaged-source repeat | +1.62% [+0.91%, +2.33%] | **+2.67% [+1.93%, +3.41%]** | +1.04% [+0.21%, +1.86%] |

The packaged-source repeat took 24 attempts for 16 qualifying blocks. All 16 original attempts gave +1.87% for global and +3.07% for per-vCPU. An earlier two-arm pilot qualified nine of 16 blocks and gave +1.26% [+0.33%, +2.20%] for global. The later three-arm trials required a quiet sample before launch, retained all rejected attempts and used the original within-run limits of 1% memory pressure, 5% runnable wait, zero major faults, 20% SMT sibling use and five percentage points of sibling-use spread. The three-way source and placement series qualified all 48 comparisons in 82 attempts.

The original reversed-placement attempts averaged −1.92% for global. In block 9 its timed region took 80.36 ms with the sibling busy 88.89% of the time. The reference took 47.18 ms with its sibling idle. Block 10 showed the same imbalance at 63.93 ms and 83.33% sibling use. Both attempts failed the registered host test. Global improved in the qualified reversed placement as well as in the separate packaged build. The two fixed placements resolve a gain from publishing the shared flags. Their intervals for the extra per-vCPU change include zero. [Full timing records](2026-12-03-lookup-mode-flags-blocks.csv)

## Correctness and deployment

The control, both prototypes and both packaged policies passed all 68 guest observations per executable across four combinations of startup logging and one-instruction mode. The running vCPU observed HMP changes through QMP in both orders. Sixteen real remote-debugger steps per executable stopped at the expected next Thumb PC and advanced the expected register. Resume restored the preceding flags. The ordinary guest result was 7 throughout. [Portable monitor and debugger test](../experiments/firmware_index/check_cflags_settings.py)

Across the three prototype builds, the interrupt and MPU fixture matched 108 SysTicks, the stacked-PC checksum, 3,195 register trace rows, fault state and the exact write-watchpoint stop. Indexed and hashed dispatch also matched across ordinary execution, explicit pretranslation ranges and sealed instruction-count replay. On a dual Cortex-M33 machine, 96 states covered independently changed CPU base bits, reset, arbitrary nonzero single-step settings, single-threaded TCG, multithreaded TCG and instruction counting. The per-vCPU word used existing padding at offset 724 on this x86-64 host. All 64 previous CPUState members and 91 ArchCPU members kept their offsets. CPUState remained 11,200 bytes.

The default build setting is `off`. A clean mixed `arm-softmmu,arm-linux-user` configuration with `vcpu` compiled the changed logger, both system and user TCG objects, and both target-specific CPU objects. A separate configure run with both ARM and AArch64 system targets rejected the option at the intended Meson check. Builds for other architectures or non-TCG accelerators can use the default. The packaged per-vCPU executable and the timed prototype have identical generic and proven lookup machine code at identical addresses. The packaged source changed 54 instruction immediates that carry source line numbers. Each changed byte in mapped executable code was accounted for. The packaged repeat used the actual distributed patch. [Configuration and rebuild instructions](../../scopt/docs/O4.md#publish-arm-lookup-flags-at-setting-changes)

Eight fresh O4 mission pairs are registered for the packaged `vcpu` executable against the preceding runtime, with the same FirmBOLT guest, helper specialization, scopt WHOPR, sealed immutable replay and per-task throughput endpoint. Each executable uses a cache produced for its own identity. The final mission interval is pending.

The flight control executable is `9b66f77a14a44009a68b06f420abc69313f6125cfd7ef2b2b844ea14e5b66464`. The packaged flight candidate is `3b4cbbe32ff1dcf5acff3250fd3ad591f48bb57303a437078f8853faf5b47f7d`. The eight-pair mission design has SHA-256 `1cc732b97b0acd40291552ec296afe36e13d77dd25d5483678a22d52c13f714c`.

A four-arm comparison with the subsequent scalar lookup change measured both settings directly against this same flight control. Both together gained 6.67% [+5.62%, +7.72%] in the sealed lookup replay. [Joint comparison and four configurations](2026-12-03-scalar-and-mode-flags.md)
