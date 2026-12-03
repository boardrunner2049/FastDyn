# One data-TLB check for consecutive Cortex-M4 stack loads

Sharing the first RAM translation across a two-word `POP {r2, pc}` improved ordered return throughput by **8.023% [7.270%, 8.802%]** with an eight-byte-aligned stack and **7.852% [7.337%, 8.362%]** with a stack four bytes past that alignment. Both comparisons start from the experimental lookup specialization for multi-register returns in study 56 and match native code placement. These are Cortex-M4 replay measurements. The five-waypoint ArduCopter throughput effect remains unmeasured. [Study 56](2026-12-03-multi-register-returns.md) · [All timing triples](2026-12-03-stack-load-tlb-blocks.csv)

## Increment over specialized return lookup

The guest replayed 255,047 visits per sweep from a chronological subsequence of ArduCopter return targets at 256 guest addresses. Each selected address executed the same two-word return. The guest checked the result, sentinel and stack position. The two stack layouts used separate guest ELFs. Within each layout the three arms shared the guest ELF, ordered input and QEMU executable. Every arm still looked up the dynamic return PC.

| Comparison | Stack address divisible by 8 | Stack address 4 modulo 8 |
|---|---:|---:|
| Shared data translation vs placement-matched specialized lookup | +8.023% [7.270%, 8.802%] | +7.852% [7.337%, 8.362%] |
| Combined treatment vs original sealed return | +17.608% [16.903%, 18.362%] | +17.279% [16.538%, 17.991%] |
| Specialized lookup with matched placement vs original sealed return | +8.873% [8.522%, 9.191%] | +8.740% [8.282%, 9.203%] |
| Increment over specialized lookup, all first attempts | +7.552% [6.865%, 8.268%] | +7.503% [6.944%, 8.077%] |

Independent inspection of both published replay caches for each stack layout verified identical headers and all 6,235 public record descriptors. Both treatments moved the same 512 records and added 72,192 bytes. Exactly those 512 machine-code bodies differed between the two treatments. The specialized control retained both word-translation checks. Both treatments directed the completed RAM path to the same live-Thumb lookup wrapper and kept the ordinary lookup after a slow access.

Each stack layout used 18 counterbalanced triples, covering all six arm orders three times. All 18 qualified in each layout, after 35 and 31 total attempts respectively. The endpoint was completed guest returns per native vCPU second in the marked interval. Intervals are paired 95% bootstrap intervals on log ratios, with 20,000 resamples. Gates required guest completion, zero major faults, at most 1% memory pressure, at most 5% vCPU and I/O runnable wait, at most 20% sibling occupancy, and at most five percentage points of sibling imbalance within a triple. The vCPU was pinned to CPU 24 and the I/O thread to CPU 26. [All per-triple vCPU times and quality indicators](2026-12-03-stack-load-tlb-blocks.csv)

## Why the first implementation missed valid RAM hits

A two-word return normally reloads the software-TLB index, read tag and host-address addend for its second word. The first implementation strengthened the first word’s alignment test from four bytes to eight. A valid stack at `0x20010004` then took the entire original path even though the words at `0x20010004` and `0x20010008` share a page. In a separate 18-triple comparison against the original return, this implementation gained **4.352% [3.927%, 4.810%]** on the eight-byte-aligned input and **1.096% [0.568%, 1.576%]** on the offset input.

The revised emitter computes the primary TLB slot from the first address as usual. It compares that slot’s read tag against the last word’s address with the original four-byte alignment mask. Within a 1 KiB page, all the word accesses share the read permission and host-address addend. If the group crosses a page, the last page belongs to the adjacent slot and the comparison fails. QEMU indexes its primary array by guest page number modulo its power-of-two slot count, with a minimum of 64 slots. Refills and victim promotions preserve that index. A Z3 check covered modular 32-bit addition, including address wrap and every word in the admitted groups of two, three and four. Removing the slot-index invariant produced counterexamples.

The existing conditional jump handles a miss, watchpoint, MMIO, subpage restriction or misalignment. On a hit, each architectural word load and register write still occurs in guest order. The return preserves SP writeback and checks the target’s Thumb state. The emitter checks the common MMU index and word-access policy, intervening native operations and registers, every original slow helper and its guest restore interval. The demonstrated scope is single-vCPU Cortex-M4 system emulation with the audited x86-64 TLB implementation. An interposed callback that can observe or alter the access requires its own proof.

