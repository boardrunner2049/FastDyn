# SCOPT regression investigation

Four ArduCopter callbacks lost throughput on the published Cortex-M4 public O4 cache. All four losses also occur on the snapshot taken before the first offline compiler pass. On Cortex-M3 Compute, the confirmed regression in compiler work came from resolving unactionable host calls and repeatedly traversing large values in the Python JSON encoder. The compiler change preserves the published cache byte for byte.

## Where ArduCopter loses time

The table compares public O4 with ordinary warm dispatch on the same ArduCopter release, with open dispatch on both arms. Throughput is the reciprocal of sampled active host time per invocation. Negative values mean the callback took longer. The last column weights the additional time by the callback's share of ordinary callback work, at fixed call counts.

| Callback | Throughput change, paired 95% interval | Slower flight pairs | Holm-adjusted p | Added callback work, percentage points |
|---|---:|---:|---:|---:|
| Precision landing | −20.84% [−24.11%, −17.43%] | 14/14 | 0.0100 | 0.0256 |
| Inertial-sensor periodic | −17.93% [−21.64%, −14.04%] | 14/14 | 0.0100 | 0.0176 |
| Beacon update | −14.20% [−19.17%, −8.91%] | 13/14 | 0.0356 | 0.0104 |
| Motor-arm check | −13.92% [−17.91%, −9.73%] | 13/14 | 0.0188 | 0.0013 |

The four losses together add about **0.055 percentage points** of ordinary active callback work. Across all 82 matched callbacks at fixed ordinary invocation counts, the archived public O4 cache gained **1.52% [+0.73%, +2.32%]**. Each estimate uses 14 pairs from three experiments on the same two caches. Both flights in each pair were ready before AUTO, reached mission item five and landed. The inventory includes all 82 callbacks with calls and samples in every pair. The watchdog status-text callback had observations in only 11 pairs. Intervals use the paired log throughput ratios, with a two-sided exact sign-flip test and Holm correction across all 82 callbacks. The intervals in the table are individual 95% intervals. The 14 pairs quantify repeatability for these particular caches. [All callback estimates, cohort effects, samples and call counts](2026-12-14-scopt-regression-callbacks.csv)

Notification updates lost 7.62% (adjusted p = 0.0598). GCS send changed −1.12% [−2.55%, +0.34%]. The filter callback was sparsely sampled and changed sign between cohorts. These estimates do not establish additional reproducible losses. None of the callback timings measures a missed flight deadline.

## Which stage introduces the losses?

Four blocks within the 14-pair data set included a third arm using the optimized configuration's unedited input cache. Producer options and immutable restore were identical between that arm and its public O4 output. Each block used the same observer seed and sampling interval. All twelve flights were ready before AUTO.

| Callback | Unedited input vs ordinary warm | Public O4 vs its unedited input |
|---|---:|---:|
| Precision landing | −25.4% [−29.8%, −20.7%] | +2.2% [−7.7%, +13.1%] |
| Inertial-sensor periodic | −16.6% [−27.1%, −4.6%] | +1.2% [−10.5%, +14.5%] |
| Beacon update | −12.1% [−21.9%, −1.1%] | +0.9% [−16.0%, +21.2%] |
| Motor-arm check | −15.2% [−24.7%, −4.4%] | +0.1% [−6.1%, +6.6%] |
| All matched callbacks at fixed ordinary call counts | +1.5% [−1.7%, +4.8%] | +0.4% [−2.9%, +3.9%] |

For a concrete example, set ordinary warm precision-landing throughput to 100. On the four blocks with all three configurations, the cache supplied to SCOPT already scored 74.6. O4 then improved that cache by an estimated 2.2%, bringing it to about 76.2 on the same scale (74.6 × 1.022). These are normalized rates, not literal invocation counts. The final result is about 23.8% below ordinary warm even though the offline edits moved the estimate slightly upward. The 14-pair estimate of −20.8% uses the larger sample.

