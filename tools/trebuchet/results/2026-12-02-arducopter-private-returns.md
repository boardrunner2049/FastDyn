# ArduCopter call-site-private return experiment

A private copy of a leaf translation block lets one proved caller replace its return lookup with a direct jump to that caller’s continuation. Other callers retain the public translation and its ordinary return lookup. The private entry still runs its full icount and IRQ checks.

## One same-page ArduCopter call and return

The O4 control already chained the caller at `0x084ddcea` to a private leaf at `0x084ddc2c`. That leaf still called `helper_lookup_tb_ptr` on return. The candidate extended this same-page region to the continuation at `0x084ddcf0`. All 2,031,062 public cache records were identical across arms. The O4 control’s hot artifact was `2dd1230d5908c98e9b039a8afff545a891518900ed2a48128b071bb318e5edee`.

Both arms measured from the caller’s entry to the continuation’s first guest instruction boundary, during mission start through landing. Two counterbalanced pairs used the same timestamp instrumentation. Eight-cycle buckets give intervals for quantiles. The denominator for each quantile includes every matched observation, including those above the histogram limit.

| Complete call and return | O4 control | Private return |
|---|---:|---:|
| Matched visits | 364,960 | 361,579 |
| Median, TSC cycles | 144–151 | 104–111 |
| 90th percentile | 200–207 | 136–143 |
| 95th percentile | 256–263 | 144–151 |
| 99th percentile | 528–535 | 256–263 |
| 99.9th percentile | 1,136–1,143 | 600–607 |
| Visits at or above 2,048 cycles | 129 | 23 |
| Mean among visits below 2,048 cycles | 166.11 | 113.21 |

The mean below the histogram limit fell **31.85%** for this call and return. The paired means were 168.20 to 115.20 and 164.02 to 111.20 cycles. The meter recorded 12 unmatched starts in the control and 72 in the candidate. An independent empty-path calibration had a median of 66 TSC cycles and a mean of 66.52. The table includes the instrumentation cost.

All four instrumented and four additional uninstrumented AUTO missions landed at waypoint 5. The uninstrumented flight series changed CPU affinity during the run. Its wall times cannot determine a throughput gain. This component experiment measured one leaf and did not collect scheduler task throughput.

## Cross-page private calls and returns

A separate Cortex-M4 QEMU prototype installs two jumps at ordinary dispatcher boundaries. It resolves the public callee before redirecting the caller’s future jumps into a private copy. On that copy’s first normal return it resolves the public continuation, then arms the private return. Both jump slots register with the existing firmware TB-chaining invalidation machinery. The private copy retains the original guest memory operations, return-state writes and slow paths. Hot transfers add no runtime predicate.

The offline verifier decodes the guest BL and `BX LR` from the firmware ELF, verifies the caller’s native LR write, and checks the captured leaf for instructions or callbacks that could change LR or PC before the return. For memory leaves it authenticates the scalar QEMU helper entries and verifies the normal continuation of each slow path. HostSym and Z3 then check the native suffix with the caller’s incoming LR. Every normal return must set the expected guest PC, preserve LR, set Thumb and I/O state correctly, and preserve the CPU flags that select the next TB. Exceptions and asynchronous exits retain the original paths.

The independent regression used a leaf containing a guest load, guest store, register increment and `BX LR`. Two callers entered it with different return addresses. Host hardware breakpoints observed 129 private entries from the designated caller and 117 warmed direct returns. All 32 calls from the other caller used the public leaf and returned to its own continuation. Interrupt delivery, original stacked guest PCs and LR, a slow MMIO operation, a data-MPU fault and a guest write watchpoint matched the control.

| After both jumps were warm | Observed outcome |
|---|---|
| Deny execution on the callee page | Both native displacements returned to their cold paths before the fetch. The guest took an instruction access violation at `0x08004c00` with stacked LR `0x08004801`. The first forbidden instruction had no effect. |
| Deny execution on the continuation page | Both native displacements returned to their cold paths before the fetch. The fault had stacked PC `0x08004800`, LR `0x08004801` and the continuation marker had its original value. |
| Break at the continuation, then single-step | Guest GDB stopped at `0x08004800` with marker register `r7=128`. One step advanced the guest PC by four and changed `r7` to 129. |
| Change the MPU map and retain execute permission | Two hardware data watchpoints saw both direct jumps reset at loop count 65. The caller reinstalled at 64 and the private return reinstalled at 63. Control and candidate delivered the same 36 SysTicks and stacked-PC checksum 1,991,823,972. |

Each execute-denial case observed twelve warmed transfers through each slot before the MPU write. Both variants separately matched the control’s 30 SysTicks and stacked-PC checksum 3,953,955,556. The scratch executable used QEMU commit `1de5414` plus the private chaining prototype. Its SHA-256 was `738e66d42851f6e4d9c2b249a5be1da4cf2adaf19c34680ed202ad4ac08a6bf0`. These cross-page results establish correctness for the exercised paths. The speed measurement above applies to the same-page ArduCopter site.

