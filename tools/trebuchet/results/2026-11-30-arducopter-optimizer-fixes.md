# FirmBOLT and scopt on the Courbet ArduCopter AUTO mission

The selected O4 pipeline delivered **3.19% fewer completed callbacks per active host second** than plain FastDyn. The paired 95% interval for throughput change was **-4.11% to -2.22%**. All 32 final flights completed the five-waypoint mission and landed. The baseline ran the original ArduCopter O0 guest with SuperCache disabled. The earlier pipeline measured +0.98% (+0.42% to +1.53%) in a separate eight-block experiment. [Earlier throughput report](2026-11-30-arducopter-tasks.md)

The final configuration uses FirmBOLT O4, including its ChibiOS stage, and scopt IRQ O4 with four WHOPR partitions. The selected scopt policy used the prior helper and whopr thresholds. The comparison with the ordinary warm cache isolates scopt’s contribution on this firmware.

| Configuration | Fixed-mix throughput change | Paired 95% interval |
|---|---:|---:|
| FirmBOLT O4, cache disabled, versus plain FastDyn | -2.69% | -3.78% to -1.57% |
| FirmBOLT O4, ordinary warm cache, versus plain FastDyn | -2.08% | -2.99% to -1.25% |
| FirmBOLT O4 and selected scopt O4 WHOPR, versus plain FastDyn | -3.19% | -4.11% to -2.22% |
| Selected scopt cache versus ordinary warm cache | -1.13% | -1.73% to -0.39% |

For this mission, plain FastDyn had higher fixed-mix throughput than the revised O4 pipeline. The dominant callbacks reached much more of FirmBOLT’s output and still executed a similar number of guest instructions. On the host side, the scopt policy that inlined 1,716 scalar FP sites and widened WHOPR regions reduced throughput relative to the prior thresholds. The measurements support retaining the existing scopt thresholds and keeping the M4 guard opt-in.

A follow-up isolated the effect of redirecting 18,951 retained calls and measured jump-cache conflicts in the two busiest tasks. [Dispatch and call-target investigation](2026-11-30-arducopter-dispatch-debug.md)

## Per-task throughput

Rates are median completed callbacks per active host second. Each percentage uses paired flights in the same block. [All 83 callbacks, counts, sampling and intervals](2026-11-30-arducopter-optimizer-fixes.csv)

| Scheduler callback | Baseline active share | Plain calls/s | Full O4 calls/s | Change | Paired 95% interval |
|---|---:|---:|---:|---:|---:|
| `Copter::read_AHRS` | 40.8% | 2,209 | 2,131 | -3.37% | -4.11% to -2.26% |
| `Copter::update_flight_mode` | 28.7% | 3,137 | 3,045 | -2.94% | -3.97% to -1.74% |
| `Copter::motors_output` | 8.7% | 10,325 | 10,078 | -2.44% | -3.14% to -1.62% |
| `Copter::run_rate_controller` | 3.3% | 27,015 | 25,440 | -5.65% | -6.79% to -4.24% |
| `GCS::update_send` | 3.1% | 18,769 | 17,643 | -8.12% | -18.07% to +2.77% |
| `Copter::update_land_and_crash_detectors` | 2.9% | 31,481 | 32,795 | +4.25% | +3.40% to +5.11% |
| `GCS::update_receive` | 1.6% | 49,228 | 45,929 | -6.69% | -7.90% to -5.57% |
| `Copter::read_inertia` | 1.5% | 59,407 | 57,684 | -3.57% | -5.29% to -1.88% |

## FirmBOLT fixes

The original Cortex-M4 release kept known direct calls in retained code aimed at original function entries. Optimized copies existed elsewhere in flash. O4 now checks the retained ELF call relocation, decodes the Thumb BL at that address, verifies the callee and displacement, and redirects eligible call sites. The release redirected 18,951 retained calls and emitted 13,055 function bodies. Computed targets and excluded peripheral functions retain their existing contracts.

Exercising those copies exposed three compiler defects.

- A load-multiple instruction overwrote registers that frame-load forwarding subsequently reused. The first broader build faulted in `AP_AHRS_DCM::get_results`. The register analysis now invalidates each destination and its aliases.
- Moving an instruction and its constant pool could make a PC-relative VFP load read a different value. An audit found 55 incorrect reads in 20 functions. Routing only `NavEKF3_core::InitialiseVariables` reproduced an estimator failure in the simulator. The corrected compiler relocates verified literal references and preserves layout when placement is uncertain.
- FirmBOLT misclassified `ldr.w pc, [sp], #4` as an unknown computed jump. Both `Copter::read_AHRS` and `Copter::update_flight_mode` ended this way. The backend now recognizes this stack return. A Cortex-M fixture checks the return and verifies that a different offset retains its conservative treatment.

