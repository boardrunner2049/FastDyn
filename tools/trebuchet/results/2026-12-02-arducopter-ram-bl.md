# TB-chaining after a guest RAM load on ArduCopter

Enabling `--chain-ram-bl` changed fixed-task-mix throughput by **+1.40%** on the five-waypoint ArduCopter mission. The paired 95% interval was **−0.81% to +3.66%**. A separate counter run measured **8,098,825 warmed direct transfers**, covering **99.43%** of completed transfers at the promoted sites.

## Per-task throughput

Both arms used the same FirmBOLT O4 firmware and the same sealed scopt O4-IRQ baseline, with four WHOPR partitions, 14 activated firmware regions, helper specialization, inlining at 17 helper sites, immutable ROM, interrupt handling and instruction counting. The control already chained eligible single-instruction and multi-instruction direct calls and reused proven lookup state. Each reported rate is completed invocations per second of active host time for that task. The aggregate uses the control's task counts within each pair. [Baseline and earlier direct-call measurement](2026-12-02-arducopter-multi-bl.md)

| Task | Control active time | Control calls/s | Single-load chaining calls/s | Paired gain, 95% interval |
|---|---:|---:|---:|---:|
| `Copter::read_AHRS` | 40.75% | 2,787 | 2,825 | +1.35% [−1.06%, +3.82%] |
| `Copter::update_flight_mode` | 28.37% | 4,002 | 4,067 | +1.61% [−0.44%, +3.70%] |
| `Copter::motors_output` | 8.68% | 13,081 | 13,230 | +1.14% [−0.62%, +2.92%] |
| `GCS::update_send` | 3.81% | 20,908 | 20,869 | −0.16% [−2.40%, +2.14%] |
| `Copter::run_rate_controller` | 3.33% | 34,102 | 35,205 | +3.23% [+1.13%, +5.38%] |
| Fixed task mix | | | | **+1.40% [−0.81%, +3.66%]** |

81 of 83 tasks had usable measurements in every qualified pair. They accounted for at least 99.9989% of active task time. Minimum tick retention was 99.52%, and maximum vCPU runnable-queue wait was 0.18%. Each flight reached waypoint five and landed. All task rows carry their coverage flag. [Per-task rates and intervals](2026-12-02-arducopter-ram-bl-per-task.csv)

## Paired runs

The study used twelve blocks, balanced across run order and two observer cadences. Both arms in a block used the same seed and cadence. 7 of the twelve qualified pairs favored chaining. The two-sided paired sign-flip p-value for the aggregate was 0.1934. Percentage intervals use paired log ratios.

| Subset | Fixed task mix, paired gain and 95% interval |
|---|---:|
| 3.5 µs cadence | +1.93% [−2.27%, +6.32%] |
| 7 µs cadence | +0.86% [−2.38%, +4.22%] |
| Control first | +0.86% [−3.00%, +4.87%] |
| Candidate first | +1.94% [−1.70%, +5.71%] |

All twelve first attempts gave +1.92% [+0.45%, +3.41%]. We retained those observations and repeated both arms of blocks 6, 10, 11, 12 with their original seeds, order and cadence. The qualification threshold was 99% tick retention. Two blocks overlapped a diagnostic on the timing CPU's simultaneous-multithreading sibling. Blocks 11 and 12 also overlapped or bordered substantial host swapping during parallel compilation. Both arms of each affected block were repeated. Replacement flights also required a quiet preflight and a mission-window cumulative memory-pressure stall fraction of at most 1%. Three replacement attempts for block six exceeded the pressure criterion. Substituting each rejected block-six pair individually into the qualified series gives aggregate point estimates from +1.06% to +1.95%, with every interval spanning zero. The gate uses host-wide pressure. It also excludes one control that had zero major faults in the measured vCPU thread. The earlier eight retained first-attempt pairs alone measured +2.30% [+0.12%, +4.53%]. Earlier flights have no equivalent archive of system-wide memory-pressure samples. The qualified estimate governs pass selection. This pass stays off in the next comparison.

## One task with lower measured throughput

`Copter::avoidance_adsb_update` measured −4.53% [−6.85%, −2.15%] and represented 0.0493% of reference task time. Its exact paired test gave a Holm-adjusted p-value of 0.237 across the 81 matched tasks. Guest-specific counters observed the promoted call in the avoidance path take its warmed jump on all 204 visits. Callback-specific stack diagnostics attributed four of 27 control samples to the two promoted lookup sites at `0x08409f9a` and `0x08413838`, and zero of 47 candidate samples to either. Other callees still used lookup in 14 of 27 control samples and 25 of 47 candidate samples, including GPS, altitude and ADS-B routines. Four paired missions timed 1,632 complete callbacks at six guest boundaries. The candidate’s callback throughput changed by −3.13% [−7.66%, +1.62%] on the host timestamp counter. The two pairs with vCPU thread-clock timing gave −1.07% [−5.19%, +3.23%]. No invocation migrated between host CPUs. Both promoted transfers got faster. The handoff to `AP_Avoidance::update` saved 227–832 mean host ticks per visit across the four pairs. The handoff to `NavEKF3::getPosDownDerivative` fell from 612.5 to 425.9 mean ticks in a separate diagnostic. All 205 invocations in each arm of a path-tracing mission took the same 12-PC sequence at probes in six guest functions. Most of the extra callback time accrued in the unchanged `AP_ADSB::update` body, which cost an additional 373–4,233 mean ticks across pairs. The callback measurements leave its overall throughput change uncertain.

