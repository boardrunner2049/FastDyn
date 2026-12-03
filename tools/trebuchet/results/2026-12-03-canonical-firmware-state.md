# Reserving the firmware index for one ARM translation state

The dominant ArduCopter state accounted for **74,923,591 of 74,966,541** eligible residual lookups in training (99.943%). Reserving the flat firmware index for that state reduced throughput on an ordered lookup replay. At identical native addresses, replacing the two descriptor operands with constants changed throughput by **+0.06% [−0.75%, +0.87%]**. The ordinary QEMU lookup remains the production choice.

## Training coverage

The input was the ordinary ArduCopter capture `191db8b4…`. The census used steady-phase `lookup_hit` edges with exact public source and destination records and no exceptional flags. It bound duplicate IDs by their occurrence in that original capture. Removing the 10,871 broad-memory and 1,864 simpler directly chained source records left 8,331 destination PCs.

| Destination flags | cs_base | cflags | Residual lookup events |
|---|---|---|---:|
| 0x10 | 0x800400 | 0xff002000 | 74,923,591 |
| 0x10 | 0x80040d | 0xff002000 | 42,932 |
| 0x10 | 0x800409 | 0xff002000 | 18 |

Only two destination PCs had more than one key. A separate chronological sample from linked O4 contained 524,288 destination PCs across eight mission windows. Of those, 523,979 had just one state in this training data, 308 had two, and one had no match. The linked sample recorded PCs only. Training deliberately disabled TB chaining to collect its edges.

The deployed public lookup-state rewrite selected 1,164 fixed-key and 978 live-Thumb sources. Joining their unique helper-pool pointers and the original record identities attributed 2,635,330 residual training events to the fixed wrapper (3.52%), and 3,539,332 to the live-Thumb wrapper (4.72%). Their shared C entry receives the key across a translation-unit boundary. The generic experiment below retained both comparisons for these wrappers.

## Ordered replay

The four-sweep Thumb guest replayed the same 524,288 chronological destinations per sweep and checked its input and completed work. The release was the compact, two-base QEMU from study 54. The candidate retained the same slot width and stored only TBs with flags `0x10` and `cs_base=0x800400` in the flat index. Alternate states used the existing 4,096-slot per-vCPU jump cache. A warm hit still checked the live atomic TB compilation flags. The candidate's original source build changed native block placement. A second pair shared native layout, branch addresses, padding and filtered cold insertion. Only the operands at ten compare instructions differed across the pair.

| Replay input | Source build vs release | Constants vs descriptor reads at the same address | Qualified quartets |
|---|---:|---:|---:|
| Dominant state, FP registers enabled and context established | **−5.00% [−6.04%, −3.95%]** | **+0.06% [−0.75%, +0.87%]** | 8/12 |
| Original replay reset state, flags 0x110 / cs_base 0x800408 | **−50.44% [−50.99%, −49.87%]** | **−0.14% [−1.27%, +1.00%]** | 9/12 |

Each dataset had twelve randomized, balanced four-arm blocks and at most four original-order attempts per block. vCPU time covered the measured transfers between semihosting barriers. Qualification required zero major faults, runqueue share ≤5%, memory PSI ≤1%, SMT sibling share ≤20%, a sibling-load spread ≤5 percentage points and no competing vCPU on the observer's checked core pair. The first attempts of all twelve blocks gave −5.02% and −50.61% for the two source comparisons. Intervals are paired two-sided 95% t intervals on log throughput ratios. Physical CPU 11 ran the emulator, CPU 3 collected timestamps, and sibling 27 was monitored. [Measurements for every block and attempt](2026-12-03-canonical-firmware-state-blocks.csv)

For the dominant state, each executable made 2,097,156 lookup-helper calls and five full hash lookups between the timed barriers in a separate counter run. The new source lowered the independent key checks into two `setcc` instructions and an extra boolean test. The TB fields at offsets 8 and 16 share the same cache line as the mandatory compilation flags at offset 20. The source change therefore retained the descriptor-line dependency. The matching layout with descriptor compares was itself 4.97% slower than the release. The operand-only comparison found no detectable gain. This identifies an adverse generated-code effect; the contribution of individual instructions and their placement remains unresolved.

For the alternate state, both executables again entered the helper 2,097,156 times. The candidate ran 2,097,194 small-cache probes and 503,724 full hash lookups, versus five of each in the release. The refill probe also serves dispatcher lookups. Routing all 5,957 distinct destinations to the much smaller cache caused repeated misses. First-use startup work and checksum validation were outside the timed interval. Sealed replay verified its checksums and completed the same guest work on all four executables.

## Invalidation and state changes

A Cortex-M4 guest called one target six times in each of three phases. The guest established an FP context, cleared it, and reestablished it. The candidate preserved the first state's flat entry throughout. Five warmed alternate calls returned a different, correct host TB through the small cache with zero full-hash calls. The first return to the original guest state used the original flat entry. An actual `tcg_flush_jmp_cache` then caused one full refill on the next transfer. Release, candidate and both same-address controls returned the same guest results.

A separate guest warmed both states at an instruction at the end of a page. It modified the first instruction on the next page and executed the new value in both states. All sixteen combinations of raw or ELF input, index on or off and the four executables passed. Startup settings, live single-instruction and logging changes, and debugger single-step produced 68 matching Cortex-M4 observations per executable. The live atomic compilation-flag check remains necessary because physical TB invalidation can mark a TB invalid while a concurrent fill still holds its pointer.

These measurements apply to the emulator's lookup component. Whole-mission per-task throughput for this policy was not measured.
