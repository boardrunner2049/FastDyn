# Folding the Cortex-M4 model features in the NZCV helper

The Cortex-M4 guest loop completed **18.36% more operations per CPU second** when LLVM O3 could treat the realized CPU model's feature mask as constant. The paired 95% confidence interval was **17.58% to 19.15%**. Both arms recomputed the two live QEMU translation flag words on every call. A separate full ArduCopter mission recorded 12,169,686 calls to this helper during the mission, including 10,978,923 inside scheduler tasks. ArduCopter task throughput with the folded implementation has yet to be measured. [ArduCopter NZCV execution census](2026-12-03-arducopter-nzcv.md)

## What changed

The native wrapper for `VMRS APSR_nzcv,FPSCR` ends with a tail call to `arm_rebuild_hflags`. For the configured Cortex-M4, the 64-bit `CPUArchState.features` field was `0x150102c2e8` at offset `0x132e8` in both thread and SysTick handler calls. The model sets these features during initialization and realization. The field follows `end_reset_fields` in the CPU structure. Exception state, effective privilege, MMU index, FP access and the two cached flag words still vary while firmware executes.

Using the configured QEMU build commands, we reproduced the native `hflags.c` and `helper.c` objects byte for byte. From the same translation units, Clang 20 emitted LLVM IR for the rebuild and its callees, including `fp_exception_el` and `arm_mmu_idx_el`. Other public helper functions resolved to QEMU's native definitions. In each translation unit the transformation recognized the exact typed feature-field access inside `arm_feature` and replaced its 64-bit load with the realized mask. Both controls used the same linkage, internalization, LLVM O3 pipeline and PIC object generation. Each object exported one entry point and contained no writable globals.

We linked both LLVM objects into the frozen QEMU build in two physical orders. Within each order the native, LLVM O3 and folded LLVM O3 executables differed only in the four-byte displacement of the existing wrapper's final jump. The specialized hot path contained no new model check. Model-specific deployment requires binding the realized model and feature mask before selecting the clone.

## Throughput

Each process warmed up for 100,000 guest operations and timed 12,000,000. The guest checked its condition flags and iteration count. We measured process CPU time between the guest's start and completion markers, verified every vCPU thread's affinity to CPU 0, and ran the timing flights without a debugger. The predeclared schedule contained 24 matched triplets, 12 per link order, with each of the six possible orders repeated twice per layout. Twelve separate pairs disabled the existing native helper specialization. The estimates use paired log time ratios, geometric means and two-sided Student-t 95% intervals.

| Comparison | Paired throughput gain | 95% interval |
| --- | ---: | ---: |
| LLVM O3 with ordinary model reads vs original native | +8.19% | +7.63% to +8.76% |
| LLVM O3 with folded features vs LLVM O3 with ordinary reads | **+18.36%** | **+17.58% to +19.15%** |
| LLVM O3 with folded features vs original native | +28.05% | +27.57% to +28.55% |
| Folded vs ordinary O3 with helper specialization disabled | −0.11% | −0.68% to +0.47% |

Median CPU time per operation was 17.556 ns with the native rebuild, 16.285 ns with ordinary LLVM O3, and 13.725 ns with folded features. The independently reversed layouts gave +17.84% and +18.88% for folding. With helper specialization disabled, the same generic descriptor executed in both arms and the interval included zero.

## Native work and correctness

A debugger single-stepped one complete ordinary thread-mode rebuild from the wrapper's final jump until return to translated code. Counts include executed callees.

| Work per operation | Original native | LLVM O3 | Folded LLVM O3 |
| --- | ---: | ---: | ---: |
| Executed x86-64 instructions | 214 | 170 | 134 |
| Call instructions | 5 | 3 | 3 |
| Jump instructions, excluding returns | 26 | 21 | 11 |
| Memory instructions reading the model feature word | 6 | 3 | 0 |

The original path used four full-word loads and two byte tests within the feature field. Folding removed the remaining three reads in the O3 control and let LLVM delete the unreachable feature branches. The outer LLVM function shrank from 4,716 to 1,900 bytes. Native MMU-index, NVIC-priority and single-step logic still ran where reached.