The unedited input is sufficient to reproduce each loss. The offline edits have small point estimates here, with uncertainty large enough to allow effects in either direction. The M4 public compiler applied 24 host-helper inlines over 50,674 public TBs. Return specialization, return chaining and static chaining each emitted zero edits because this release lacks a qualified guard for live M-profile floating-point state. Private guards from another native executable have a different binary binding. Supporting these public exits requires a layout bound to the release, a verified predicate covering both FP banks and secure CONTROL, and tests of lazy FP state, interrupt transitions and instruction-count deadlines. This is a separate optimization opportunity. [Earlier release controls](2026-12-14-arducopter-lookup-reduction.md)

## Independent captures and runtime controls

The four-way experiment trained separate caches with direct guest-call TB chaining and native helper specialization independently on or off. Each configuration had a cold and a warm training flight on the same release executable, plugin, firmware and TOML. Four counterbalanced blocks then ran all four caches with immutable firmware and open dispatch. Every capture and all 16 timed flights were ready before AUTO. The captured helper flag and runtime signature were verified. The direct-call configurations installed 876–912 links per flight. The other configurations installed zero. The only offline operation was preserving and replaying the original cache. Each percentage below compares against the fresh generic control.

| Callback | Direct calls only | Helper specialization only | Both |
|---|---:|---:|---:|
| Precision landing | −10.7% | +0.1% | +0.2% |
| Inertial-sensor periodic | +0.2% | −8.6% | +5.1% |
| Beacon update | −22.5% | −30.4% | +4.7% |
| Motor-arm check | −19.1% | −12.0% | −7.9% |
| All matched callbacks | −0.3% | −1.8% | −2.8% |

Beacon updates lost throughput on both single-option caches, with individual 95% intervals of [−26.4%, −18.5%] and [−36.7%, −23.5%]. Enabling both gave +4.7% [−3.2%, +13.2%]. Across all matched callbacks the both-on interval was [−10.2%, +5.2%]. Each combination used one trained cache, so differences in the coverage and placement of the captured TBs accompany the feature settings. Replaying each cache four times cannot remove that ambiguity.

A second, independently trained pair used both features off or both on, with the same release executable and firmware. Four new paired blocks gave +12.9% [+6.7%, +19.5%] for precision landing, +21.5% [+2.8%, +43.6%] for inertial-sensor periodic, +0.1% [−9.8%, +11.0%] for beacon, and +22.0% [+4.3%, +42.8%] for the motor-arm check. Aggregate matched callback throughput changed +0.75% [−2.83%, +4.45%]. All eight flights were ready. This campaign used a different pinned flight/observer CPU set, so its estimates apply within that campaign. Taken together, the data rule out a general claim that enabling both options causes the four historical losses. [Block effects and 95% intervals](2026-12-14-scopt-regression-contrasts.csv)

The restore-policy control replayed the exact archived ordinary cache on the original board configuration. In four ready pairs, checked restore performed 40,165–40,349 guest hash checks per process. Immutable restore performed zero. The aggregate gain was +2.35% [−4.33%, +9.50%]. The four callback estimates were +4.4% (precision landing), +2.7% (inertial sensor), +4.5% (beacon) and −2.0% (motor arm). All four intervals included zero. Switching restore policy on the same bytes did not reproduce the archived pattern.

**Changing the trained cache alone reproduced a precision-landing loss.** I captured two more caches with identical options (both enabled), TOML, firmware, QEMU, plugin, CPU affinity, capture procedure and restore policy. Each was trained by one cold and one warm ready flight. The two caches had the same runtime signature, and held 51,152 and 50,878 records. In four paired blocks, precision landing on the second cache was slower each time, by 17.6%, 5.4%, 23.0% and 27.4%. Its paired estimate was **−18.8% [−32.3%, −2.6%]**. Beacon changed +18.5% [−0.7%, +41.3%], motor arm −21.5% [−39.2%, +1.4%], and inertial-sensor periodic +9.2% [−7.9%, +29.4%]. These are individual intervals. The control demonstrates capture sensitivity with the options held fixed. It does not identify a universal loss on recapture.

