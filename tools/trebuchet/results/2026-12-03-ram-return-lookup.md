# Reuse the ARM lookup key after a stack return reads RAM

The optional scopt pass `--lookup-ram-returns` improved an ordered Cortex-M4 return workload by **4.02%** (95% paired interval **2.76% to 5.31%**) with the scalar lookup runtime from study 38. This measurement includes the cost of placing the rewritten TBs. The ArduCopter firmware supplied the target sequence. Its 83-callback mission is a separate evaluation. [All component blocks, including rejected attempts](2026-12-03-ram-return-lookup-blocks.csv)

## What changes at the return

A Thumb stack return loads a target address from memory and updates the live PC and Thumb bit. With one verified load, scopt can prove that the existing TLB-hit path preserves the remaining ARM translation context. It changes the destination of the existing native lookup call on that path. The ordinary lookup remains reachable after every successful slow access, including MMIO that can change CPU state. A memory fault retains its original restore address. The return still looks up its dynamic PC.

The proof currently accepts public `POP`, `LDM` and post-indexed `LDR` returns that use one guest load in the final instruction. It checks the captured host instructions, TLB branches, slow-helper return address, guest restore intervals, QEMU and guest identities, and reference ownership during placement. The optimization uses the existing live-Thumb wrappers and introduces no new fast-path instructions. [scopt option and native test](../../scopt/docs/O4.md#reuse-arm-state-at-next-tb-lookups)

## Ordered return workload

Each timed Cortex-M4 run replayed 524,288 consecutive lookup targets four times and checked the guest stack and result. The captures contained two public return records per distinct address, spanning 5,957 targets and 11,914 rewrites. The matched-placement comparison used the same cold continuation and placement while retaining the ordinary lookup in the hot pointer. All 11,914 eight-byte pointers were independently checked. A separate arm reused the original, unmodified warm cache.

| Within-runtime comparison | Qualified blocks | Throughput gain | 95% paired interval |
|---|---:|---:|---:|
| Complete rewrite and placement vs original, scalar runtime | 16 | +4.02% | +2.76% to +5.31% |
| Placement and slow continuation, ordinary lookup at both entries | 16 | +0.62% | −0.49% to +1.74% |
| Specialized hot lookup vs ordinary at identical placement | 16 | +3.38% | +1.96% to +4.83% |
| Independent crossover, specialized hot lookup at identical placement, scalar runtime | 12 | +3.56% | +2.09% to +5.06% |
| Same crossover, preceding runtime with ordinary wrapper implementation | 12 | +2.10% | +1.15% to +3.06% |

The complete 16-block first-attempt result was +4.08% [2.81%, 5.37%]. Two blocks needed a matched repeat. The separate 12-block crossover needed five matched repeats. Timing used vCPU execution time and checked runnable delay, major faults, host memory pressure and SMT-sibling activity. The independently captured runtime identities were `c9eea75c` and `47f34aa2`. [Scalar runtime study](2026-12-03-proven-scalar-lookup.md)

## Evidence from the full ArduCopter configuration

In the published full O4 control's steady profile, 966 observed public sources passed the single-load and native exit proof before placement. These accounted for 8,110,931 of 55,267,446 exact return-lookup transfers (14.68%). Three independent task-active samples from that deployed control attributed 915 of 5,600 validated return-lookup stack samples (16.34%) to these sources, or 915 of 21,974 total samples (4.16%). Source matching used the native return address, captured guest and published code offset. The specialized lookup still consumes CPU at each eligible return, so the sampled 4.16% describes exposure rather than expected savings.

The normal O4 publisher selected **1,804** of the 53,215 public TBs. All 966 sites observed during steady training were among them. Of the 1,804 selected sites, 1,170 stayed in place and 634 moved by 3.20 MB to 36.81 MB. Across all edited bodies the native code grew by 86,592 bytes. The 302 relocated sites observed during training accounted for 2,682,172 transfers. The remaining 5,428,759 transfers belonged to sites that stayed in place. An independent comparison verified all 51,411 unrelated public records and their bytes, the entire WHOPR directory, and the edit identities of the three earlier public passes.

The paired ArduCopter comparison is registered against the previously qualified, broad-memory full O4 cache on QEMU `5829863d`. Both arms use the same FirmBOLT guest, training, WHOPR plan, helper specialization and native helper inlining. The candidate adds only this scopt option. Publication checks the entire independently linked control cache against the deployed control. Eight registered pairs measure per-task throughput with the counters absent. [Existing control throughput](2026-12-03-arducopter-full-o4-vs-indexed-plain.md)

## Executed returns on the ArduCopter mission

The new full O4 cache passed the five-waypoint warm replay with all 14 WHOPR regions active, 12,690 existing direct-call links and zero guest-code hash checks. A separate diagnostic copy placed counters on the two lookup calls at every admitted site. Each counter preserved the caller's registers, flags and return address. Independent per-callback counts reconcile exactly with all per-site counters over the mission window.

| Observed interval | Proven RAM lookups | Generic slow lookups | Distinct sources reached |
|---|---:|---:|---:|
| Reset to landing | 17,876,972 | 10 | 1,601 |
| Mission start to landing | 8,026,576 | 3 | 986 |

During the mission, `read_AHRS` accounted for 2,465,681 RAM lookups, `update_flight_mode` for 1,466,508 and `motors_output` for 1,074,272. Each still resolved a dynamic target. The change removes ordinary translation-key reconstruction at the counted RAM calls. [All callback counts and scheduler contexts](2026-12-03-ram-return-lookup-mission-counts.csv)

## Native route and fault check

The same restored `POP {pc}` instruction returned through RAM and a real MMIO read from the NVIC's MPU region-base register. Host breakpoints counted 64 normal RAM returns and one even-target RAM return at the proven wrapper, and one MMIO return at the ordinary lookup. The even target raised the expected INVSTATE usage fault. A data watchpoint stopped at the original guest PC. An MPU denial preserved the faulting return PC and exact address. Identical checks passed on the published mission runtime and the newer scalar runtime. The fixture also rejected altered TLB branch and restore-address displacements. [Guest and host verification](../../scopt/tests/qemu/ram_returns.py)
