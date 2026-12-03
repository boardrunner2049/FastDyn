# ArduCopter caller-specific returns on broad-memory O4

Proving and chaining returns for 64 additional callers changed fixed-mix task throughput by **−0.26% [−1.27%, +0.75%]** in 8 qualified paired missions. The paired interval spans zero. A separate mission directly counted **3,264,589** warmed private return jumps. Both timed arms already used direct TB chaining through broad-memory callers. [All 83 scheduler callbacks](2026-12-03-arducopter-private-returns-memory-per-task.csv) · [All 64 measured caller/return sites](2026-12-03-arducopter-private-returns-memory-sites.csv).

The eight individually timed caller/return spans saved an estimated **26.62 ms per mission**, or **0.434%** of 6.141 seconds of active control callback time. The whole-mission interval includes a benefit of that size. Across all complete attempts, including pairs rejected for host conditions, the equal-block-weight sensitivity was **+0.10% [−0.56%, +0.76%]**. The data support retaining the broad O4 baseline as the default.

## How many return lookups became eligible?

On the production release corpus, the verifier first required an exact installed public call slot, the captured guest BL and LR, matching public leaf and continuation identities, authenticated native code, and a proved normal return to that LR. It excluded any source, leaf or continuation that participates in a WHOPR region. Each approved caller can enter its own private copy of a leaf. Every other entry retains the public leaf. The warmed return uses the existing revocable jump slot. The copied leaf preserves its original guest instructions, icount and interrupt handling, memory operations and cold paths.

| Release-corpus proof | Established O4 public call chains | O4 plus broad memory call chains |
|---|---:|---:|
| Eligible incoming public slots | 377 | 1,654 |
| Proved leaf/return-PC contexts with at least one eligible caller | 310 | 1,405 |
| Contexts with every observed caller eligible | 221 | 1,378 |
| Contexts with only some callers eligible | 89 | 27 |
| Steady training return transfers supported by the eligible callers, upper bound | 1,462,161 | 10,242,688 |

Broad call chaining made 1,095 formerly unreachable contexts available and added 8,780,527 training transfers to the upper bound. A separate flight directly measured 8,682,964 warmed incoming calls at 1,199 newly eligible slots. That flight ran the public release, so it could confirm incoming calls only. The upper bound sums the smaller of eligible incoming calls and outgoing matching returns within each context. The aggregate edge counts lack individual call/return pairing.

## What the new cohort ran

A fresh pair of images used FirmBOLT O4 firmware, scopt O4 IRQ handling, four WHOPR partitions, LLVM helper specialization, the 17-site helper inlining stage and immutable sealed replay. Both images ran the same experimental QEMU build that can revoke private return slots. The private cohort was selected and published by an offline prototype against the full production broad call-chaining emitter. Its native helper and scalar soft-MMU contracts were checked against this executable. O4 generated 10,857 broad-memory call chains, 1,835 memoryless call chains and 2,144 specialized lookup tails on this independently captured runtime. All 14 original WHOPR regions activated. The normal native helper stage reproduced the complete edited cache bytes and all unedited native IR before WHOPR reran. [Broad call-chaining release evaluation](2026-12-03-arducopter-memory-bl.md) · [Prior private-return implementation and revocation tests](2026-12-02-arducopter-private-returns.md).

Before timing, the selector ranked newly available public caller slots by independently observed task-active returns per estimated native byte. It capped each context's weight by the current profile and apportioned shared traffic using the owner's measured inbound share. It considered 2,428 leaf/return-PC contexts and 1,146 weighted caller slots on the private-runtime corpus. It re-emitted each broad caller against its actual final address and required equality with its published descriptor, native instructions and unwind data. The leaf checker used Z3 to verify guest PC, LR, Thumb state, condition bits and lookup flags at each normal return. The selector kept the public originals for all other paths, including the unselected members of 22 caller families.

The preset limits were 64 contexts, 128 caller clones and 128 KiB of actual added arena space. The published cohort contained 64 different callers, 64 continuations, and 43 public leaves. Descriptors, native code, alignment and the extended region directory together added **130,972 bytes**. The selected incoming slots supported an estimated 3,250,933 transfers in the **training** window.

| Independent mission, start through landing | Broad O4 control | Broad O4 with private returns |
|---|---:|---:|
| Public lookup calls with a selected leaf and return PC | 3,248,001 | — |
| Warmed caller jumps into the selected private entries | — | 3,264,817 |
| Warmed private return jumps to the proved continuation | — | **3,264,589** |
| Public lookup calls or warmed private returns inside scheduled tasks | 3,148,794 | **3,160,600** |
| Outside the main scheduler thread | 99,207 | 103,989 |

