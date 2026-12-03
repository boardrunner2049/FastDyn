# Direct TB chaining for unconditional cross-page branches on ArduCopter

Seven pairs met the registered timing and host-quality gates. The fixed-mix task-throughput change was **+0.52% [−0.40%, +1.45%]**, with exact two-sided paired sign-flip p = 0.172. Broad memory chaining alone was selected as the baseline for the following study. [Qualified results and measured transfers for all 83 tasks](2026-12-03-arducopter-direct-b-qualified-tasks.csv)

The 12 original pairs measured **+0.06% [−1.29%, +1.43%]** in fixed-mix task throughput when scopt replaced the next-TB lookup after a verified unconditional off-page Thumb branch. The exact two-sided sign-flip p-value was 0.941. Both arms ran the same five-waypoint ArduCopter mission using the selected broad memory-chaining O4 cache, FirmBOLT, WHOPR, and helper specialization and inlining. The candidate enabled `--chain-direct-b`. Each pair used the same observer cadence and random seed. [Per-task results for the original flights](2026-12-03-arducopter-direct-b-tasks.csv)

The native cache audit matched all 53,215 public translation blocks and all 14 private WHOPR regions. The pass changed 454 public sources identified from 1,450,711 training hits. Of the 454, 387 retained their original hot entry address and 67 moved to a new entry. A real Cortex-M4 branch fixture counted 124 warmed transfers, one cold exit and 63 matching interrupts. The selected control hot artifact was `9e3b02d45bbd0a6d170acb63e0fc99635a0cdefb28ec662640459300e4918c3d` and the candidate was `acee846e6f028a695fd2fd2ab1a10081dd28e71ce944f801ac7f9c47750a1152`. [Pass semantics and eligibility](../../scopt/docs/O4.md)

| Original paired comparison | Pairs | Throughput change | Paired 95% interval |
|---|---:|---:|---:|
| All original flights | 12 | +0.06% | −1.29% to +1.43% |
| 3.5 µs polling | 6 | +0.59% | −0.53% to +1.73% |
| 7 µs polling | 6 | −0.47% | −3.42% to +2.57% |
| Reference runs first | 6 | +0.70% | −0.76% to +2.19% |
| Candidate runs first | 6 | −0.58% | −3.32% to +2.24% |

The endpoint holds task call counts at their reference values in each pair and uses a geometric mean of ratios. All 24 original flights reached waypoint five and landed. The fixed mix covered 82 of 83 tasks. Minimum original tick retention was 98.47%. The registered timing-quality comparison retains matched pairs with at least 99% tick retention and acceptable host pressure. Replacements use the same cadence, seed and arm order.

`AP_Scheduler::update_logging` was the only original task with a wholly negative unadjusted interval. It measured −21.16% [−32.94%, −7.30%]. Each flight called it twice, giving 24 calls per arm and 0.00087% of reference callback time. Walking the recorded call and return edges from its guest entry reached 375 TBs in 86 call contexts, including zero changed TBs. Three blocks had no recorded direct successor. The Holm-adjusted p-value was 0.360 across 82 measured tasks. Its sparse samples and absent exposure on recorded paths limit attribution to the branch optimization.

## Paired result and workload coverage

Blocks 1, 3, 5, 7, 10, 11 and 12 supplied complete qualifying pairs. All six pairs at 3.5 µs qualified, yielding +0.59% [−0.53%, +1.73%]. One pair at 7 µs qualified and measured +0.09%. Blocks 2, 4, 6, 8 and 9 reached the eight-attempt cap with at least one arm below 99% tick retention. The last attempts of blocks 6, 8 and 9 also missed a host-quality threshold. Qualification retained 82 common tasks, at least 99.12% of scheduler ticks and a maximum vCPU runqueue wait of 0.13%. The cadence imbalance limits inference at 7 µs.

An independent instrumented mission counted all 454 published branch sites from mission start through waypoint five and landing. It recorded **1,443,633 warm jumps** and **51 unlinked exits**. The equivalent full interval from process launch counted 3,411,562 warm jumps and 403 unlinked exits. Of the mission's warm jumps, 1,298,227 came from sites whose public address stayed fixed and 145,406 from relocated sites. There were 1,420,985 warm jumps inside 26 scheduled callbacks and 22,648 in other ChibiOS threads. Most callback jumps were concentrated in `Copter::read_AHRS` (997,668) and `Copter::update_flight_mode` (243,020). This pass removes a real lookup at a warm site, but exercises about 1.9% of the 74.6 million successful lookups measured in a separate matched broad-memory control mission. The study does not distinguish any remaining instruction-cache placement cost from timing uncertainty. [Broad-memory lookup census](2026-12-03-arducopter-memory-bl.md)

Two qualified task intervals were nominally negative. `AP_Proximity::update` measured −4.47% [−8.37%, −0.41%] and occupied 0.096% of callback time. `AP_Scheduler::update_logging` measured −27.15% [−44.23%, −4.85%] from 14 calls in each arm, representing 0.00083% of callback time. The instrumented mission recorded **zero edited-branch transfers in both tasks**. Their training edge walks found zero edited TBs among 28 and 375 observed blocks, respectively, with one and three missing successor records. Neither task passed multiplicity correction (Holm p = 1 in both). The 1.57 µs mean baseline proximity call and twice-per-flight logging callback leave these estimates sensitive to sampling and surrounding native layout. Evidence supports no direct branch-path cause for their lower measured throughput.
