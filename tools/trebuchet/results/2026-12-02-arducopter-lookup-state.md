# Reusing ARM state at next-TB lookups on ArduCopter

On the five-waypoint AUTO mission, enabling `--lookup-state-reuse` changed fixed-task-mix throughput by **−0.14%**. The paired 95% interval was **−2.02% to +1.77%**. The result supports keeping the pass opt-in on Cortex-M4.

`--lookup-state-reuse` specializes public lookup calls during offline scopt optimization. At each eligible call the guest target PC still comes from the live CPU state. The compiler proves which of the ARM translation fields retain their TB-entry values. A second form reads the Thumb bit live for indirect transfers that can change it. Both use ordinary QEMU control flags, breakpoints, destination validation and miss handling. The sole change to the public TB is the eight-byte address of its lookup helper in the existing constant pool.

## Per-task throughput

Both arms used the same FirmBOLT O4 firmware, QEMU executable, plugin, training snapshot, edge profile and helper call counts. Scopt O4-IRQ enabled helper specialization, inlined 17 helper sites, and used four WHOPR partitions. Both qualification flights activated all 14 WHOPR regions and installed direct-call TB links. Both used sealed instruction-counted execution, interrupt delivery, and immutable firmware restore with zero guest hash checks.

The 16 timed flights formed eight position-balanced pairs with matched observer seeds and sampling cadence. Each rate uses completed invocations per second of **active host time**. The aggregate holds task counts fixed to the reference arm within each pair. The top three callbacks accounted for 78.24% of reference active time.

| Task | Reference active time | Ordinary calls/s | Pass on, calls/s | Paired throughput change, 95% interval |
|---|---:|---:|---:|---:|
| Read AHRS | 41.00% | 2,842 | 2,843 | +0.06% [−1.84%, +2.01%] |
| Update flight mode | 28.42% | 4,100 | 4,086 | −0.33% [−2.31%, +1.69%] |
| Motors output | 8.83% | 13,203 | 13,163 | −0.29% [−1.94%, +1.39%] |
| Fixed task mix | | | | **−0.14% [−2.02%, +1.77%]** |

All 16 retained flights reached waypoint five and landed. The matched 81 of 83 tasks accounted for at least 99.9991% of active time. Minimum tick retention was 99.60% and maximum vCPU runnable-queue wait was below 0.10%. One additional reference attempt stayed at waypoint one after repeated AUTO-mode position rejections and timed out without taking off. Its replacement used the same configuration and seed. [All 83 task rows](2026-12-02-arducopter-lookup-state-per-task.csv)

## Interpreting the result

The pass activated. In a separate reference flight, 37.00% of 8,197 active-callback host instruction-pointer samples landed in ordinary lookup and 5.43% in ARM state construction. With the pass on, 32.72% of 8,570 samples landed in ordinary lookup, 4.01% in a proven-state lookup function, and 4.77% in ARM state construction. A populated slot still needs validation and the program still executes the rest of each callback. With less than one in ten steady lookup hits eligible, the measured per-call saving is small compared with flight-to-flight variation. Six throughput pairs favored the pass and two favored ordinary lookup. The pair estimates ranged from −4.76% to +1.92%.

The rare `AP_Vehicle::check_motor_noise` callback showed a −17.15% point estimate and was the one task whose unadjusted interval excluded zero. It accounted for 0.00313% of reference active time. Only 275 reference and 323 candidate samples hit this callback over all flights. The steady trace took the early-exit path, and the deployed cache comparison found no rewritten lookup in the executed callback, its scheduler wrapper, or the callees on that path. An exact paired sign-flip test gave an unadjusted two-sided p-value of 0.03125, which does not survive adjustment across 81 measured tasks. The data do not establish a pass-caused slowdown in that callback.

## Dynamic returns and proof coverage

In the fresh ArduCopter training mission, the `BX LR` at guest address `0x08006516` returned to six different PCs over 466,732 steady transfers. Scopt proved the same non-Thumb fields across all six destinations. Its proof depends on the instructions, the captured entry state and the matched QEMU CPU layout. The trace provides an independent check.

Before final O4 linking, the proof admitted 4,028 of the profiled public lookup sites. They accounted for 26,352,725 of 253,880,027 whole-mission lookup calls (10.38%). Across 10,899,849 exact, unflagged steady lookup hits at certified sources, the observed destination matched every proven field. This included 2,371 distinct source/destination pairs. The 251 observed transfers where the non-PC entry key changed all came from excluded sites.

After all O4 transformations, **4,026 public lookup sites** were rebound, including 991 that read the Thumb bit live. Those sites accounted for **25,609,370 whole-run lookups (10.09%)** and **10,593,227 steady hits (9.37%)**. Both caches had the same header and all 53,074 public record descriptors were byte-identical. A comparison of every public body, including search data and padding, found differences only in the single lookup pointer at each of the 4,026 sites. Every new pointer resolved to its expected function in the captured QEMU executable. The six-target return remained eligible in the final cache.

Guest memory operations explain most of the exclusions. TBs with a guest-memory path accounted for 221,652,790 lookup calls, including 34,954,676 in blocks that also called other helpers. A guest memory access can reach an emulated device with CPU side effects. The first implementation keeps ordinary lookup on those paths. Training counts include startup and other work outside the active callback measurement.