Across the four new timing experiments, all 40 completed flights were ready before AUTO and reached mission item five. The minimum retained scheduler-tick fraction was 98.88%. The maximum vCPU run-queue wait was 1.68% of the sampled window. Seeds, sampling intervals, cache hashes, core assignments and runtime counters are recorded per flight. [Flight receipts](2026-12-14-scopt-regression-flights.csv)

## What changed in the native code?

I matched normal instruction-count TBs by guest PC, execution flags, CS base and guest size against symbols in the **loaded FirmBOLT ELF**. In the bodies of the four affected callbacks, all 21 unambiguous matched TBs had the same decoded instruction mnemonics, explicit operands and resolved call targets after accounting for references within the TB record. This covered six precision-landing TBs, two inertial-sensor TBs, five beacon TBs and eight motor-arm TBs. Every one of the 21 started at a different offset within its host page in the archived optimized input. This comparison covers the captured native body, before runtime link installation. Interrupt-limited TBs, indirect guest callees and unmatched records remain outside its scope.

Across five callback bodies (including notification) and their immediate static callees, the archived caches shared 151 unambiguous normal-count TBs. Six changed their call and exit sequence. One in `AP_HAL::millis()` and five in `AP_Arming_Copter::arm()` replaced a call to `helper_lookup_tb_ptr` with the direct exit. The fresh specialization-only capture preserved the decoded mnemonic sequence and call targets on all 145 TBs matched with its generic control. These checks distinguish the callback bodies from changes in their callees, cache placement, coverage and incoming chains. They do not measure which path was hot. [Matched native code by function](2026-12-14-scopt-regression-native.csv)

## What remains to fix

Use independent cold/warm captures as the replication unit when deciding whether to change an option. Repeatedly timing a single pair reproduced the historical loss very precisely while missing the variability introduced during training. Keep both available execution contexts in the sealed index and retain direct lookup on dispatch. The observed losses require neither a linear scan nor a global change to helper specialization or direct calls.

For a production change, the unresolved question is **which property of the captured image changes callback time**. In the fixed-option recapture control, all 145 matched normal-count TBs in the five bodies and immediate static callees kept their mnemonic sequence, call targets and static exits. Only 28 kept the same page offset. Coverage and the links actually installed also varied. A placement-only test can move selected relocatable public TBs within one snapshot, preserving context keys, record coverage, direct exits and helper bindings. Verify the relocated branches, replay the mission and record callback-scoped TB entries and link hits. A repeatable placement effect would justify changing layout. A change in incoming routes or missing hot TBs would instead point to capture coverage or chaining. Hardware cycle counters were unavailable on this host (`perf_event_open` returned permission denied), so an instruction-cache or branch-predictor cause remains unverified.

## Why the earlier guest-inlining regression occurred

A direct TB-to-TB chain skips lookup entirely. On Compute, SCOPT previously formed private regions after the public chaining passes. Its profitability estimate used the earlier profile and missed the new incoming public chains. QEMU then refused ordinary incoming chains to the private entries. On one input, two hot targets in `prvText` each returned to the main loop 44,842 times. Allowing incoming chaining for diagnosis reduced those counts to one each on identical cache bytes. Removing guest inlining gained 1.91% [+1.42%, +2.23%] across eight independent held-out blocks. In legacy sealed Libbench, one formatting region also displaced a public return chain, adding one successful lookup per operation in the diagnostic trace. Removing that single region gained 4.40%. Commit `6479f249` leaves guest firmware inlining to FirmBOLT. [Private-region and chaining measurements](2026-12-14-warm-cache-throughput.md)

## Compute and compiler cost