Two further controls separated caller placement from the jump instruction. At identical relocated addresses, changing the two generic lookups to direct links shortened the AHRS-to-NavEKF handoff from 961 to 483 and from 1,125 to 400 mean TSC ticks in two mission pairs. The other changed handoff also got faster in both. Keeping both generic lookups and moving only their two callers isolated the placement effect. The AHRS caller moved from 384 bytes before its target to 21,879,936 bytes after it. Its handoff rose from 654 to 1,084 and from 678 to 1,417 mean TSC ticks in the two placement pairs. The whole callback’s on-CPU throughput changed by −0.10% [−35.46%, +54.63%] in that comparison. The relocation penalty is reproducible at this handoff and the direct jump recovered it in these runs. The larger callback-level differences varied in unchanged upstream guest code. The underlying hardware cache mechanism and a reproducible whole-callback effect remain unresolved.

## How much work disappeared

Of 53,074 public TBs, exactly 3,733 acquired the new transfer. The linker relocated 3,636 packed callers. The other public descriptors and bodies and all 14 WHOPR region bodies were byte-identical. The steady training trace executed 1,315 of those sources, accounting for 8,189,154 of 113,027,489 lookup hits (7.25%). One additional source with 256 hits has an internal control-flow branch outside the currently proved shape. The live counters below cover mission start through landing. The separate training trace supplies the 7.25% figure.

| Completed transfer path at these sites | Transfers | Share |
|---|---:|---:|
| Installed jump to the complete callee entry | 8,098,825 | 99.43% |
| Returning memory helper and original lookup | 46,010 | 0.56% |
| Direct slot still reset to the dispatcher | 292 | 0.004% |
| Total | 8,145,127 | 100% |

The runtime held 3,247 installed links at mission start and 3,510 at landing. In a separate control flight, stacks from 243 of 8,326 active-task samples (2.92%) were attributed to lookups at the promoted sites. A matched candidate flight attributed zero of 8,427 active-task samples to those same lookup sites. Across all public lookup sites, attributed stack samples were 3,456/8,326 in control and 3,431/8,427 in the candidate. Sampling missed the rare memory-helper returns that the exact transfer counters detected. The 2.92% control share explains why eliminating millions of lookups changes overall throughput by a few percent. In a separate warmed Cortex-M4 loop, process CPU time per full call/return iteration fell from a median of 23.52 ns to 17.10 ns. The paired time reduction was 27.76% [27.04%, 28.71%] across twelve blocks of 30 million iterations. These diagnostic flights and the instrumented loop were outside the throughput series.

## Correctness and reproduction

Scopt proves the RAM path's outgoing PC, LR, ARM translation context and `can_do_io` offline. It keeps the original recovery address for a faultable load. If QEMU's memory helper returns, it executes the required register and CPU operations and uses the original lookup at its original native return address. The warmed RAM transfer uses the existing direct-jump slot. The real fixture verified a ROM TLB miss, a CPUID MMIO rewind, a read watchpoint, an MPU fault, and identical SysTick delivery for original and relocated callers. [Pass option](../../scopt/docs/O4.md#chain-the-ram-path-of-a-direct-call) · [Cortex-M4 runtime test](../../scopt/tests/qemu/ram_bl.py)

Both timing arms used QEMU SHA-256 `b90a3615fbb15497d699e964ab5c86b13742f7bdcce39102d63c68592a5a82f0` and firmware SHA-256 `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`. The benchmark used a fixed Cortex-M4 board and memory map. The separately evaluated multi-load/store pass uses a revised QEMU that reads the vCPU's active dispatch map during cold link installation. The sealed candidate cache SHA-256 was `a03b3fef54e29d822c897b367cced0493b7890e732b501b7c29bb67880e416ce`. The timed cache was assembled from the qualified O4 output and the new public pass. An independent build at scopt revision `acf44282` reproduced the hot cache, runtime identity, profile and bundle byte for byte. The hot cache SHA-256 was `faffcf5478c836f5c2cfe0121132d1ef74c2d84c51b2a4219ddeb2f157866006`. The second build used a byte-verified reconstruction of the unrestricted native inliner receipt, including its 17 accepted call sites in 12 TBs. The linker emitted the same 3,733 sites and gave the same refusal counts. A first whole-program return-specialization run exceeded its 600-second watchdog under host memory pressure and committed zero partial edits. The successful retry increased the offline watchdog to 1,800 seconds. The pass finished in 442.20 seconds, within the original limit. Both builds used the same code-generation, region and growth limits.