| Guest instructions observed in two flights | AHRS | Flight mode |
|---|---:|---:|
| In emitted code, before the fixes | 0.37% | 0.32% |
| After call routing and literal fixes | 23.34% / 23.31% | 17.11% / 17.11% |
| After recognizing the stack return | 37.44% / 37.44% | 34.66% / 34.67% |
| All instructions observed as loads replaced with register moves, final release | 3.56% / 3.56% | 3.61% / 3.61% |

Each diagnostic flight covered 6,500 complete scheduler sweeps. Entered translation blocks were weighted by their instruction counts. An interrupted or predicated block can contribute instructions that did not retire. The final guest still executed roughly 54,850 guest instructions per AHRS update and 31,000 per flight-mode update. The original guest measured 54,685 and 31,076. A stack load rewritten as a register move still occupies a guest instruction. [Original code coverage diagnosis](2026-11-30-arducopter-coverage.md)

## scopt fixes and policy selection

The helper inliner previously stopped at QEMU wrappers that called a shared arithmetic function. It can now copy the returning path for single-precision multiply, add, subtract and divide with the captured code’s arithmetic, input and status checks. Other inputs call the original function. WHOPR can rank call sites by steady-phase invocation volume and include ties at a requested coverage threshold. Both changes affect how much host code the cache contains.

With the broader WHOPR policy, 1,231 candidate edges on the final firmware required a Cortex-M4 private guard. The guest addresses of the associated call sites accounted for 64.4% / 64.4% of direct AHRS calls and 69.2% / 69.2% of flight-mode calls in two diagnostic flights. Several translations can share one guest address. These percentages describe candidate-site reach.

The private guard now checks the live nonsecure bank, FPCCR lazy state, automatic FP context creation, and the predicate state used to build the QEMU translation key. It also checks the existing breakpoint, Thumb, IT, cached-status and target-PC conditions. A state it cannot certify returns to the captured QEMU lookup. It applies to the exact QEMU executable and layout used here. The standalone scopt TB-chaining passes still installed zero additional public links. Ordinary QEMU TB-chaining was active in all timed runs.

The dedicated guard qualification completed all five waypoints and landed. QEMU loaded 77 regions, activated 75, recorded 1,040,798 region entries and admitted 1,705,548 internal edges. The production-policy qualification activated 16 of 17 regions and admitted 1,084,117 internal edges. QEMU reports these counts for the full flight and has no per-guard hit counter.

Five balanced blocks compared four scopt policies with an interleaved plain FastDyn baseline. The four scopt arms shared the final guest, original capture, edge profile, helper counts and QEMU image. The decision used performance relative to previous scopt. Candidates needed a positive paired 95% interval to replace it. The selected pipeline was then qualified and timed in eight fresh blocks.

| scopt policy on the final firmware | Versus plain FastDyn | Versus previous scopt | Paired 95% interval vs. previous |
|---|---:|---:|---:|
| Prior helper and WHOPR thresholds | -2.29% | reference | — |
| Unrestricted scalar FP inlining and volume-ranked WHOPR | -5.97% | -3.77% | -5.05% to -2.58% |
| 12 KiB helper growth cap and volume-ranked WHOPR | -4.68% | -2.44% | -3.65% to -0.80% |
| Cortex-M4 private guard with the prior thresholds | -1.19% | +1.12% | -0.40% to +2.47% |

The guard improved the point estimate by +1.12% relative to the previous settings, with a 95% interval of -0.40% to +2.47%. The previous thresholds therefore remain the production default. Rebuilding this policy with the corrected scopt compiler reproduced the earlier cache bytes exactly.

| Same capture | All helper sites | Scalar FP sites | Calls at scalar sites | Helper growth (bytes) | WHOPR regions | Calls on emitted edges | Private return edges |
|---|---:|---:|---:|---:|---:|---:|---:|
| Prior helper and WHOPR thresholds | 17 | 0 | 0 | 1,600 | 17 | 3,225,208 | 0 |
| Unrestricted scalar FP inlining and volume-ranked WHOPR | 1,733 | 1,716 | 66,660,188 | 262,432 | 99 | 5,301,132 | 0 |
| 12 KiB helper growth cap and volume-ranked WHOPR | 81 | 80 | 33,320,530 | 12,272 | 99 | 5,301,132 | 0 |
| Cortex-M4 private guard with the prior thresholds | 17 | 0 | 0 | 1,600 | 77 | 16,318,687 | 57 |

Two separately instrumented flights on the intermediate firmware counted 63.16 million and 63.18 million invocations at 1,645 cloned FP helper sites. The fast path handled 74.48% and 74.47%. Broad inlining added 251,640 bytes across all helpers and relocated 682 public TB entry points. The 12 KiB budget relocated 44. All 35,091 original chainable slots survived both layouts. In isolation, avoiding the TCG indirect call saved about 0.24 ns for normal inputs. At the 66.87 million profiled invocations on that guest, even 1 ns per call would amount to 0.067 s across the whole training flight. The host instruction-cache cost was not measured independently. Fused multiply-add remains a shared QEMU call.