On the 1,091-TB Compute capture, the original compiler resolved native callees even in TBs with no profiled call eligible for inlining. It also fed large canonical analysis values through the Python JSON iterator. The fix filters captured call offsets and guest PCs before native resolution, and hashes bounded portions of the same canonical encoding through the native JSON encoder. Baseline full builds took 93.7 and 95.2 seconds, including 63.4 and 64.3 seconds in host inlining. The final build took **78.7 seconds**, including **47.4 seconds** in host inlining. Two intermediate same-core runs took 75.0 and 77.2 seconds. The final trial and baselines used different pinned cores. M4 compiler time was not measured.

The native-stage and published caches, pass edits, outcomes and detailed diagnostic digests matched the baseline. The final three held-out replays matched all 48 expected words. The focused tests passed 77/77. Earlier Compute timings found +13.9% [+8.1%, +21.2%] public O4 throughput versus ordinary warm across six held-out blocks. An independent ten-block ablation gave −2.4% [−6.0%, +1.3%] for the three host-helper inlines taken together. Their incremental runtime value remains uncertain. [Earlier throughput campaigns](2026-12-14-warm-cache-throughput.md)

Strict sealed Compute was measured separately on the same unedited coverage cache and Cortex-M3 QEMU in both arms. Across eight balanced blocks and three inputs, sealed throughput rose **3.73% [+3.40%, +4.07%]**. All 48 runs matched all 16 expected words per invocation. Sealed appended zero TBs in every run. Open replay appended 1,099 TBs in every run. This comparison includes the cost of different TB admission and translation behavior. It does not isolate the cost of one dispatch lookup or qualify a composed O4 cache. [Per-input times and admission counts](2026-12-14-scopt-regression-sealed.csv)


## Runtime identities and startup

The flight timings use Cortex-M4 release QEMU `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f` and firmware `d40074bccdeacdf3996d53617b7fd70ee174bcdb64ac149d118a71b7517701e8`. The sealed Compute timing uses Cortex-M3 QEMU `602e5e1b270e4e2274b5d5e28eda0c9bf8af54cb4b2669cc9bb00989ef77b1b3`. A separate M4 launch with that Compute binary completed generic cold and warm flights. Enabling its M3-specific helper catalog correctly refused the realized M4 at startup. There is no M4 specialization timing for the Compute binary.

Two both-on launches exited on SIGSEGV after FMU initialization, before the first simulation-clock marker. One occurred in the four-way release experiment and one in the recapture control. Each passed on retry with its original cache. Neither failed launch produced a timing sample. This is a separate, unresolved reliability issue. A prior release investigation identified a plugin-address placement race, but these launches did not record the mappings needed to attribute their crashes. Collect the mapped plugin address and faulting host PC on a failing startup before selecting a fix. [Earlier plugin startup investigation](2026-12-03-supercache-plugin-layout.md)

## Test-suite findings

The full SCOPT suite in the pinned benchmark environment now has **2,461 passes, 699 skips and 26 failures**. All 26 also failed on the unmodified compiler. One baseline test incorrectly counted every `QEMU_SC_` variable as contamination when the launcher intentionally preserved `QEMU_SC_STABLE_PLUGIN_LAYOUT=1`. Its two cases now check the specific variable names both with and without stable placement enabled.

Of the remaining failures, 23 exercise earlier compilation and audit expectations following the split in commit `91a15df7a`. Two host-fixture tests detect stale source pins or overlays against the QEMU gitlink. One compiled-launch test fails during import in the SCOPT-only environment, which lacks FastDyn's runtime dependencies. That test and the rest of its file passed in the full FastDyn environment, alongside both launcher-environment cases (seven tests total). The full FastDyn environment uses supported Click 8.1, which merges test-runner stderr into stdout by default. Seven training-phase checks failed while accessing stderr under that version. The test fixture now requests separate streams on Click 8.1 and uses the default on newer versions. Both the pinned CLI and FastDyn environments pass the affected tests. The full rerun with FastDyn dependencies has **2,462 passes, 699 skips and 25 pre-existing failures**. The remaining failures are the 23 audit expectations and two fixture failures. [Launcher environment test](../../scopt/tests/unit/test_wp26_harness.py)