The semantic check deliberately poisoned both cached translation flag words before every wrapper tail call. The guest cycled through all 16 NZCV patterns and copied FPSCR flags into APSR in thread and SysTick-handler contexts. For each of seven configurations, the debugger confirmed the realized mask, the selected native target and both rebuilt flag words. All **278 of 278** witnesses in each configuration matched frozen QEMU in execution order, including 208 thread and 70 handler calls. The independent guest flag checks also passed.

The base QEMU ELF SHA-256 was `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f`. The ordinary O3 object digest was `74604d29c190c9efb07f272e484c0213aaebc878f7383749ff215ad9ffafe496`; the folded O3 digest was `5714ef94a71763b86fa4f6dfdbcfb4650500350fad548725193d28766b5dfb7c`. This experiment exercised the existing lookup and specialization settings without removing any next-TB lookups.

## Core catalog validation

The opt-in `scopt helper-catalog --helper-model cortex-m4` generated the model-specific object from a fresh Cortex-M4 capture with 41 bound translation blocks. The catalog's object SHA-256 is `b5f90227d25bc361f98a35a9f2df3f54a79963111e1099bd7da9d32cd28377dd`. The linked QEMU ELF `f2ef3d7c3354fa33c6f5e18e0e35c39f1ca061f18766fc0a42d8a75469d88f66` repeated all 278 poisoned-flag witnesses, including 70 SysTick calls. Native breakpoints confirmed that each selected wrapper tail entered its private model-specific rebuild.

The QEMU admission check runs after CPU properties take effect and before starting the vCPU. Tests exercised the matching model, Cortex-M3, a Cortex-M4 with DSP disabled through the ARMv7-M parent, a wrong field offset and ordinary helper execution with specialization disabled. A previously captured bare cache cannot bypass this admission by skipping fresh translation. The component timing above comes from the paired build and link-layout controls. The full ArduCopter deployment comparison is registered separately. [Catalog usage](../../scopt/docs/helper-specialization.md#specialize-model-features-in-the-nzcv-helper)

A second preregistered loop test compared the actual final model-catalog ELF with an ordinary catalog linked against the same QEMU cold-admission implementation. With helper specialization enabled, the model catalog delivered **+22.96%** throughput over 12 balanced pairs (95% interval **+21.98% to +23.95%**). Median time was 17.910 versus 14.504 ns per operation. With specialization disabled, six balanced pairs gave −0.61% (−1.32% to +0.11%). Both executables used the generic helper in this control. These binaries have different final link layouts, so this second test measures the component as deployed. The equal-O3 comparison above isolates the feature-folding contribution.

The full-mission comparison uses eight balanced pairs on the five-waypoint ArduCopter mission, with the strongest qualified canonical O4 pass configuration applied to both arms. Each executable uses its own sealed, immutable, helper-specialized capture. The primary outcome is throughput at the control scheduler task mix, with signed individual task results and confidence intervals.

## Bare SuperCache admission

A bare SC7 file identifies the executable, mapped code and helper-specialization mode. The existing signature remains the same across two launches with different realized Cortex-M4 feature masks. With the original runtime, switching the board property `-global armv7m.dsp=off` changed the mask from `0x150102c2e8` to `0x140102c2e8`. A checked integer guest reused all 24 cached translations on this launch. The board sets the CPU's DSP property when constructing the Cortex-M device.

The model-bound catalog now declares its required CPU type, feature word and byte offset. ARM CPU realization checks those three values once when helper specialization is enabled, after the final CPU properties have been applied and before the vCPU can execute. This covers fresh TCG compilation and bare cached calls, including immutable replay. Turning helper specialization off selects the ordinary implementation and the existing cache signature for that mode.

The linked production object ran all 16 guest NZCV patterns on a fresh Cortex-M4 and on bare warm SC7 replay. The cold run emitted a specialized call. The warm run restored guest-checked code and emitted zero new specialized calls. The same-type changed-feature launch was refused before guest execution on both ordinary and immutable caches. A Cortex-M3 and a deliberately wrong feature-word offset were also refused. The disabled-specializer fallback executed the guest successfully. [Bare-cache integration fixture](../../scopt/tests/qemu/helper_model.py) · [Checked VMRS guest](../../scopt/tests/qemu/helper_model.S).
