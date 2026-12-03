# Reusing flagged victim translations on Cortex-M4

On a Cortex-M4 loop that alternates a RAM read with a colliding device read, accepting a still-valid device translation from QEMU’s victim TLB improved throughput by **+56.51% [+55.71%, +57.28%]**. In a short run it cut translation fills on the device page from 67 to one. The emulated device still received all 66 reads. During a five-waypoint ArduCopter flight, the change could have avoided three of 1,619 observed fills (0.185%). All three occurred in IRQ handlers. This experiment establishes a device-conflict improvement. Its effect on whole-mission throughput remains unmeasured.

## How QEMU handles the access

The primary software TLB indexes a guest address by page. On a conflict, QEMU can look among eight recently displaced entries before filling the translation again. The released victim lookup requires the tag to equal the bare page address. A device mapping has a valid page address plus a bit that routes the access through the emulated device. The equality test consequently discards an otherwise reusable translation on every conflict.

The research build accepts two flag bits in that comparison, `TLB_FORCE_SLOW` and `TLB_NOTDIRTY`. The original swap restores both the translation and its full access metadata. The callers reread the live fast and slow flags, including the atomic access path. Invalid subpage mappings still require a fill. The change adds work only to the existing victim scan. The primary TCG memory fast path has the same instructions. The 256-slot release was reproduced byte for byte, SHA-256 `b478075de2229a1d2ef2ae34c02b796b7c12051801dbf9c21f7064384d24b9c5`. The natural 256-slot candidate is `6bd8cc1c17ba90efb95dd0aa92017fa81735db2307a60ffc36c42119f59808ee`.

## Timed controls

Each timed arm completed 524,288 checked iterations under sealed icount and restored a cache bound to that guest and QEMU build. Firmware immutability and zero guest hash checks were verified. The 256-slot conflict study used balanced four-arm blocks. Besides ordinary source builds, two binaries used an AND instruction at exactly the same address. All 28 allocated ELF sections kept their addresses and sizes. Outside the build ID, only the two immediate bytes selecting the allowed flags changed. Separate two-arm series measured the noncolliding device, a collision between two RAM pages and the device conflict with a 1,024-slot primary TLB.

| Throughput in checked iterations per vCPU second | Qualified blocks | Change, paired 95% bootstrap interval | All first attempts |
|---|---:|---:|---:|
| Colliding device, 256 slots, source builds | 7/12 | +56.51% [+55.71%, +57.28%] | +56.54% |
| Colliding device, 256 slots, same instruction address | 7/12 | +56.38% [+54.04%, +58.83%] | +55.42% |
| Added AND control versus unmodified release, both use exact tag equality | 7/12 | +0.37% [-0.42%, +1.13%] | +0.40% |
| Device and RAM in different slots | 12/12 | +0.89% [-0.88%, +2.45%] | +1.57% |
| Two RAM pages in the same slot | 12/12 | -0.56% [-2.03%, +0.91%] | -0.24% |
| Colliding device, 1,024 slots | 11/12 | +57.57% [+55.74%, +59.42%] | +57.14% |

Arms pinned the vCPU and I/O thread to different physical cores. Both runnable waits had to be at most 5% of elapsed time, memory pressure at most 1%, major faults zero, sibling activity at most 20%, and within-block sibling differences at most five percentage points. Eight attempts were allowed per block. The table retains the registered first attempt alongside the estimate from qualifying blocks. Intervals resample whole blocks 10,000 times. All attempts include the raw measurements and gate outcomes. [Timing data](2026-12-03-flagged-victim-translations-blocks.csv)

## What actually changed

Host debugger breakpoints in separate untimed runs counted completed victim lookups, actual fills and calls into QEMU’s NVIC device model. The 64-iteration guest also performs setup and a warm iteration. The ordinary RAM collision already reuses unflagged victims. Moving the RAM and device to different slots removes the device conflict in both builds.

| Checked guest case | Released QEMU | Candidate |
|---|---|---|
| Colliding CPUID reads | 67 fills on the system page, 66 CPUID callbacks | 1 fill, 66 CPUID callbacks |
| Alternately write and read a changing MPU region-number register across conflicts | 131 fills on the system page, 65 register writes and 65 matched register reads | 1 fill, the same 65 writes and 65 matched reads |
| Same device, separate primary slots | 1 system-page fill, 66 CPUID callbacks | 1 fill, 66 callbacks |
| Alternating ordinary RAM reads | 1 fill per RAM page, 65 exact victim promotions per page | 1 fill per RAM page, 65 exact victim promotions per page |

All six QEMU builds also ran one guest that exercises read watchpoints, subpage access protection and writable code. An active read watchpoint trapped at the expected guest PC. The candidate restored the observed page with its watchpoint bit and delivered the trap. A subpage marked invalid remained ineligible even while present in the victim array. The guest took the expected MPU fault at the exact denied address with its load destination unchanged. When the guest modified previously executed RAM, the candidate restored the observed dirty-tracking tag, executed the QEMU invalidation for the affected code, and ran the replacement instruction. Both old and new guest code returned their expected values, 17 and 34.

## ArduCopter applicability

The existing three active-task profiles on the broad O4 mission, QEMU `5829863d`, included 118 victim-lookup samples among 21,974. The recorded native stack and registers recover the guest address and access type in all 118. On this rehost the memory map places 62 of the reads in ROM. Another 52 reads and four writes addressed SRAM. An additional 247 samples on the post-miss refill path had recoverable guest addresses, 178 ROM and 69 SRAM. These are runnable-vCPU samples. Counting eligible translations requires the actual victim tags. In particular, each of the four sampled SRAM writes could have targeted either a clean or a dirty page.

The direct diagnostic for the mission samples all eight access-specific victim tags, their slow flags and the actual requested page on the stock runtime. Its RAM control observed 98 ordinary hits and 158 true misses in 256 calls. Its conflicting-device control observed 128 ordinary hits and 128 discarded MMIO translations. The unmodified broad O4 release completed all five waypoints with 14 active WHOPR regions. An execution breakpoint on the vCPU collected 24 scheduled windows of 128 consecutive victim lookups. Of 420 calls with at least one valid flagged victim present, only three requested a page matching such an entry. All three were reads of the Cortex-M system-control page at `0xe000ec00` during an IRQ. Each tag had `TLB_FORCE_SLOW` (0x100) and its full entry had the MMIO slow flag (0x10). No sampled store or instruction fetch gained a hit.

| Guest activity | Sampled victim lookups | Stock victim hits | Stock fills | Fills newly avoidable |
|---|---:|---:|---:|---:|
| Scheduled task | 2,441 | 1,141 | 1,300 | 0 |
| IRQ | 51 | 2 | 49 | 3 |
| Other | 580 | 310 | 270 | 0 |
| **All** | **3,072** | **1,453** | **1,619** | **3** |

The denominator is the stock refill attempts in the observed windows. Promoting an entry on one access can change later victim contents. These counts describe opportunities in the original runtime. The mission diagnostic collected no candidate timing. Production O4 retains the release comparator.