Reading each published public return CALL operand and resolving its address in the matched QEMU showed that all 64 contexts called the generic `helper_lookup_tb_ptr`. All 64 private return slots warmed. Five additional return transfers reached their cold reset, out of 3,264,594 total transfers at those slots. Each control counter preserved the original native call return address and counted matching guest return PCs from all public callers. The two missions ran independently. These counts have the selected sites as their denominator. The candidate's 37 active callbacks received 96.82% of warmed private returns. The highest volumes were `Copter::read_AHRS` (1,180,203), `Copter::motors_output` (759,996), `Copter::update_flight_mode` (403,678) and `Copter::run_rate_controller` (198,291). [All 64 caller slots, native distances and measured transfers](2026-12-03-arducopter-private-returns-memory-sites.csv).

The implementation placed the private native copies after the previous arena contents. Weighted by actual warm-return traffic, the median absolute incoming jump distance went from 2.21 MB to 26.79 MB. The median direct return displacement was 27.89 MB. These address distances measure placement. Distinguishing the effects of cache residency and branch prediction requires a matched native-path measurement.

## Paired throughput

Each flight ran the same five-waypoint AUTO mission and landed with exit status zero. Each block held callback invocation counts at its control flight’s values. The estimator uses the geometric mean of paired active-time throughput ratios, with a two-sided 95% Student’s t interval on log ratios. Each arm used a hashed disposable sealed image. The timed flights used the ordinary runtime and sampled guest scheduler tasks without native return counters. The callback observer ran on physical CPU 4, the DWARF-identified QEMU vCPU on CPU 6, and its other simulation threads on CPU 7. Timing began at the mission-start marker and ended at the landing marker.

The paired estimate covers 82 of 83 scheduled callbacks and at least 99.9998% of callback-active time in each flight. The minimum retained fraction was 99.817% and the largest vCPU runnable-queue wait share was 0.117%. Firmware SHA-256 was `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`. The private runtime was `738e66d42851f6e4d9c2b249a5be1da4cf2adaf19c34680ed202ad4ac08a6bf0`. The sealed control and candidate image SHAs were `8c7b77689a36489adc3d51b8b846d64d66566abb5c4f28f71e646f96594771f2` and `7d27a84f01476de389c2e486d700591b0153468d89b60f511dfa64ecd8e4af31`.

| Pair | First arm | Observer cadence | Attempt | Throughput change | Lower tick retention | Mean sibling busy, control / private |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | control | 3.00 µs | 3 | −1.06% | 99.939% | 0.90% / 1.89% |
| 2 | candidate | 3.50 µs | 4 | +1.60% | 99.951% | 7.57% / 6.78% |
| 3 | candidate | 3.00 µs | 1 | −0.01% | 99.988% | 6.94% / 6.96% |
| 4 | control | 3.50 µs | 1 | −0.24% | 99.902% | 7.24% / 5.92% |
| 5 | control | 3.00 µs | 2 | −2.29% | 99.927% | 7.01% / 7.93% |
| 6 | candidate | 3.50 µs | 3 | −0.49% | 99.817% | 7.28% / 7.43% |
| 7 | candidate | 3.00 µs | 3 | +1.04% | 99.963% | 7.47% / 7.79% |
| 8 | control | 3.50 µs | 2 | −0.61% | 99.975% | 2.21% / 1.95% |

Each cadence, 3.00 and 3.50 µs, occurred twice with each arm order in the eight registered blocks. A pre-timing audit corrected a coupling between cadence and order in the initial schedule while preserving the original arm order and seed for every pair. The individual cadence and order sensitivities are control −1.05% [−2.47%, +0.39%], candidate +0.53% [−0.98%, +2.07%], 3000 −0.59% [−2.84%, +1.71%], 3500 +0.06% [−1.56%, +1.72%].

## Host checks and repeated attempts

Every accepted pair met the original mission, tick, runnable-wait and pressure checks. Required tick retention was at least 99% and vCPU runnable waiting was below 2%. Before launch, the 10-second global memory pressure average stayed below 2% for 28 seconds with under 8 MiB swap-out. During the active window, cumulative memory pressure was at most 1%, peak 10-second pressure was below 5%, swap-out was under 64 MiB and telemetry covered at least 85% of that window. Paired arms used the same seed and cadence.

Before producing the private image or running a timed flight, all 14 thirty-second calibration windows exceeded the draft 2% mean sibling-occupancy ceiling. Their median was 5.34%. The registered amendment required below 8% mean busy across CPUs 20, 22 and 23 in each flight and below 3 percentage points of paired difference. Among the otherwise qualified blocks, 1 met the initial 2% ceiling in both arms. The estimate under that ceiling is −1.06% (one pair).

