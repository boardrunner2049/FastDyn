# Sharing the logging and profiling check on a successful TB lookup

The executable with a shared notification flag measured **−0.14% [−1.02%, +0.75%]** with inline notification and **−0.37% [−1.09%, +0.35%]** with notification in a separate cold function. The reference includes scalar firmware-index hits and per-vCPU compilation flags. Both comparisons used sixteen qualified paired blocks on the ordered ArduCopter lookup replay. Keep the existing logging and profiling checks in O4. The new flag saved a read on a quiet lookup, but the source builds showed no throughput improvement. There is no mission task-throughput result for this design. [All timing attempts](2026-12-03-lookup-observer-blocks.csv) · [Reference configuration](2026-12-03-scalar-and-mode-flags.md)

## Notification and publication

After a successful lookup, QEMU checks whether it should log the translation and whether the SuperCache profiler should receive a lookup event. Production timing normally has both disabled. A single 32-bit word with independent logging and profiling bits lets the common case return after one read. When an observer is active, the original log formatter, profile counter and target information still apply. We tried inline handling, a separate cold function, a guard around the original checks and an x86 memory comparison. The separate logging/profile owners combine their bits with atomic updates.

Moving logging publication into the existing late callback introduced a real race. A debugger held a public HMP writer immediately after it enabled the canonical log mask. A second MTTCG thread executed the same warmed native lookup while the aggregate bit was still zero. Its execution log disappeared. The repaired callback publishes the bit before enabling the canonical mask and clears it after disabling the mask. Registration takes the logging mutex and reads the current mask. The profiler similarly publishes before activating and clears after deactivating. Existing canonical observers finish deciding whether to record an event during a transition. Both corrected source shapes and the reference produced the expected enable and disable events in this interleaving. [Portable two-thread regression fixture](../experiments/firmware_index/check_log_switch.py)

Across 72 startup and live log/profile cases per checked image, including CPU and execution logging, address filtering and no-chaining transitions, the guest observations and profiling edges matched. On the ordinary ordered-replay profile, the original, inline, guarded and memory-test builds agreed on 5,977 translated blocks, 8,085 edge rows, 2,621,445 lookup hits and the canonical profile digest. The IRQ/MPU/watchpoint fixture retained 108 SysTicks, stacked-PC checksum `0x5d7cc1be` and the original 3,195-row register trace.

## Why a fixed-layout win disappeared in the source build

| Control and candidate | Throughput change | Paired 95% interval | Qualified blocks |
|---|---:|---:|---:|
| Inline shared check vs reference, independently linked | −0.14% | −1.02% to +0.75% | 16 |
| Cold notification function vs reference, independently linked | −0.37% | −1.09% to +0.35% | 16 |
| Inline shared check vs original body, same entry, forward / reverse placement | +1.63% / +1.80% | +0.81% to +2.46% / +0.94% to +2.65% | 16 each |
| Cold notification vs original body, same entry, forward / reverse placement | +2.45% / +1.55% | +1.53% to +3.38% / +0.87% to +2.24% | 16 each |
| Updated writers, unchanged reader vs reference | −0.16% | −0.79% to +0.47% | 16 |
| Guard original canonical checks vs reference | −0.21% | −0.81% to +0.40% | 16 |
| Tail-call cold notification vs reference | −0.14% | −0.95% to +0.69% | 16 |
| Guard / tail call vs updated writers with unchanged reader | −0.05% / +0.03% | −0.92% to +0.83% / −0.97% to +1.04% | 16 each |
| Inline / cold handling vs updated writers with unchanged reader | +0.02% / −0.60% | −0.87% to +0.92% / −1.65% to +0.46% | 16 each |
| Single-site aggregate with a **taken** quiet-path branch vs original checks | −0.86% | −1.53% to −0.18% | 16 |
| Single-site aggregate with quiet **fallthrough**, register / direct memory comparison vs original | +0.25% / +0.92% | −0.49% to +1.00% / −0.39% to +2.25% | 16 each |
| Direct memory vs register comparison, same fallthrough epilogue | +0.67% | −0.57% to +1.92% | 16 |
| Taken vs fallthrough, same aggregate, register test and return address | **−1.81%** | **−3.18% to −0.42%** | 16 |

Single-stepping an actual warmed lookup showed 88 instructions and 28 explicit reads in the release, 87 and 27 in the portable inline/guarded builds, and 86 and 27 for an x86 direct memory comparison. The fixed-site controls add a common jump to select the tested code. Their quiet fallthrough paths executed 89, 88 and 87 instructions for the original, register and memory versions, respectively. All three performed one explicit write.

The original two checks fall straight through to the return when logging and profiling are off. The first single-site aggregate instead took a conditional jump to that same return. To test this difference directly we kept the gate, loaded word, register, TEST, short conditional jump, notification slow path and return address fixed. The quiet path used exactly 88 instructions and 27 reads in both binaries. The taken variant jumped two bytes over an unconditional cold-path jump. Its TEST and conditional branch moved two bytes earlier. It lost 1.81% across 16 of 19 matched attempts. The first-attempt sensitivity was −1.42% [−2.84%, +0.03%]. Both branch directions passed the same 72 public logging/profile cases. This control implicates the placement and direction of the common branch. The two-byte movement prevents a separate cycle attribution to prediction or decoding.

The result at the actual source entry matters for deployment. Duplicating complete bodies in one binary and reversing their order gave repeatable positive results in those layouts. Changing only the source and linking normally barely changed throughput. For the source-inline control, the first-attempt estimate was −0.40% [−1.42%, +0.62%]. For the source-outline control it was −0.12% [−0.76%, +0.51%]. The regression diagnosis above concerns the single-site negative control, while the ordinary source comparison remains unresolved around zero.

## Active logging and profiling

| Ordered replay | Original canonical checks behind the shared guard vs release | x86 direct memory test vs release | Qualified / scheduled blocks |
|---|---:|---:|---:|
| Sealed immutable, both observers off | +0.04% [−1.11%, +1.21%] | −0.18% [−1.23%, +0.88%] | 12 / 12 |
| Execution logging to a filtered address | +0.61% [−0.45%, +1.68%] | −0.28% [−1.62%, +1.07%] | 11 / 12 |
| Profile collection | +0.56% [−0.76%, +1.90%] | +0.30% [−0.79%, +1.41%] | 12 / 12 |
| Filtered execution logging and profiling | +0.53% [−1.15%, +2.24%] | +0.15% [−1.42%, +1.74%] | 11 / 12 |

The three active-observer cases used ordinary warm caches. The logging cases formatted matching events for guest address `0x08404ec4` and wrote to `/dev/null`. Profiling created a real QPROF. The logging-only and combined groups exhausted the original eight attempts in block 2. Every logging-only attempt exceeded the paired sibling-occupancy difference, and some also exceeded absolute sibling use or memory pressure. The combined group encountered pressure or sibling-occupancy failures. The CSV retains all attempts.

Each timed guest replayed four passes over 524,288 destinations from eight observed mission windows, preserving their order. The endpoint was guest work per scheduled vCPU second, between guest-ready and guest-done markers. The quiet and active-observer studies used worker CPU 11, controller 10 and sibling 27. The independent branch-direction comparison used worker 17, controller 3 and sibling 1. Pairs required zero major faults, runqueue time at most 5%, memory pressure at most 1%, sibling occupancy at most 20%, and at most five percentage points of sibling-occupancy difference. A competing guest VM on the physical core also excluded a block. Intervals use paired log throughput ratios and Student's t.
