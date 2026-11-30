# Why ArduCopter gained 0.98% on active task throughput

FirmBOLT emitted optimized code that the two busiest callbacks almost never entered. On the host side, scopt's measured profile found the floating-point helpers, but its inliner could not remove their calls. These limitations affect the callbacks while they execute. Waiting between scheduler ticks was already excluded from the throughput measurement. [Eight-block, 83-task timing study](2026-11-30-arducopter-tasks.md).

## Where the guest executed

Four additional Courbet AUTO flights ran in original, FirmBOLT, FirmBOLT, original order. A read-only QEMU translation-block counter recorded 6,500 consecutive scheduler sweeps per flight. Both callbacks appeared in every sweep and all four flights completed five waypoints and landed. The table pools the two flights for each guest.

| Measurement | `Copter::read_AHRS` | `Copter::update_flight_mode` |
|---|---:|---:|
| Share of baseline active callback time in the timing study | 40.8% | 28.6% |
| Full Trebuchet throughput gain in the timing study | +0.81% | +0.97% |
| Guest instructions per callback, plain FastDyn | 54,685 | 31,076 |
| Guest instructions per callback, FirmBOLT O4 | 54,725 | 31,107 |
| FirmBOLT guest instructions in the newly emitted code section | 0.37% | 0.32% |
| FirmBOLT guest instructions in original bodies for which a modified copy exists | 35.02% | 24.97% |
| FirmBOLT guest instructions in functions its native report marked ignored | 49.83% | 62.15% |

Guest instruction counts weight each entered translation block by its translated instruction count. They describe executed paths and can include predicated instructions or the unexecuted tail of an interrupted block. The counts per callback differ slightly between flights. They do not measure host time. For each optimized flight separately, the new-section shares rounded to 0.37% and 0.32%.

## Why the original bodies remained active

FirmBOLT kept the input text and placed 6,582 emitted function bodies in a new executable section starting at `0x08400000`. It reported zero input entries redirected. The input-to-output branch displacements ranged from 2,222,400 to 4,177,252 bytes. Every displacement exceeded the roughly 2 KiB reach of a narrow Thumb branch.

The Cortex-M4 supports a wide branch at that distance. A wide entry redirect overwrites two halfwords, so FirmBOLT requires proof that no incoming transfer could land on the second halfword. Its current check covers the entire input image. I replayed the compiler with a diagnostic that prints the first function for which that proof fails. It reported `HardFault_Handler` at `0x08004280` and confirmed Thumb-2 support. That decision ruled out wide entry redirects for all 6,582 functions. The diagnostic rebuild produced byte-identical loadable segments to the timed firmware. This was a compiler decision made before the flight.

One example shows exactly what the timing study missed. FirmBOLT rewrote two stack loads in `std::isnan(float)` as register moves. The original entry was `0x08012ab8`, the optimized entry was `0x084048d8`, and the call inside `constrain_value_line<float>` still targeted the original. The task counters and an independent scopt training profile agree on which copy ran.

| Entry observations | Original body | Optimized body |
|---|---:|---:|
| AHRS, first / second FirmBOLT flight | 771,779 / 769,612 | 0 / 0 |
| Flight mode, first / second FirmBOLT flight | 364,508 / 364,516 | 0 / 0 |
| Warm-cache training flight, all tasks after the AUTO marker | 1,821,656 | 0 |

Coverage would still be limited after resolving these calls. Roughly half of AHRS work and three-fifths of flight-mode work lay in functions the native pass ignored. Its input contained no per-function execution counts. For example, it retained the input bodies of both scheduler callbacks and of `constrain_value_line<float>`. Counting published functions by itself obscures both effects.

## Why scopt added little

- **Floating-point helper inlining.** The whole-flight helper profile recorded 129,773,333 calls to `helper_vfp_*`. No VFP site was inlined. At sites accounting for 101,516,640 calls, the inliner found a hot wrapper whose expansion still called the shared QEMU arithmetic routine. The host binary confirms that `helper_vfp_muls` jumps to `float32_mul`, and `helper_vfp_muladds` prepares arguments and jumps to `float32_muladd`. Sites accounting for another 25,615,381 VFP calls had an unsupported helper body. The 14 successful inlines were integer shift, flag-selection or saturating-add helpers. The callback traces contained approximately 4,000 floating-point arithmetic, comparison or conversion instructions per AHRS update and 2,470 per flight-mode update.
- **TB-chaining.** The largest helper by count was `helper_lookup_tb_ptr` at 257,659,835 calls over the whole training flight. The standalone scopt TB-chaining passes installed zero new links. The private return guard used by firmware inlining also refused 71 candidates because it supports Cortex-M3 state and the mission runs on Cortex-M4. Ordinary QEMU TB-chaining was active during timing. Helper call frequencies establish reach and do not assign host cycle costs.
- **WHOPR firmware inlining.** The IRQ-preserving O4 policy required 100,000 observed calls at an individual call site. It left 6,488 sites below that cutoff even though they contributed 36,803,202 steady-phase calls in aggregate. The 17 emitted sites represented 3,439,166 steady-phase calls. In the two optimized callback traces, **5.12% of AHRS direct Thumb calls and 2.13% of flight-mode direct calls** were at addresses represented by an emitted site. Addresses recorded below the cutoff covered **78.80% and 76.16%**, respectively. The sets of accepted and below-cutoff guest instruction addresses were disjoint. These are address-coverage figures. Multiple translations can share a guest address, so they do not establish that a particular optimized region ran on every matching call.

The first performance experiment should retarget a verified direct call from retained code into an emitted copy, starting with `constrain_value_line<float>` calling `std::isnan(float)`. That call has a known target and can be checked independently of unknown incoming branches to function entries. The acceptance checks are entry counts at both addresses, identical firmware behavior, and paired active callback throughput. For scopt, a mission-specific test can rank call sites by aggregate work per task and compare the result with the 100,000-call cutoff. Neither the potential gain from rerouting calls nor the host cost of an individual floating-point helper was measured here.

## Measurement details

The diagnostic used the original guest and the exact timed FirmBOLT guest, each with SuperCache off so the QEMU plugin could observe fresh translations. It counted only the flight-control thread, while the scheduler task ID was 3 or 6 and the CPU was outside exception handling. The window started eight scheduler ticks after the mission-start observation and covered the following 6,500 complete sweeps. Counts were joined to the input and linked output function ranges, the two ELF images, and scopt's emitted-site and rejection records. Every counted instruction in the retained input section of the FirmBOLT guest matched the original ELF bytes at that address. The warm-cache training cross-check came from the same artifact inputs used in the timing study. Timed speedups come from the original uninstrumented benchmark. [Guest, QEMU and scopt artifact identities](2026-11-30-arducopter.md).