Against the strict-alignment emitter at matched cold placement, the last-word test gained **1.065% [0.706%, 1.388%]** on the aligned input and **5.087% [4.340%, 5.842%]** on the offset input. In the earlier placement-only control, retaining the original checks while moving records and adding the cold continuation cost **1.316% [0.725%, 1.823%]** and **1.327% [0.997%, 1.670%]** respectively. That cost belongs to the placement and emitted continuation taken together. The primary comparison above holds both constant.

## Faults, interrupts and x86 flags

- A four-word replay used 64 ordinary RAM returns, one MMIO return and one even RAM target that raised the expected invalid-state exception. A read watchpoint on the fourth word stopped at the original guest instruction and SP. Earlier registers held 77, 88 and 99. Both images delivered 54 SysTick interrupts with the same stacked-PC checksum, 194,859,519.
- A group spanning a 1 KiB boundary reached the original path and faulted on the denied fourth word with the original fault PC and address. A separate trial first warmed all four words on a single page, then enabled a 32-byte MPU region that denied its last word. The candidate preserved the first three register writes, fault address, and exception state. This tests invalidation after permission changes inside a TLB page.
- An independent mutation replaced an intervening x86 store with `sete`. The ordinary second TLB comparison left ZF set and stored 1. The early emitter removed that comparison and stored 0. The corrected proof rejects intervening reads of x86 flags after an elided check. Screening the 202 previously admitted mission sources found zero such consumers. Rebuilding the earlier frozen replay bodies with the corrected proof matched all 512 checked records in each of six placement/emitter cases.

## ArduCopter coverage

The proof admitted 137 two-word, 46 three-word and 19 four-word public return sources. Together these 202 sources accounted for 2,940,206 of 55,267,446 exact steady-training return transfers. Independently sampled full O4 flights attributed 348 of 5,600 return-lookup samples to these sources, out of 21,974 active samples overall. Training counts describe visits, and the profiler sampled lookup time. Neither directly counts executed second-word TLB checks. The `--group-stack-loads` option is available in scopt and defaults to off.

The measured QEMU SHA-256 was `b478075de2229a1d2ef2ae34c02b796b7c12051801dbf9c21f7064384d24b9c5`. Guest SHA-256 values were `8c5510878540ff9bcc0364b4007b4cf4f59e07c6e6fdf6ff5eb6f5e4ecf5ed13` for the aligned stack and `2f38ca6fa8e646baeb520ddd8e4b4cac7c408037d1b9430db29f9c4e9f73311c` for the offset stack.

The maintained emitter reproduced all 2,048 checked native bodies from the benchmark across both stack alignments and lookup forms. The release binds the page-tag contract to the two audited older executables or to a read-only ABI marker exported by newer QEMU builds. scopt reads the marker during preparation. A third, independently rebuilt executable passed the four-word guest tests through the CLI. The full O4 comparison keeps both return options enabled and toggles only grouped stack loads. [FastDyn source, option and tests](https://github.com/boardrunner2049/FastDyn/commit/4ad57855b38a0d75bc59635b5fec47eedc4f4031) · [QEMU producer contract](https://github.com/boardrunner2049/qemu/commit/8b8ca0c51c97a05877d8f18454d43d6ae8aa6621)


## Full O4 mission qualification

The group-stack-load build emitted 468 grouped stack-return sites plus 586 other multi-register return sites, covering all 1,054 edits of the comparison control. Both artifacts also contain 1,804 single-load return edits and 10,871 memory-call TB-chaining edits. The candidate hot artifact is `9a944dc0b815766d9c3466e4d10b477ed8cbd3ffeff7afb87ab7c65b290bbd5e`. Its qualified sealed cache has SHA-256 `1c5dbbf798820728dc544a721eefbc8d7167956c7ded71a1a2fdeb4b383333db`.

The five-waypoint AUTO mission landed with exit status zero. The restore validated 2,030,911 records, installed 12,665 direct links and performed zero guest-code hash checks. All 14 WHOPR regions activated. The per-task comparison entered its eight registered pairs after qualification. The flight establishes correctness and activation on this mission. Incremental whole-mission throughput remains pending.