### Cross-page servo return on a fresh O4 baseline

Both arms used the same Cortex-M4 prototype executable and firmware. The baseline used sealed immutable O4 with WHOPR, helper specialization, lookup-state reuse, multi-instruction BL chaining and single-load RAM BL chaining. Its hot artifact was `9d336e816a2df52deebdfd5a680e3d3939525df6bff12c35e3e7fe9604ec794a`. The sealed cache validated 2,030,810 public records and 14 WHOPR regions. The candidate added one private region. The caller at `0x08100800` already chained to a seven-instruction public leaf at `0x0845bb28`. The private copy could return directly to the full public continuation at `0x0810080a`.

In a control flight, a probe on the public leaf’s actual call to `helper_lookup_tb_ptr` counted **1,057,918** lookups with that next PC during `Copter::motors_output`. The probe preserved the helper’s original host return address. In a separate candidate flight, the native caller slot transferred to the private leaf 1,044,989 times. The private return slot transferred directly to the continuation **1,044,987** times. Every observed return was warm and inside the same scheduler callback. Two caller transfers had no matching return count within the measurement window. The probes did not identify the cause of those two events.

Two counterbalanced flight pairs measured from the first native instruction of the caller to the entry of the public continuation. Both arms used the same two timestamp stubs at matched host addresses. The percentile denominator includes visits at or above the histogram limit.

| Complete servo call and return | O4 control | Private return |
|---|---:|---:|
| Matched visits | 2,095,360 | 2,098,560 |
| Starts without a matched continuation in the window | 1 | 0 |
| Median, TSC cycles | 112–119 | 80–87 |
| 90th percentile | 120–127 | 88–95 |
| 95th percentile | 144–151 | 96–103 |
| 99th percentile | 184–191 | 136–143 |
| 99.9th percentile | 568–575 | 312–319 |
| Visits at or above 2,048 cycles | 96 | 73 |
| Mean among visits below 2,048 cycles | 124.28 | 88.53 |

The two paired means went from 124.27 to 88.60 and from 124.29 to 88.46 TSC cycles. The pooled **28.77% reduction** corresponds to 11.55 ns per measured call and return at the host’s 3.096 GHz invariant TSC. Applied to the 1,044,987 counted direct returns, that projects about **12.1 ms** across the mission window. Total flight wall time includes idle intervals and external plant work.

### Bounded cohort from the final linked image

The fixed campaign first selected 16 leaf and continuation pairs using an earlier mission’s task-active public lookup counts. All 16 reappeared in the fresh training profile. Seven had a different set of incoming caller TBs. Only two complete families already had a revocable direct BL slot at every profiled caller on this O4 baseline. Fourteen families contained 34 caller translations that still ended in a public lookup. Twenty-five of the 34 had two to six guest memory operations, exceeding the baseline single-load caller pass. Six had one memory operation and three had none. The experiment required an existing revocable slot at every profiled caller in a family. The two complete families had four caller TBs and occupied 12,223 additional bytes in the code arena. This fixed-cohort check measured admission.

A separate selection ranked the fresh families with existing direct caller slots, using the earlier task-active counts and the minimum of incoming call and return edge counts. It checked every caller against the final linked and sealed descriptors, the guest BL and the original return sequence. An existing RAM-path-only caller had to reproduce the published native code, cold path and unwind table. The budget allowed 16 contexts, 128 incoming slots and 256 KiB of arena growth. The selected 16 contexts used 29 incoming slots and added **59,791 bytes**.

During a fresh diagnostic mission, all 16 contexts ran. Twenty of the 29 caller TBs used a warm caller link. Nineteen private return slots completed a warm transfer. Of the ten that never warmed during the window, six caller slots never ran, three ran once cold, and one caller ran twice and reached its private return only for the initial cold installation. These ten callers had only 17 combined incoming edges in the fresh training profile. From mission start to landing, 1,653,804 caller jumps used the private leaf. Its return slot ran 1,653,713 times. **1,653,710 returns bypassed lookup, including 1,548,446 inside active scheduler callbacks.** The other 105,264 warmed returns ran on another thread. The largest task counts were 1,091,806 in `Copter::motors_output`, 371,476 in `Copter::read_AHRS` and 50,032 in `GCS::update_receive`. [Per-context native counters](2026-12-02-arducopter-private-return-sites.csv).

### Callback throughput

The timing arms omitted the native counters. A read-only observer measured each scheduler callback between mission start and landing. Each pair used matched observer timing, seeds and CPU allocation. The fixed mix weights each callback’s measured cost per call by its control invocation count. For each pair the quality gate required at least 99% scheduler-tick retention in both arms and the same host memory-pressure limits as the main campaign. The second single-site pair retained 98.65% in one arm on its first attempt. Both arms were repeated at a faster observer cadence.

