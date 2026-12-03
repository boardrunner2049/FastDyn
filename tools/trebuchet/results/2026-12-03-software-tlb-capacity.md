# Software-TLB capacity on Cortex-M4

Three profiles of the deployed broad-memory O4 ArduCopter image put 825 of 21,974 task-active host samples (3.75%) in QEMU's guest-memory translation tag or refill routines. The refill subset accounted for 568 (2.58%). The largest counts were in `read_AHRS` (335 of 8,968), `update_flight_mode` (187 of 6,442) and `motors_output` (91 of 1,829). QEMU's software TLB caches translations for guest RAM, flash and devices. It can also supply instruction fetches. The sampled stacks do not identify the access kind in every case. [Deployed O4 profile](2026-12-03-arducopter-post-memory-profile.md)

The tested Cortex-M4 uses 1 KiB guest pages. Each CPU MMU mode begins with 256 direct-mapped slots and an eight-entry victim array. A displaced main entry can move into that array. QEMU grows or shrinks the main table when it flushes the mode. Continuous access to colliding pages can therefore cause repeated work between flushes. This table is independent of the firmware index that returns the host address of a translated block. [QEMU TLB initialization and resizing](../../../third_party/common/qemu/accel/tcg/cputlb.c) · [Default geometry](../../../third_party/common/qemu/accel/tcg/tlb-bounds.h)

## Controlled guest timings

Five builds used the same QEMU addresses and identical running lookup code. Three cold immediates in `tlb_init` set the entry allocation, its mask and the metadata allocation. The 256-slot build reproduced the full-O4 release `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f` byte for byte. Every timed guest made 15,728,640 checked scalar loads, read their addresses from flash, and verified the expected sum after each of 3,840 sequences. Evictions were observed separately at the two semihosting boundaries on the same binaries. The active MMU mode was 1. All ten counter runs recorded zero full, partial or elided flushes.

| Guest working set | QEMU slots | Primary evictions | Throughput vs 256, paired 95% interval |
|---|---:|---:|---:|
| 64 shuffled pages | 256 | 65,281 | Reference |
| 64 shuffled pages | 512 | 65,281 | +0.19% [−0.06%, +0.43%] |
| 64 shuffled pages | 1,024 | 65,281 | −0.03% [−0.65%, +0.58%] |
| 64 shuffled pages | 2,048 | 65,281 | +0.04% [−0.31%, +0.39%] |
| 64 shuffled pages | 4,096 | 65,281 | +0.14% [−0.20%, +0.47%] |
| 637 pages with deliberately colliding pairs | 256 | 9,047,041 | Reference |
| 637 pages with deliberately colliding pairs | 512 | 2,411,521 | 3.37× [3.36×, 3.39×] |
| 637 pages with deliberately colliding pairs | 1,024 | 72,962 | 11.75× [11.69×, 11.80×] |
| 637 pages with deliberately colliding pairs | 2,048 | 72,962 | 11.79× [11.76×, 11.82×] |
| 637 pages with deliberately colliding pairs | 4,096 | 72,962 | 11.77× [11.73×, 11.81×] |

The 64-page controls all retained the same number of usable entries and evicted exactly the same number of translations. In the deliberately colliding fixture the number of primary evictions dropped by 99.19% with 1,024 slots; adding further slots left this count unchanged. Moving only the flash address list to a noncolliding index reduced the fitting control from 65,281 evictions to zero at every size. It also removed all 72,962 residual evictions in the 637-page fixture at 1,024 slots. At 256 that same relocated fixture still evicted 9,050,881 entries. The component magnifies this mechanism by design. It provides no estimate of mission throughput.

Fifteen five-way blocks per fixture used a seeded capacity order. Whole blocks qualified only with zero vCPU major faults, ≤1% host memory pressure, ≤5% vCPU runnable delay, ≤20% sibling occupancy and ≤5 percentage points of sibling occupancy spread. The fitting workload qualified 12 blocks in 54 attempts; the deliberate collisions qualified 14 in 36. Blocks hitting the eight-attempt cap stayed visible. Using all 15 first attempts, 1,024 slots changed throughput by −0.78% [−2.15%, +0.62%] and 12.13× [11.49×, 12.80×] respectively. [All first attempts and qualified block times](2026-12-03-software-tlb-capacity-blocks.csv)

## Measured evictions in the full O4 ArduCopter mission

The warm five-waypoint mission restored 2,030,911 translation records, activated all 14 WHOPR regions, completed landing and exited cleanly. From mission start to landing, a passive host reader inspected QEMU's existing software-TLB metadata. Across 102 observations spanning 20.273 seconds, MMU mode 1 stayed at 256 primary slots. The victim-insertion index rose from 1,762,813 to 3,472,822, recording **1,710,009 displacements from primary slots**. Full, partial and elided flush counts were unchanged. A victim hit swaps existing translations without incrementing this counter, so the count covers a specific kind of displacement. The deployed runtime's occupied-entry statistic had underflowed and could not measure occupancy. [Separate accounting diagnosis and native regression](2026-12-03-software-tlb-occupancy.md)

Of 794 observations of conflicting primary and victim page pairs, larger tables would assign the two pages to distinct primary slots in 342 cases at 512 entries (43.1%), 610 at 1,024 (76.8%), 632 at 2,048 (79.6%), and 686 at 4,096 (86.4%). The samples include 176 distinct unordered pairs. They include flash–flash aliases such as `0x08012c00` / `0x08252c00` and flash–SRAM aliases such as `0x08083400` / `0x20003400`. These fractions describe observed residency; a smaller table can still serve consecutive accesses out of the victim array.

A third Cortex-M4 fixture replayed 256 pages from those real conflict pairs. It drew pairs by observed residency, shuffled their order, and mapped the equivalent low 12 guest page-index bits into private SRAM. It therefore stresses observed aliases without reproducing the original order of guest accesses. All 15 checked blocks qualified across 35 attempts.

| Slots | Native primary evictions | Throughput against 256 slots, paired 95% interval |
|---:|---:|---:|
| 256 | 8,029,440 | Reference |
| 512 | 4,926,720 | +44.01% [+43.48%, +44.55%] |
| 1,024 | 1,885,440 | 3.07× [3.06×, 3.08×] |
| 2,048 | 1,466,880 | 3.71× [3.69×, 3.73×] |
| 4,096 | 898,560 | 5.15× [5.12×, 5.17×] |

## Registered full-O4 throughput comparison

The first mission comparison uses 1,024 slots, which separate more than three quarters of the sampled pairs. The source option `CONFIG_FASTDYN_TLB_INITIAL_BITS=10` changes only cold allocation and its mask. The ordinary build reproduced release `5829863d` byte for byte. The compiled 1,024-slot entrant `adfe8bdc402c19635a861b5d23762f3acd45b36f763a4fbe02b9c46364912abd` matches the 1,024-slot diagnostic image outside its link-generated build-ID section. The entrant keeps ordinary flush behavior and occupancy bookkeeping. Raising all sixteen MMU modes from 256 to 1,024 slots requests an additional 864 KiB per vCPU for the 32-byte primary entries and their 40-byte metadata. [Optional source change](../../scopt/patches/qemu-softtlb-initial-bits.patch)

The entrant receives its own sealed firmware production, training, four-partition WHOPR, helper specialization, native inlining and broad-memory TB chaining. Eight balanced pairs compare fixed-mix throughput over 83 callback names, against the previously qualified 256-slot O4 runtime. Both arms read their existing eviction and flush counters at the boundaries outside the task meter. The whole-mission throughput result is pending.