The campaign kept every attempted pair and allowed up to six attempts per registered block. There were 11 rejected or incomplete attempts. The first startup missed its heartbeat while several independent cache restores ran simultaneously. A shared host lock subsequently serialized staging, quiet checks, flights and teardown. Starting at the second attempt of block 2, each private-return pair held that lock for both arms, with separate quiet checks and a yield to queued studies between pairs. The preceding block-2 attempt had a 7.01-percentage-point sibling occupancy difference while unrelated flights ran between its arms. One preliminary qualification also identified identical OS thread names in QEMU. Subsequent flights used the vCPU thread ID from the authenticated CPU layout. A separate pre-guest runtime-signature refusal was archived and retried.

| Reason for a rejected attempt | Count |
| --- | ---: |
| Before the first measurement, concurrent restore and swap pressure prevented startup heartbeat. Mission helper exited 1. Stopped only its QEMU after timeout and rerun both arms with same design. | 1 |
| sibling occupancy | 8 |
| sibling occupancy, sibling difference | 1 |
| sibling difference | 1 |

The estimate across all completed attempts, with equal weight per scheduled block and the same matched callback set, was +0.10% [−0.56%, +0.76%]. Restricting to completed first attempts gave +0.94% [−1.26%, +3.18%]. A further sensitivity was specified after observing host-gate failures and before inspecting throughput. It uses the first complete attempt per block satisfying every original rule apart from the absolute 8% cap, retaining the 3-point sibling difference limit. This gave −0.30% [−0.84%, +0.24%] across 8 blocks. The main table uses the registered qualified attempts.

## Callbacks and explanation

| Callback group from independent counter mission | Matched tasks | Control active-time share | Paired throughput change |
| --- | ---: | ---: | ---: |
| Observed private returns | 37 | 98.97% | −0.27% [−1.29%, +0.75%] |
| Zero observed private returns | 45 | 1.03% | +0.78% [−2.96%, +4.67%] |
| Four most frequently exposed callbacks | 4 | 81.37% | −0.20% [−1.22%, +0.84%] |

| Largest control costs | Control time share | Warm return jumps in the diagnostic | Paired throughput, 95% interval | Contribution to fixed-mix cost |
| --- | ---: | ---: | ---: | ---: |
| `Copter::read_AHRS*` | 40.83% | 1,180,203 | −0.35% [−1.41%, +0.72%] | +0.147 pp |
| `Copter::update_flight_mode*` | 28.45% | 403,678 | −0.29% [−1.36%, +0.79%] | +0.084 pp |
| `Copter::motors_output*` | 8.83% | 759,996 | +0.34% [−0.61%, +1.30%] | -0.030 pp |
| `GCS::update_send` | 3.72% | 75,999 | −0.80% [−3.12%, +1.56%] | +0.029 pp |
| `Copter::run_rate_controller*` | 3.26% | 198,291 | +1.11% [−0.58%, +2.82%] | -0.035 pp |
| `Copter::update_land_and_crash_detectors*` | 2.66% | 8,759 | −2.70% [−4.00%, −1.37%] | +0.074 pp |

4 task-level intervals lay entirely below zero among 82 matched tasks. The callback CSV gives costs, calls, the mean arithmetic contribution to fixed-mix cost in percentage points, direct return exposure and Holm-adjusted paired log-t and sign-permutation results across all matched callbacks. Single-callback t intervals are descriptive. Control-only flights at a fixed first-control task mix had a log cost standard deviation of 2.03%.

0 negative callback estimates retained a Holm-adjusted paired log-t p value below 0.05. With 8 pairs the exact two-sided sign-permutation p values have a minimum of 0.00781. The first Holm threshold across 82 callbacks is 0.00061, so the exact test has limited resolution at that family size.

| Callback with a negative nominal interval | Paired throughput, 95% interval | Direct returns | Contribution to cost | Control cost CV |
| --- | ---: | ---: | ---: | ---: |
| `Copter::update_land_and_crash_detectors*` | −2.70% [−4.00%, −1.37%] | 8,759 | +0.0739 pp | 1.87% |
| `AP_GyroFFT::sample_gyros*` | −5.20% [−9.92%, −0.23%] | 0 | +0.0052 pp | 4.52% |
| `Copter::three_hz_loop` | −5.98% [−9.42%, −2.40%] | 126 | +0.0006 pp | 5.75% |
| `AP_Logger::periodic_tasks` | −1.92% [−3.12%, −0.70%] | 960 | +0.0065 pp | 2.49% |

### Tracing the callbacks with negative intervals