The two qualified single-site pairs retained at least 99.27% of ticks and covered all 83 callbacks. The `motors_output` callback gained **0.74%** throughput, with a paired 95% interval of **−4.79% to +6.59%**. Throughput at the fixed mix of all callbacks changed **−0.57%** with an interval of **−6.62% to +5.86%**. The control spent about 7 seconds in callbacks and 8.61% of that time in `motors_output`. The component-based 12.1 ms projection is roughly 0.17% of all callback time.

The measured `motors_output` change reduced fixed-mix cost by 0.063 percentage point. Changes in `read_AHRS` and `update_flight_mode` added 0.257 and 0.184 percentage point, respectively. Neither ran the single private return in the diagnostic. The identical control binary’s own two flights differed by 1.88% in callback cost after normalizing to the first control flight’s task mix. This sample does not resolve the projected whole-workload gain.

The bounded 16-context campaign registered eight additional independent flight pairs at 01:00 UTC on December 3. The two initial pilot pairs are excluded from that estimate. Four blocks run the control first and four run the candidate first. The 2.75 and 3.25 µs observer cadences each occur twice with each order. Seeds are unique across blocks and shared within each pair. The analysis uses a paired t interval on log throughput ratios. It retains rejected attempts separately and repeats both arms whenever a pair fails the tick or host-pressure gate.

The initial two-pair 16-context pilot measured **+0.05%** fixed-mix throughput with a 95% interval of **−4.05% to +4.32%**. The two pilot ratios were 0.99718 and 1.00376. The lowest retained-tick fraction was 99.34%.

All eight independent pairs subsequently qualified. **The 16-context candidate changed fixed-mix throughput by −0.31%, with a paired 95% interval of −1.09% to +0.47%.** All 83 tasks were included at every pair. At least 99.26% of scheduler ticks were retained. The maximum vCPU runqueue wait was 0.30%. The standard deviation of the eight log throughput ratios was 0.94%. Control-flight costs alone had a log standard deviation of 0.50% when weighted with the first control's task mix. [Throughput and direct-return counts for all 83 callbacks](2026-12-02-arducopter-private-return-task-throughput.csv).

| Independent pair | First arm | Observer cadence, µs | Fixed-mix throughput change | Minimum retained ticks |
|---:|---|---:|---:|---:|
| 1 | Control | 2.75 | +0.35% | 99.28% |
| 2 | Candidate | 3.25 | +0.03% | 99.28% |
| 3 | Candidate | 2.75 | +0.43% | 99.32% |
| 4 | Control | 3.25 | −0.06% | 99.26% |
| 5 | Candidate | 3.25 | −0.96% | 99.28% |
| 6 | Control | 2.75 | +0.01% | 99.33% |
| 7 | Control | 3.25 | +0.08% | 99.47% |
| 8 | Candidate | 2.75 | −2.36% | 99.39% |

The original attempt at pair 3 had 2.60% and 15.76% host memory pressure across its two mission windows. Both measurements were archived and repeated under the original seed, order and cadence. The 16 accepted flights had at most 0.18% window memory pressure. Both arms used independently hashed and fsynced writable copies. Neither copy changed throughout the measurements.

| Callback | Direct returns during diagnostic | Control time share | Paired throughput change, 95% interval | Contribution to fixed-mix cost |
|---|---:|---:|---:|---:|
| `motors_output` | 1,091,806 | 8.60% | +0.94% [−0.06%, +1.95%] | −0.079 percentage point |
| `read_AHRS` | 371,476 | 40.76% | −0.46% [−1.38%, +0.48%] | +0.189 percentage point |
| `update_flight_mode` | 17,717 | 28.37% | −0.81% [−1.52%, −0.10%] | +0.234 percentage point |
| `GCS::update_receive` | 50,032 | 1.73% | −0.46% [−1.60%, +0.69%] | +0.008 percentage point |

The allocation of work explains how a measured improvement at the servo site coexists with a near-zero workload result. The motor callback received 71% of all task-active direct returns and accounted for just 8.6% of control callback time. The candidate motor callback ran faster on average. The two highest-cost callbacks, `read_AHRS` and `update_flight_mode`, together spent an additional 0.423 percentage point of fixed-mix cost in the candidate.

The largest negative block was pair 8. Its `read_AHRS` and `update_flight_mode` changes added 1.18 and 0.75 percentage points of cost. The other seven pairs alone measured −0.02% fixed-mix throughput. The full eight-pair estimate includes pair 8. Of its 44 slower callbacks, 36 had no observed private return in the diagnostic. As a group these unaffected-by-direct-transfers tasks ran 1.37% slower in pair 8. Across all eight pairs their throughput movement correlated with that of the nine tasks that had direct transfers (Pearson r = 0.81). The eighth control was also the cheapest of all eight controls on a fixed task mix. This identifies broad flight-to-flight variation alongside the measured change in the two high-cost tasks. The experiment did not establish a native-code cause for the small nominal overall loss. Per-task intervals are descriptive across 83 outcomes. This cohort has no demonstrated whole-mission throughput benefit on the measured full-O4 configuration.