## Independent controls

On intermediate FirmBOLT `83a6f977`, eight four-arm blocks measured -2.93% (95% interval -3.86% to -1.80%) for broad scopt and WHOPR versus plain FastDyn and -3.05% (95% interval -3.82% to -2.40%) versus its ordinary warm cache. Two further four-block comparisons held the compiler inputs fixed and varied the scopt policy.

| Intermediate firmware comparison | Throughput change | Paired 95% interval |
|---|---:|---:|
| Scalar FP inlining only vs. previous scopt | -0.77% | -1.48% to -0.06% |
| Volume-ranked WHOPR only vs. previous scopt | -12.04% | -25.21% to -1.60% |
| Scalar FP inlining and volume-ranked WHOPR vs. previous scopt | -3.37% | -4.60% to -2.12% |
| 12 KiB helper-growth cap and volume-ranked WHOPR vs. previous scopt | -3.02% | -4.91% to -1.52% |
| 12 KiB cap plus measured fast-path return rate ≥90% at each site vs. previous scopt | -3.67% | -5.74% to -1.31% |

The volume-ranked WHOPR-only trial had substantial block-to-block variation. Its four paired changes were −0.83%, −2.36%, −9.67%, and −31.57%. The last block strongly affected the aggregate estimate.

Four uncached blocks compared several retained-call routing policies with the original guest. With call routing disabled the change was -1.34% (95% interval -2.39% to +0.16%). Routing only to frame-optimized leaves gave -2.78% (95% interval -4.43% to -1.10%), and routing all eligible calls gave -2.84% (95% interval -3.28% to -2.40%). On that guest, AHRS issued 155 same-page direct calls per callback versus 265 originally. A separate comparison preserved original same-page calls and measured -3.28% (95% interval -5.90% to -0.88%) versus the original guest. The same-page test did not establish how much of the slowdown came from TB-chaining.

Two more FirmBOLT changes stayed experimental. Supplying 57 recovered scheduler wrapper roots let FirmGraal inline 23 sites in 12 callers. Its four-block effect versus the final guest was +3.32% (95% interval -1.33% to +10.38%), with one pair responsible for most of the estimate. Extending call routing to the retained copies of moved callers increased the number of redirected calls to 35,296 and raised optimized coverage to 46.62% of AHRS and 48.79% of flight mode in a diagnostic flight. Its first four pairs gave +1.24% (95% interval +0.33% to +2.16%). Its four independent repeats gave -0.16% (95% interval -1.83% to +1.53%). Across all eight pairs the change was +0.53% (95% interval -0.65% to +1.59%).

## Reproduction and limits

The selected firmware SHA-256 is `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`. The input snapshot is `sha256:16ce24b53cf736cc206179a478f3865b3c8592b81dd81ea0e710dfd04f670ff6`. Its 52,911 TBs were trained with 3,041,355,813 dispatches and zero dropped edges. The selected cache is `sha256:49dcb60ebaedd8ae3df1bd537b81cf6c3fe54a3b5518bb5022eb6cdb7f860ccf`. Each cache passed its manifest checks and every warm flight verified a restore. [FirmBOLT compiler](https://github.com/boardrunner2049/firmbolt/commit/dafb95c4162b39121754b080e3f5c6a0e29a81c9). [scopt compiler](https://github.com/boardrunner2049/FastDyn/commit/af54b54df1108451c945a5f3411dceec88faa07b).

The eight-block comparison counted 6,879,382 callback completions. Rates exclude idle time and interrupt handlers. The fixed mix uses the plain guest’s callback invocation counts in each block. Intervals resample paired blocks 10,000 times. 82 callbacks contributed 99.99989% of active callback time. The 3.5 and 7 µs sampling targets gave -2.23% and -4.14%, respectively, for the selected pipeline versus plain FastDyn. The experiment covers one firmware image, one mission and one host. Intervals for individual callbacks are descriptive and do not adjust for multiple comparisons. [Per-task timing procedure](../firmware/arducopter/README.md#per-task-service-throughput)

FirmBOLT passed 60 focused tests, including native Cortex-M execution. The scalar helper paths matched QEMU result bits and full floating-point status in 114,528 cases. Against the actual machine code for QEMU’s `arm_get_tb_cpu_state`, the new context guard accepted 192 of 4,096 tested states. Every accepted state had the expected key. It conservatively declined 600 additional matching states and rejected all mismatches. The scopt run passed 100 focused tests with one skip. In an isolated dependency environment, the full unit suite passed 2,017 tests, skipped 496, and failed the same 24 test identifiers as its parent.
