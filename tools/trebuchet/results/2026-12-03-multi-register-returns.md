# Specializing the lookup after a multi-register Cortex-M4 stack return

Scopt’s opt-in `--lookup-multi-ram-returns` increased throughput by **11.02% [9.92%, 11.99%]** over the ordinary sealed replay on the new compact-index QEMU with direct native-entry calculation. The guest executed 2,040,376 two-word returns per timed arm. Rebinding the hot lookup at identical host addresses gained **10.70% [9.31%, 12.10%]**. Eight whole-mission pairs have been registered against O4 with the existing single-load return optimization. [Scopt source and integration](../../scopt/scopt/ram_returns.py) · [Pass and options](../../scopt/docs/O4.md)

## Why O4 missed these returns

A Thumb `pop {r2, pc}` reads two words. The existing stack-return pass admitted exactly one guest load, so a multi-register return kept the generic ARM state getter even when all its reads reached RAM. The new pass accepts an entire group of verified native loads belonging to one final guest instruction. On the existing TLB-hit path, it rebinds the lookup helper to reuse proved translation flags while reading the destination PC and Thumb bit live. It introduces no target prediction, new hot-path guard or additional warm-path instruction. Each existing slow memory stub resumes at the corresponding point in one cold copy. That copy uses ordinary lookup even if a later access hits RAM. The next-TB lookup still executes.

In the current complete O4 training image, 528 public sites passed this proof, with 1,531 verified native load return addresses. They accounted for **4,904,723 of 55,267,446** observed return lookups, or **8.87%**. The independent active-task samples attributed **571 of 5,600** return-lookup samples to those sites, or **10.20%**. The three flight counts were 189, 195 and 187. The existing single-load pass covered a separate 8,110,931 training returns. Their combined coverage is 23.55% of observed return lookups. These figures describe eligible events; each still dispatches to the dynamic PC.

The maintained emitter matched the experimental outputs at every admitted site. It reproduced the previous 1,804 published one-load records including all 634 relocated records byte for byte. Live Cortex-M4 tests exercised normal SRAM, two MMIO reads, even-PC invalid Thumb state, a read watchpoint on each word and an MPU fault on the second word. The guest observed the original POP fault instruction, original SP and committed first register. An exception return through the same PC in handler mode kept its ordinary behavior. [Cortex-M4 fixture](../../scopt/tests/qemu/ram_returns.py)

## Timed Cortex-M4 replays

The firmware provided the destination order. Filtering to the 256 most frequent PCs retained 255,047 of 524,288 visits in order. At each retained PC the fixture executes a two-word stack return. The guest validates the input signature, marker data, sentinel and final stack position. Three arms share one guest and one QEMU. The placement control keeps the generic lookup, with the same new public addresses and cold code as the treatment. Both moved 512 records and added 51,712 native bytes. Each executable had eighteen qualified, counterbalanced triples. The endpoint is completed returns per vCPU second. Intervals are paired 95% bootstrap intervals.

| QEMU | Specialized vs original | Specialized vs identical placement | Placement only vs original |
|---|---:|---:|---:|
| Measured full O4 release `5829863d` | +15.19% [14.72%, 15.81%] | +13.68% [13.02%, 14.35%] | +1.33% [0.79%, 1.89%] |
| Compact index and direct native entry `b478075d` | +11.02% [9.92%, 11.99%] | +10.70% [9.31%, 12.10%] | +0.29% [−0.65%, 1.31%] |

Across all first attempts, the complete rewrite gained 16.26% and 11.74% respectively. The replay uses a synthesized two-word return at each address and selects frequently visited targets; the real mission contains other instructions and return sizes. [Per-arm vCPU times and quality indicators](2026-12-03-multi-register-returns-blocks.csv)

## Mission comparison

The existing single-load O4 control is `5aa958d864638e16ca958a3eb5cd44f6f932deeb2e29dd1e08f999bbb0ac5925`, on QEMU `5829863d`. Both arms run the same five-waypoint ArduCopter firmware with immutable sealed code, IRQ-preserving O4, four WHOPR partitions, helper specialization and inlining, and memory-call TB chaining. The candidate adds only `--lookup-multi-ram-returns`. The primary endpoint uses a fixed mix of 83 scheduler callbacks. A full byte comparison checks the control public and private cache before applying the new pass. Host quality measurements include activity on the vCPU and I/O thread’s physical siblings. Eight matched pairs were registered.

The maintained candidate enabled 1,054 multi-register edits in the full O4 cache. It reproduced the existing control cache byte-for-byte immediately before the pass. The sealed candidate flew all five waypoints and landed, with all 14 WHOPR regions active. The hot artifact is `3094948d5ff47bd353ab8a2a64aa3d8da144cc68874a26e4f60094e0dd97cb96`. The independent qualification establishes that the configuration ran successfully. The registered per-task throughput comparison is in progress.


The first timed control waited 22 minutes 11 seconds for the shared flight lane. The guest launched another 232 seconds later, after the host quiet check and private cache preparation. Its required MAVLink client timed out before receiving a heartbeat and exited at 120.97 seconds. The plant became ready at 124.37 seconds. The sampler recorded an invalid flight with zero observed waypoints, retained the original attempt and queued its registered candidate partner. The remaining emulator was stopped after verifying the client exit, absent mission-start marker and owning process tree.

During the first 119.6 seconds after guest launch, 299 host observations measured 51.74% mean memory stall and a peak ten-second value of 65.64%. A concurrent snapshot importer had 32 workers syncing code files, and the emulator was observed waiting for disk. These observations leave the individual contributions to startup delay unresolved. Subsequent arms apply the original quiet check after input staging, immediately before guest launch. They reuse the SHA-256 of an unchanged qualified source after checking its device, inode, length and nanosecond modification and change times. A changed source requires a new byte-level verification against the qualification. The mission timing window, acceptance thresholds, original arm order and paired replacement rules still apply. No callback throughput was measured on the failed startup.
