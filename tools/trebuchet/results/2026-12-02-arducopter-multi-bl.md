# TB-chaining for multi-instruction calls on ArduCopter

Enabling `--chain-multi-bl` increased fixed-task-mix throughput by **2.54%** against the same full Trebuchet O4 configuration. The paired 95% interval was **+0.15% to +4.98%**.

## Task throughput

Each rate is completed invocations per second of active host time in a five-waypoint AUTO mission. The aggregate fixes the task counts to the control within each pair. Both arms used the same FirmBOLT O4 firmware, sealed scopt O4 with interrupt support, four WHOPR partitions, helper specialization, inlining at 17 helper call sites, immutable firmware, and `--lookup-state-reuse`. The control already had single-instruction direct-call chaining enabled.

| Task | Control active time | Control calls/s | Chaining calls/s | Paired change, 95% interval |
|---|---:|---:|---:|---:|
| Read AHRS | 40.80% | 2,784 | 2,856 | +2.57% [+0.11%, +5.09%] |
| Update flight mode | 28.25% | 4,021 | 4,089 | +1.69% [−0.24%, +3.65%] |
| Motors output | 8.79% | 12,925 | 13,316 | +3.01% [+1.39%, +4.65%] |
| Fixed task mix | | | | **+2.54% [+0.15%, +4.98%]** |

Eight position-balanced pairs used matched sampling seeds and cadences (3.5 or 7 µs). All 16 flights reached waypoint five and landed. The 82 of 83 tasks measurable in every flight accounted for at least 99.9996% of active task time. Minimum retained ticks were 99.48%, and maximum vCPU runnable-queue wait was 0.12%. The table pools rates within each arm. Percentage changes and intervals use paired log ratios. [All task rows](2026-12-02-arducopter-multi-bl-per-task.csv)

Seven pairs favored chaining. The two-sided exact paired sign-flip test gave p = 0.03125 for the aggregate. The eight fixed-mix throughput changes in run order were +5.21%, −1.16%, +1.20%, +1.16%, +5.91%, +0.37%, +6.64%, +1.26%.

Ten of the 82 individual task intervals lay entirely above zero. All the other intervals included zero. None of the individual two-sided sign-flip tests passed Holm adjustment across all 82 tasks. The motor-noise check, for example, had a −6.24% estimate with a 95% interval from −19.84% to +9.67%. A trace of its observed wrapper, callback and callees found zero promoted calls on that path. One short entry to the shared scheduler dispatch was promoted and ran four times in 214,839 dispatches across all tasks. The trace cannot assign those four dispatches to particular tasks.

## Sampling-cadence check

In the primary eight pairs, the four pairs sampled at 3.5 µs gave +4.72% and the four at 7 µs gave +0.40%. To check whether the observer affected the estimate, we reran the final four seeds in the same arm order with each sampling cadence swapped. All eight additional flights completed successfully. The aggregate for these four seeds was +3.51% originally and **+1.00% on repeat** (95% interval −5.32% to +7.73%). We kept the primary estimate fixed.

| Primary block | Original cadence | Original gain | Swapped cadence | Repeat gain |
|---|---:|---:|---:|---:|
| 5 | 3.5 µs | +5.91% | 7 µs | +6.68% |
| 6 | 7 µs | +0.37% | 3.5 µs | +0.90% |
| 7 | 3.5 µs | +6.64% | 7 µs | −3.22% |
| 8 | 7 µs | +1.26% | 3.5 µs | −0.13% |

For the same four seeds measured at both cadences, the cadence-averaged gain was +2.24% (95% interval −1.95% to +6.61%). The relative effect of switching cadence was +2.05% (−6.02% to +10.81%). The crossover leaves both the size of the mission gain and the observer's contribution uncertain. The pass remains opt-in.

One rare callback, `AP_GyroFFT::update_parameters`, had a nominally negative interval in the repeat (−26.24%, interval −42.58% to −5.25%). Only 18 control and 25 candidate samples landed in it, representing 0.000414% of control active time. Its primary estimate was +84.13%, with an interval from −5.54% to +258.93%. All 20 steady training dispatches took a path through eight source TBs containing zero promoted calls. These data leave its throughput unresolved.

## What changed

The control already used TB-chaining for single-instruction cross-page Thumb calls and a specialized lookup for multi-instruction callers with a proven ARM key. QEMU's translator restricted this direct-call form to one guest instruction. A constant callee and a proof of the translation state therefore still left a lookup in the published code.

