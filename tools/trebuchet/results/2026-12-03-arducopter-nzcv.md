# ArduCopter floating-point condition flags and the QEMU translation flags

In a capture of the training mission with the ordinary SuperCache, 692 native call sites invoked `scopt_spec_helper_cpsr_write_a2_i32_f0000000` 22,219,067 times. All 692 mapped to the guest instruction `VMRS APSR_nzcv,FPSCR`, which copies the four floating-point condition flags to the integer condition flags. The complete helper profile had 396,582,184 events. The captured QEMU helper writes the condition flags and tail-calls `arm_rebuild_hflags` to refresh QEMU’s cached translation flags.

## Cortex-M4 component measurements

The candidate redirected the specialized helper’s final jump to QEMU’s existing M-profile rebuild entry. This removes the selection between ARM profiles. Both paths calculate the new translation flags from live state. The released binary and the candidate have the same code layout. The executable difference is in the existing jump displacement.

Each comparison used twelve paired runs with the helper specializer enabled and twelve control pairs with it disabled. Each run warmed up for 100,000 iterations and executed 12 million checked VMRS iterations. The endpoint is guest loop iterations per QEMU process CPU second. Intervals are paired 95% t intervals on log ratios.

| Change | Median control time per iteration | Median candidate time per iteration | Throughput change | Specializer-disabled control |
|---|---:|---:|---:|---:|
| Select the M-profile rebuild directly | 17.76 ns | 17.59 ns | +0.65% [−0.75%, +2.08%] | +0.15% [−0.30%, +0.61%] |
| Diagnostic loop with the entire rebuild omitted | 17.40 ns | 11.04 ns | +57.79% [+56.14%, +59.45%] | +0.14% [−0.33%, +0.61%] |

The expensive part on this loop is the live flag calculation. A separate IRQ fixture invalidated the cached flag words before calling either complete rebuild. The two paths produced identical results on all 278 calls across thread mode and IRQ mode. Omitting the rebuild can leave stale values in use. The project already records a concrete snapshot-restore case involving the interrupt controller. [Source analysis of the translation flags and snapshot restoration](../../scopt/docs/design/helper-inlining-design.md).

## Calls during the full O4 mission

The first instrumented flight used the sealed, immutable O4 ArduCopter artifact with WHOPR, helper specialization and broad memory-call TB-chaining. All 14 WHOPR regions activated and the mission landed at waypoint five. Probes at 845 ordinary-capture public call sites covered all 692 that had hits in training. Those probes observed 62 invocations before mission start and 76 from mission start to landing, all inside scheduled callbacks. Both cached translation-flag words had identical before/after values at every observed call.

The first probe matched occurrence-numbered scopt unit IDs across two caches. Sealing prepends coverage records, which can change the occurrence number of an otherwise identical translation. In 647 of 691 hot source units, the probe attached to an older copy. Those 647 units accounted for 22,218,939 training calls. For example, at guest PC `0x08012ee4` both records contained the same 14 guest instructions. The probe attached to sealed slot 1,916,390. FastDyn’s latest-first index selected slot 1,981,097. The earlier count understated execution in the final artifact.

The corrected probe scanned all 2,030,911 public records in the sealed artifact and decoded the native instruction and its target pool entry in each matching record. It instrumented all 3,864 calls to this specialized helper. There were zero pooled addresses for the generic helper in the scanned arena. The corrected flight activated all 14 WHOPR regions and landed at waypoint five.

| Corrected diagnostic window or task | Observed calls | Changes to the two cached flag words |
|---|---:|---:|
| Before mission start | 10,624,395 | 0 |
| Mission start through landing | 12,169,686 | 0 |
| Inside scheduled callbacks during the mission | 10,978,923 | 0 |
| └ `Copter::update_flight_mode` | 4,624,012 | 0 |
| └ `Copter::read_AHRS` | 3,838,708 | 0 |
| └ `Copter::motors_output` | 1,304,576 | 0 |
| └ `Copter::run_rate_controller` | 825,058 | 0 |

In the corrected mission window, the 620 additional call sites in multi-instruction, default-count records accounted for 12,168,945 calls. The original 845 probes accounted for 50 calls on this flight, other single-instruction records for 33 and limited-count records for 658. Across startup and mission the corrected probe observed 22,794,081 calls, compared with 22,219,067 in the separate ordinary-cache training flight. The large discrepancy in the initial comparison came from matching the wrong native bodies across captures.

This was an instrumented execution census. It gives a workload basis for investigating a faster rebuild that retains the required live-state semantics. Whole-mission throughput for such a change has yet to be measured.

A separate audit compared the appended record descriptors and native code and search bytes with their source artifacts in all four memory/packed configurations and both earlier single-load configurations. Every checked body matched at its expected address. The published memory, packed and single-load chaining candidates, and all 714 floating-point chaining candidates in each of the four configurations, resolved to their intended winning translations. The cross-cache occurrence mistake was specific to the first NZCV diagnostic. [scopt unit identity](../../scopt/scopt/ids.py) · [Sealed-composition regression fixture](../../scopt/tests/unit/test_layer_sealed_firmware.py).

## Can an earlier rebuild in the same TB cover a later VMRS?

Only one pair of guest instructions qualified for further analysis. In `EKFGSF_yaw::correct`, the VMRS at `0x080a12ee` completes its rebuild before any path from the TB entry reaches the VMRS at `0x080a131a`. In ordinary-cache training, the second instruction ran **6,160 times, or 0.027724% of all 22,219,067 NZCV calls**. This is the maximum number of rebuilds that this specific same-TB rule could omit in that training run. The full O4 flight grouped its counters by translation class and task, so a separate count for this pair is unavailable.

The audit decoded each of the 3,864 native calls in the sealed artifact, resolved each call's actual pool target, and followed native branches from the public TB entry. Only three of the 3,861 matching records contained two calls. Two records began at guest PC `0x080a12ae` and one at `0x080a12de`. Each represented the same guest pair and shared one pool slot between its two instructions. In all three, removing the first call from the native control-flow graph made the second unreachable from entry. The other 49 distinct helper symbols seen on paths to an NZCV call comprised 41 floating-point helpers or their specializations and eight scalar memory helpers. None guarantees a translation-flag refresh on normal return.

Eight floating-point calls lie on the paths between the two VMRS instructions. Conditional divide and square root rejoin before the second instruction. The paths also include multiply, three fused multiply-adds, subtract and compare. Eight intervening native stores write only the guest floating-point registers. The compare helper also writes FPSR and floating-point status, and fused multiply-add can call a dynamically resolved host `fmaf`. Using the earlier rebuild would require proving that these paths preserve every input to the live translation flags. Given the training bound, the study stopped before adding an optimization or running a timing comparison.