## Cost of a warmed lookup

On the release build, a Cortex-M4 fixture alternated between two populated firmware-PC slots, checked the returned host pointer on every iteration, and measured three helper implementations in balanced order over twelve blocks of 250,000 calls per implementation. This diagnostic isolates lookup cost.

| Implementation | Median ns per call | Paired reduction in time, 95% interval |
|---|---:|---:|
| Ordinary lookup | 10.86 | Reference |
| All ARM translation fields proven | 9.50 | 13.37% [11.71%, 15.01%] |
| Thumb bit live, other fields proven | 9.58 | 12.99% [11.13%, 14.82%] |

The runtime fixture also exercised different branch targets, a cleared Thumb bit on an invalid interworking branch and a return through a UsageFault handler. The faulting instruction retained the expected stacked PC and INVSTATE indication. An MPU execute-never case retained the expected instruction-access fault. Breakpoints, single-stepping and a forced lookup miss were checked separately. [Maintained runtime test](../../../third_party/common/qemu/tests/tcg/arm/test-scopt-lookup-state.py)

## Offline replay with Z3

On the same ArduCopter training snapshot (`6cc1f2e7…`), the original verifier
and the Z3-backed verifier classified all 26,142 candidate lookup calls
identically. Both proved the full non-PC key at 3,035 sites and needed the
live Thumb bit at 993 sites. These sites account for 10,899,849 of
113,027,489 steady lookup hits (9.64%) before publication and pool-slot
checks. The replay measures proof coverage only.

The fallback examined 1,054 sites with writes to key fields. At 946 of 993
Thumb-only sites, Z3 found a counterexample under the model's entry assumptions.
Another 46 contained an instruction without exact semantics, and one read CPU
state outside the modeled stable fields. All 993 retained the live-Thumb lookup.
Of 61 sites with potential IT-state changes, Z3 found counterexamples at 58.
The other three contained an instruction without exact semantics.
Guest loads or stores occur in 21,339 of the 22,114 sites that retain the
generic lookup. Those accesses need evidence about RAM and MMIO effects
before the compiler can rely on the CPU state they leave behind.

A separate offline query asked whether those 61 blocks establish a *different*
constant IT state. Z3 proved an outgoing value of zero at 58 sites, and a matching
lookup helper existed for each. Together they account for 200 of the 113,027,489
steady lookup hits (0.00018%). The remaining three sites account for 15 hits.
This diagnostic did not change the pass or trigger a new timing run.

## Which lookup targets are statically known?

The 9.64% figure above measures how often scopt can reuse ARM translation state.
To measure guest-PC knowledge, we joined the same snapshot’s captured static exits
and guest instruction indices to the hash-matched firmware ELF and steady profile.
The census uses exact, unflagged in-snapshot transitions. The training collector
disables chaining, so the counts describe which exits executed during training.

| Steady transitions | Transfers | Destination evidence |
|---|---:|---|
| Ordinary TB-chaining slots | 959,907,592 | Each slot's captured target matched the observed guest PC. |
| Lookup with one captured static off-page destination | 55,678,623 | One lookup marker and one static exit at the same guest instruction, with matching target. |
| Lookup with both destinations of a conditional branch captured | 8,887 | Seven source TBs at a page boundary. |
| Other lookup hits | 57,339,979 | No static off-page destination recorded. Of these transfers, 43,804,158 came from sources observed to reach multiple PCs. |

Together, the first three rows account for 94.66% of the 1,072,935,081
ordinary slot and lookup transitions in this census.

Of the 113,027,489 lookup hits, 47,466,294 came from 7,042 unpredicated immediate
Thumb calls at the end of multi-instruction TBs. The direct-call translator
requires a single-instruction source TB. For 969 of those multi-instruction TBs,
scopt also proved the full non-PC ARM key at lookup. They account for 5,227,971
training hits. Direct linking additionally requires a compatible live destination,
valid mappings and the existing interrupt and debug semantics.
[Direct-call admission](../../../third_party/common/qemu/target/arm/tcg/translate.c#L3056)

For example, the fourth instruction of the TB at `0x08100800` is
`0x08100806: BL 0x0845bb28`. An independent query of the generated host code
certified the guest PC field as `0x0845bb28` at lookup. All 1,054,720 steady
lookup hits agreed. The published cache specialized this site's lookup helper.
At the other extreme, the public `BX LR` at `0x08006516` actually returned
to six PCs. A fixed return target there requires caller-specific evidence.

The memory gate also excludes cases with statically known data addresses.
For instance, `chThdGetSelfX` at `0x084ee074` materializes `0x2001a30c`
and loads a word from that SRAM address before returning through LR. The
site accounted for 393,727 steady lookup hits. A narrow screen found 31 such
fixed-address SRAM word loads and 1,012,144 hits (0.90% of steady lookup hits).
The key verifier rejects the
block on the presence of a guest memory access, before consulting Z3 about
field preservation. This example exposes a separate opportunity to model
the effects of mapped RAM accesses.
[Memory admission](../../scopt/scopt/analysis/lookup_state.py#L171)