`--chain-multi-bl` lets scopt publish the existing QEMU direct-call form for a multi-instruction public TB. It matches the final `BL` to the hash-verified firmware, proves the outgoing guest PC, link register, interrupt-related `can_do_io` value and ARM translation key, and checks the public destination and available code space. QEMU's existing machinery links the source to the full callee entry and disarms it when required. Each warmed transfer takes a direct jump with no added runtime comparison. The compiler preserves the caller's instruction-count exit. [Scopt option and proof rules](../../scopt/docs/O4.md#chain-multi-instruction-thumb-calls) · [ArduCopter training option](../firmware/arducopter/README.md)

The standalone `hostsym` verifier now models subtract-with-borrow, `ANDN`, and the two- and three-operand forms of signed multiply in the generated x86 code. On the trace it proved PC, LR, and `can_do_io` at all 969 steady immediate-call sources that already had a full ARM-key proof. Native instruction checks exercised 18,576 cases. A QEMU regression with a four-instruction caller produced identical stacked-PC checksums across 24 SysTick interrupts. It also checked single-stepping, breakpoint hits and an MPU execute-never fault after the link had been warmed. [Runtime regression](../../scopt/tests/qemu/multi_bl.py)

## How much lookup work the pass reached

| Steady training population | Source TBs | Exact lookup hits |
|---|---:|---:|
| Unconditional immediate `BL` ending a multi-instruction TB | 7,042 | 47,466,294 |
| Also proved the full outgoing ARM key | 969 | 5,227,971 |
| Published as direct-call TB links | 808 | 4,453,303 |

The 161 remaining proved steady sources lacked room for an aligned jump and its reset code at the original TB placement. Across all phases the compiler emitted 1,874 source slots. They represented 3.94% of all 113,027,489 exact steady lookup hits and 0.415% of the 1,072,935,081 ordinary TB-chaining and lookup transitions in training. Most lost opportunities preceded layout. Of the 42,238,323 immediate-call hits where the ARM key was unproved, 40,483,129 (95.84%) occurred in callers containing a guest memory access. The current proof excludes that path because guest accesses can reach devices with CPU side effects. The immediate callee is still known. [Control and static-target census](2026-12-02-arducopter-lookup-state.md#which-lookup-targets-are-statically-known)

In one untimed control flight, 165 of 8,782 samples of active task execution (1.88%) landed inside the proven-state lookup at a promoted caller. Read AHRS accounted for 95 of those samples (2.69% of its own active samples), update flight mode for 24 (0.97%), and motors output for 17 (2.19%). Unwinding sampled stacks found another six active samples in functions called by the selected lookups, bringing the directly attributable fraction to 1.95%. In another matched pair of untimed flight profiles, the share of active samples inside any proven-state lookup fell from 346/8,627 (4.01%) to 153/8,395 (1.82%) with chaining.

In a fixed Cortex-M4 call/return loop, a debugger counted 109 host instructions from the start of the warmed specialized lookup to the callee entry. The new transfer took four instructions, including three alignment NOPs. In 12 position-balanced pairs of 30 million warmed iterations, median process CPU time was 23.83 ns per iteration with lookup and 17.11 ns with chaining. The paired reduction was 29.64% (95% interval 28.06% to 32.11%). Each iteration executed the caller arithmetic, direct call, callee, shared dynamic return and loop branch. Startup and warm-up were outside the CPU-clock measurement.

The hottest excluded caller illustrates the next proof obligation. At `0x08430caa`, `constrain_value_line<float>` called `std::isnan(float)` 1,037,859 times. All five preceding writes use fixed offsets from the incoming stack pointer. A proof that bounds SP within ordinary task RAM for this caller would let the compiler distinguish those writes from device accesses. Other hot callers need different evidence. At `0x080dad58`, `AP_Scheduler::run` called `is_zero(float)` 568,564 times after loads through a pointer fetched from the stack and a second indexed pointer. Proving only the stack bounds would leave these reads unresolved.

## Publication and replay

Comparing all 53,074 public descriptors and bodies found changes only at the 1,874 intended sites. The 14 WHOPR region bodies and their directory were byte-identical. Both qualification flights activated all 14. At mission start QEMU had installed 1,311 of the new links and at landing 1,554. Inspecting the live jump displacement at each installed slot confirmed the complete target TB entry, guest PC and translation context. The links present at landing accounted for 4,453,207 of the 4,453,303 steady training hits at promoted sites.

The first build was rejected after the existing return-specialization analysis took 739 seconds against its 600-second limit. The measured cache came from replaying the public passes on the fully qualified O4 control. A second independent full build completed under the default limit, without a downgrade, and reproduced the entire executable cache byte for byte. The runtime identity, bundle and profiles also matched. The candidate hot cache SHA-256 was `30156070d259060e2e4ab4dbaa3967279c11a76b37cacbdf0fc73a53be2ff460`. The shared QEMU executable SHA-256 was `b90a3615fbb15497d699e964ab5c86b13742f7bdcce39102d63c68592a5a82f0`.

The 38 focused scopt tests and 124 Trebuchet tests passed. The broader scopt run had 2,122 passes and 27 failures. Each of those failures also occurred on the previous revision.