- `Copter::update_land_and_crash_detectors*` used three promoted callers. Two supplied 8,734 of its 8,759 private returns. Both spans became cheaper in both component pairs. Applying their measured per-visit savings to this callback gives about 0.248 ms per mission, while its counter-free fixed-invocation cost increased by 4.51 ms on average. The third site received 25 returns. The much larger callback-level difference remains unattributed.
- `AP_GyroFFT::sample_gyros*` recorded zero matching public lookups and zero private returns. Every original public code byte remained identical. Its mean fixed-invocation difference was 0.31 ms across a mission.
- `Copter::three_hz_loop` reached two promoted callers, with 63 returns at each. Their guest PCs were `0x8413afc`, `0x80fccfc`. Neither was in the eight-site latency probe. The callback added 0.036 ms of fixed-invocation cost on average; its adjusted paired log-t p value was 0.477.
- `AP_Logger::periodic_tasks` used one promoted caller, `0x0842c294`, for all 960 returns. That span saved 43.2 and 43.5 cycles per visit in the component pairs, around 0.013 ms at the observed volume. The enclosing callback added 0.40 ms of fixed-invocation cost on average.

The component probes time the same guest caller across all task contexts. The callback projections apply their observed per-visit savings to independently counted task traffic. The unchanged public code, small measured savings and task-level intervals narrow the explanation without establishing a cache-layout or scheduling cause.

An independent full-file comparison found all 2,030,810 original public records and the original published native code equal byte for byte. It verified 2,358,618,308 logical bytes, with sparse holes accounted for, after excluding exactly the 80-byte V7 header, the old directory table and the new private allocation. The only dynamic public caller targets intentionally changed were the verified inbound slots. For callbacks with zero observed direct returns, an instruction substitution inside the callback body therefore cannot explain a change. Indirect cache effects and ordinary between-flight variation remain possible.

The four-byte native call displacement sits a median of 2.11 MiB from the original public leaf and 25.54 MiB from the private clone, weighted by actual warmed transfers. The median private-return displacement to its continuation was 26.60 MiB. These offsets describe code placement. The elapsed measurements below include the associated jumps. The available counters do not establish an instruction-cache or branch-predictor penalty.

## Measured native call and return cost

Two separate flight pairs used matching native timestamp probes at the eight public caller slots with the most task-active private returns. They accounted for 1,252,226 of the independently observed task-active returns. Measurement starts immediately before the warmed caller jump after recording state and ends at the first native instruction of the matching continuation. The diagnostic checks guest SP and exception state and only compares matched intervals. The identical probes use the same native addresses in both arms. Eight-cycle histogram bins cover the first 4,096 cycles, with longer observations retained separately. Their timings are excluded from scheduler throughput.

| Guest caller | Control matched visits | Private matched visits | Control median cycles | Private median cycles | Control / private means below 4,096 cycles | Saved cycles, pair 1 / pair 2 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 0x081016c0 | 523,754 | 522,976 | 120–127 | 80–87 | 182.7 / 105.9 | +77.0 / +76.6 |
| 0x0842c294 | 405,079 | 404,028 | 112–119 | 80–87 | 132.7 / 89.4 | +43.2 / +43.5 |
| 0x08047084 | 308,686 | 308,215 | 200–207 | 136–143 | 309.2 / 246.2 | +65.8 / +60.2 |
| 0x0840a3e0 | 305,584 | 305,054 | 112–119 | 80–87 | 138.5 / 84.5 | +58.1 / +49.9 |
| 0x080216d4 | 304,115 | 303,648 | 160–167 | 72–79 | 169.8 / 79.2 | +99.9 / +81.4 |
| 0x0820c140 | 290,843 | 290,162 | 128–135 | 96–103 | 149.6 / 107.5 | +43.8 / +40.4 |
| 0x08101728 | 261,881 | 261,488 | 104–111 | 72–79 | 133.7 / 82.8 | +52.5 / +49.3 |
| 0x08098a9c | 138,716 | 138,512 | 192–199 | 120–127 | 313.7 / 177.5 | +133.0 / +139.6 |

Using the independent scheduled-task counts as weights, the measured eight sites saved +65.82 timestamp-counter cycles per matched visit below 4,096 cycles. The two paired means were +68.01 and +63.63 cycles. The control had 311 observations at or above 4,096 cycles and the candidate had 271.

All eight selected sites were faster on the private path in both pairs. Weighted by independently observed callback exposure, their means below 4,096 cycles were 182.72 cycles in the control and 116.90 cycles in the candidate, a 36.02% reduction over this native span. Including the long observations, the pooled mean moved from 195.15 to 129.46 cycles. No stored guest-stack or exception-state mismatches, or overlapping starts, were recorded.

CPUID leaf 0x15 and three 300 ms monotonic-raw calibrations gave a 3.096 GHz invariant timestamp counter. Applying the measured differences at just these eight sites to their independent callback-active visit counts corresponds to +26.62 ms per mission. That represents +0.434% of the 6.141 s average control callback time. It is a component attribution for the measured sites. The other 56 sites, larger tails, and any changes outside those paths remain in the whole-mission estimate.
