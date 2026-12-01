# ArduCopter sealed replay and instruction-count deadlines

An instruction-count deadline could cause sealed FastDyn to select a different translation block (TB) than the caller requested. A focused Cortex-M4 test reproduced a two-instruction request returning a seven-instruction TB, a one-instruction TB missing from the host recovery index, and an ordinary lookup returning a one-instruction TB after a deadline lookup. ArduCopter profiles found the same combination of long and short TBs at hot guest addresses. This report covers the builds that exposed the defect. [Deadline fallback and TB publication](https://github.com/boardrunner2049/qemu/blob/2b5619773b276a35d01331c65efa93fdf4c5f0d7/tcg/supercache.c#L4279) · [QEMU TB identity](https://github.com/boardrunner2049/qemu/blob/2b5619773b276a35d01331c65efa93fdf4c5f0d7/accel/tcg/tb-maint.c#L53)

## Four paired mission measurements

Eight ArduCopter AUTO missions reached waypoint five and landed. All used the same QEMU executable and plugin, FirmBOLT guest, O4-IRQ helper-profiled scopt output, four-partition WHOPR, immutable firmware, shift-4 instruction counting, live IRQs and disabled direct-call optimization. Within each pair we measured callback invocations per active host second, holding each task’s invocation count at the ordinary flight’s count. The orders were sealed/open, open/sealed, open/sealed and sealed/open. Both diagnostic flights activated all 14 WHOPR regions. [Mission and observer](../runner/arducopter_tasks.py) · [All per-task estimates](2026-12-01-arducopter-sealed-deadline-tasks.csv)

| Comparison | Pair 1 | Pair 2 | Pair 3 | Pair 4 | Fixed-mix gain | 95% paired t interval |
|---|---:|---:|---:|---:|---:|---:|
| Sealed full cache vs ordinary hot-only O4 | −8.52% | −8.53% | +6.15% | −8.01% | **−4.93%** | **−15.42% to +6.87%** |

The interval uses a t distribution on four paired log throughput ratios. Eighty-two of 83 callbacks contributed data in every pair. The third sealed flight retained 7,731 of 8,221 scheduler ticks. Sampling gaps affected 472 of its 490 rejected ticks. All four blocks contribute to the estimate. Maximum vCPU runnable-queue delay was 0.07% of the observation window. The two callbacks with the largest ordinary active-time shares, `Copter::read_AHRS` (40.9%) and `Copter::update_flight_mode` (28.1%), changed by −5.65% and −5.20%, respectively. Both per-task intervals include zero. [Quantities and intervals for each callback](2026-12-01-arducopter-sealed-deadline-tasks.csv)

## Which native code executed

Three additional instrumented flights sampled the host instruction pointer while a scheduler callback was running on ArduCopter’s main thread outside interrupt handling. The same cadence and random seed were used in all three. A second observer measured task cost on another CPU. These flights compare code paths. The four paired mission blocks above supply the throughput interval. “Full” adds 1,977,830 producer records in front of the same 53,571 optimized records. The open full-cache and strict sealed flights started from the identical 2,031,401-record file. [Per-category counts and task-weighted costs](2026-12-01-arducopter-sealed-deadline-activity.csv)

| Observation | Open, hot O4 | Open, full cache | Sealed, full cache |
|---|---:|---:|---:|
| Active callback instruction-pointer samples | 9,083 | 8,824 | 9,400 |
| Within `helper_lookup_tb_ptr` | 35.65% | 37.17% | 35.04% |
| Within optimized public TBs | 33.33% | 32.56% | 30.77% |
| Within producer one-instruction TBs | 0 | 0 | 449 (4.78%) |
| Within producer TBs with multiple guest instructions | 0 | 0 | 44 (0.47%) |
| Additional public TBs generated during flight | 4,404 | 1,834 | 0 |
| Deadline fallbacks recorded by QEMU | 0 | 0 | 13,416 |
| Fixed-mix callback throughput relative to open hot O4, diagnostic only | reference | +3.56% | −0.90% |

All 449 samples in producer one-instruction TBs came from records with ordinary, uncapped flags. For 189 samples across 155 guest PCs, the hot cache also contained a longer TB matching the guest PC, flags, translation context and both physical page addresses. The source-level and small-fixture evidence explains how one such TB could be selected for later ordinary dispatch. A sampled native PC alone cannot distinguish a legitimate short deadline from a later ordinary lookup that reused the short TB.

The three conditions had 47 callbacks with host-PC samples in every flight, covering at least 99.69% of fixed-mix callback cost. Using ordinary hot-only task counts, one-instruction producer code accounted for 4.82% of ordinary-equivalent active time under sealed replay and 0% in the same-file open control. The lookup helper body accounted for 35.68%, 35.79% and 35.33% in the three conditions. These are exclusive sampled costs. Some work in the shorter TBs replaces work that would have run in longer TBs. The 4.82% measures exposure to the fallback, and the corrected flights measure how much throughput changes. [Task-weighted costs and pooled sample shares](2026-12-01-arducopter-sealed-deadline-activity.csv)

## Reproduced failure and build chronology

The sealed fallback looked for a one-instruction record after clearing the guest instruction-count limit from the lookup key. It then admitted the chosen TB using that ordinary key. QEMU’s TB hash treats matching translation state and physical pages as equal regardless of guest instruction count. The fixture used a one-instruction record and a seven-instruction record with the same ordinary key. Two activation orders exposed three consequences. [Sealed lookup and publication](https://github.com/boardrunner2049/qemu/blob/2b5619773b276a35d01331c65efa93fdf4c5f0d7/tcg/supercache.c#L4279) · [Hash insertion and duplicate handling](https://github.com/boardrunner2049/qemu/blob/2b5619773b276a35d01331c65efa93fdf4c5f0d7/accel/tcg/tb-maint.c#L1036)

| First lookup | Later query | Observed result |
|---|---|---|
| Ordinary | Deadline of two instructions | Lookup returned the already registered seven-instruction TB. |
| Ordinary | Same deadline again | Lookup returned the one-instruction TB. Its host-PC interval was missing, and both unwind and guest-state restoration failed. |
| Deadline | Ordinary | The one-instruction TB occupied the ordinary key. Subsequent ordinary lookups returned the short TB. |

The mission data above uses QEMU SHA-256 `5319264d4ccdc1477c16f52662a4c54bce5f43412f5a3bf7d5c3044fd6da960f` and hot scopt artifact `56e8b255c36d59eac012802365b7978bba0882761854dbebcf2f066c14761c44`. The direct-call option stayed off. An earlier qualification with that option enabled exposed a separate startup fault when the SC7 loader read a marker before mapping the native arena. Reading the validated cache record corrected that fault. The focused deadline test subsequently reproduced the independent TB-identity defect. This chronology matters when interpreting preliminary speedups and when selecting a release for a new comparison. [SC7 startup correction](https://github.com/boardrunner2049/qemu/commit/9e20bcf5dd7656687811ba0400faa66a7fe8cb64) · [Per-flight measurement and analysis commands](../firmware/arducopter/README.md)

## Corrected deadline behavior

QEMU now checks that a bounded TB fits the remaining instruction budget. The one-shot path preserves its host-PC recovery interval, keeps the ordinary dispatch key available to the normal TB, and suppresses incoming and outgoing chains for that execution. The regression fixture exercises both activation orders, the single-record case, flush behavior, and recovery. The corrected executable completed separate fail-closed ArduCopter qualification flights for the direct-call-off and direct-call-on producers. The producers certified 1,977,881 and 1,977,661 public records, respectively, against QEMU SHA-256 `4e21c9bb42732616be07b580f92cc7bb1015c7852ac41007586711365083b390`. These are pre-O4 correctness flights. After O4, the off/on full caches validated 2,030,943 and 2,030,862 public records and completed separate five-waypoint qualification flights. Both compiler receipts selected 17 native helper inlines and 14 WHOPR regions. All 14 regions activated on each arm. The direct-call-on qualification installed 1,146 marked links and excluded zero regions. [Deadline fix](https://github.com/boardrunner2049/qemu/commit/5f3b9a2237ceb88fc7fcca8083d7ae98be96107b) · [QEMU regression fixture](https://github.com/boardrunner2049/qemu/blob/86be4f24f3bdbc8011655145a97a6e290bcda228/tests/tcg/arm/test-sealed-icount-deadline.py)


After the corrected five-arm timing campaign, three additional flights repeated the original sampling protocol with direct-call chaining off. The full-cache open and sealed arms started from identical bytes. The fixed-mix attribution covered 45 callbacks with RIP samples in all arms, accounting for at least 99.73% of callback active time. All 83 tasks contributed to the diagnostic throughput estimates. [Corrected host-PC counts and task-weighted costs](2026-12-01-arducopter-sealed-deadline-corrected-activity.csv)

| Corrected-build observation | Open, hot O4 | Open, full cache | Sealed, full cache |
|---|---:|---:|---:|
| Active callback instruction-pointer samples | 8,532 | 8,544 | 8,432 |
| Samples in producer one-instruction TBs | 0 | 1 (0.012%) | 2 (0.024%) |
| Samples in producer TBs with multiple guest instructions | 0 | 0 | 0 |
| Within `helper_lookup_tb_ptr` | 35.42% | 36.77% | 37.20% |
| Additional public TBs generated during flight | 4,480 | 1,743 | 0 |
| Deadline fallbacks recorded by QEMU | 0 | 0 | 7,525 |
| Fixed-mix throughput relative to open hot O4, diagnostic only | reference | −0.49% | +1.94% |

The corrected sealed flight spent 2 of 8,432 samples in producer singletons, compared with 449 of 9,400 on the earlier build. Among them, **one** sample now had a longer optimized TB with the same full QEMU key, compared with **189** previously. The deadline path still serviced 7,525 bounded requests. The focused regression test verifies the selected TB, its host interval and state recovery. The paired five-arm study supplies the speed estimate. Within that corrected study, adding sealed replay with direct-call chaining off changed throughput by **+1.78%** (95% paired t interval **−1.79% to +5.47%**). A single diagnostic flight per condition cannot establish how much of that difference came from the fix. [Corrected QEMU regression test](https://github.com/boardrunner2049/qemu/blob/86be4f24f3bdbc8011655145a97a6e290bcda228/tests/tcg/arm/test-sealed-icount-deadline.py)
