# Host page backing for the firmware PC index

In three ArduCopter flights using O4 with broad memory-call TB chaining, 3,339 of 5,801 samples inside `helper_lookup_tb_ptr` landed at two instructions beside the loads of the firmware-index slot and the target TB header. Changing only the host page policy for the existing flat pointer array improved a Cortex-M4 lookup benchmark. The first 32 ArduCopter mission flights measured −0.23% for the two selected regions, with a paired 95% interval from −2.21% to +1.79%. The prespecified observer-quality replacements are still running. [Task-active native profile](2026-12-03-arducopter-post-memory-profile.md)

## What was measured

On x86-64, the firmware index uses one 8-byte TB pointer per guest Thumb halfword. The ArduCopter ELF range occupies 20,680,704 bytes of logical slots after rounding to the firmware index page size. After excluding the source TBs covered by broad memory-call chaining and multi-instruction call chaining, the exact public training profile contained 74,966,541 successful lookups at 8,331 distinct target PCs. The target slots spanned 1,002 ordinary host pages in eight 2 MiB regions. The hottest 63, 293 and 572 ordinary pages accounted for 50%, 90% and 99% of visits.

Of the 5,801 sampled native PCs, 2,038 were at offset `+0xc1`, immediately after the indexed TB-pointer load. Another 1,301 were at `+0xcc`, after the first dereference of that pointer. Their combined share was 57.6%. The equivalent pair in the proven-state lookup helper accounted for 271 of 477 samples. Instruction sampling identified the code region. These runs supplied no hardware counter for data-TLB misses or memory latency.

The guest fixture used a fixed sample of 65,536 destination PCs drawn with replacement from the measured frequencies. At those addresses it placed a Thumb return instruction. Each iteration loaded a destination, called it indirectly and returned through the emulator. A checksum covered every destination in order. The samples touched 4,653 distinct targets on 778 ordinary index pages. The clustered guest sorted identical 256-entry windows by address. A third guest alternated the two most frequent targets. These are synthetic execution orders. The guest firmware mission runs its original code and supplies the end-to-end test.

## Page policy

The experimental FastDyn QEMU setting is `QEMU_TB_FIRMWARE_INDEX_PAGES`. Leaving it unset selects the original allocator. The `small` and `huge` settings request ordinary or transparent huge pages on the same aligned anonymous mapping. The `mask:0x102` setting requests huge pages only in regions 1 and 8. Region zero starts at the first slot in the array. Allocation happens at firmware registration. TB publication, invalidation and the warm lookup execute the same code for every setting in a given binary. Linux `/proc/PID/smaps` provided the actual backing, resident memory and advice flags. [QEMU experiment patch](../../scopt/patches/qemu-firmware-index-pages.patch)

The offline planner ranked regions by visits outside their 64 hottest ordinary pages, then selected the top two under a two-region budget. Regions 1 and 8 had 3,155,108 and 2,718,519 such visits. Region 0 was next at 741,128. The choice and the timing criteria were recorded before the selective run. The allowance of 64 is a tested heuristic. It is configurable and needs independent workload validation. [Offline planner](../experiments/firmware_index/page_plan.py)

## Results

The first 16-block study used a 2,097,152-iteration timing window. All-huge versus small measured **−1.29% [−7.41%, +5.23%]** on the frequency-weighted guest. The large negative contribution came from block 13, where the huge arm took 88.22 ns per iteration and the small arm 56.02 ns. The sibling hardware thread was busy 83% of the huge arm and idle throughout the small arm. The clustered guest measured +1.96% [+0.99%, +2.93%]. The two-target estimate was −0.22% [−2.24%, +1.84%]. No two-target pair passed the initial scheduling gate. Its short window magnified the delay following the semihosting handshake.

An independent confirmation placed the observer on a separate physical core and timed 8,388,608 iterations per arm. The comparisons used vCPU running time and a paired 95% t interval on log throughput ratios. Each arm required memory pressure at or below 1%, no vCPU major faults, run-queue delay at or below 5%, and sibling occupancy at or below 20%. Sibling occupancy could differ by at most five percentage points across arms. Each block had up to six attempts to qualify. The accompanying table records vCPU running time and qualification for every attempted block of both longer studies. [Block measurements](2026-12-03-firmware-index-page-blocks.csv)

| Guest destination order | All huge versus small, two-arm confirmation | Selected versus small, three-arm repeat | All huge versus small, three-arm repeat |
|---|---:|---:|---:|
| Frequency-weighted | **+2.60% [+2.09%, +3.12%]** | **+1.42% [+0.97%, +1.87%]** | **+2.37% [+1.72%, +3.02%]** |
| Clustered windows | +2.11% [+1.51%, +2.72%] | +1.20% [+0.50%, +1.90%] | +1.88% [+1.12%, +2.65%] |
| Two destinations | +0.40% [−0.67%, +1.49%] | +1.25% [−0.66%, +3.19%] | +0.21% [−1.08%, +1.52%] |

All three two-arm comparisons reached 16 qualified pairs. The three-arm repeat reached 16 qualified blocks in 26 attempts on the frequency-weighted fixture and 16 in 22 attempts on the clustered fixture. Ten of 16 two-target blocks qualified in 62 attempts. All 52 rejected attempts exceeded the five-point difference in sibling occupancy. Across all 16 first attempts, including those rejections, the two-target effect was +0.04% for selected and +0.11% for all huge. Two destinations touch too few index pages to exercise translation pressure comparable to the broader fixtures.

All 16 qualified three-arm weighted blocks used the same index virtual address across all three arms. The first attempts alone gave +1.85% for selected and +2.75% for all huge. All huge gained an additional +0.94% [+0.49%, +1.40%] over selected in the qualified blocks. Every qualified weighted arm had the recorded resident size and backing at both timing boundaries.

| Weighted fixture index mapping | Resident KiB | KiB backed by huge pages | Additional resident MiB versus small |
|---|---:|---:|---:|
| Small | 3,116 | 0 | 0 |
| Selected | 5,492 | 4,096 | 2.32 |
| All huge | 18,432 | 18,432 | 14.96 |

## Reproduction and mission status

Use the scopt Python environment to run the planner against the published broad-memory optimization receipt and the steady profile used to produce it. The example accepts local paths. The experimental runtime reads the resulting setting during firmware-index allocation.

```sh
python tools/trebuchet/experiments/firmware_index/page_plan.py \
    "$optimization_receipt" "$steady_profile" \
    --firmware-base 0x08004000 --firmware-span 0x4ee370 \
    --exclude-pass chain_memory_bl --exclude-pass chain_multi_bl
```

The baseline release was independently rebuilt at SHA-256 `75d13720591fc6304456ee0e72c60ecc243c91b358cc01fb1ace77f80f04b582`. The two-arm QEMU was `47d7e0a2e49a9a928cd08a065b1b718acb29af79e107b0325a47ba7121baa404`. The three-arm and mission executable is `d6b00da0161bce30325c50f812419d5cce4bd133f38d89e256fc07d724940dca`. The weighted destination stream SHA-256 was `b2bb9485ebb8c6bfb227e4ab7e3c968499fc70b5ff4dfab817a0047bae97e822`.

The final executable passed Cortex-M4 invalid-indirect-target and MPU fixtures and cold capture plus sealed instruction-count replay of the weighted guest under all four settings with firmware indexing enabled and disabled. The small-firmware fixture retained its original allocation. Missing digits, trailing characters, unknown modes and out-of-span masks fell back to the original allocation in separate checks.

Eight four-arm ArduCopter blocks are registered. The primary comparison uses selected pages versus the original allocator in the same executable. All arms use one fingerprint-bound, sealed FirmBOLT and scopt O4 cache, WHOPR, helper inlining and specialization, and broad memory-call TB chaining. Each block uses the same seed and observer cadence across arms. The endpoint is fixed-mix per-task throughput through landing. The independent O4 capture and the sealed qualification completed on December 3.

## Full ArduCopter O4 qualification

The independent build validated all 52,910 captured TBs and counted 416,033,148 calls across 40,684 of the 202,994 captured helper call sites. It published 17 native helper inlines, 14 WHOPR regions across four partitions, 1,831 direct BL chains, 10,810 memory-aware BL chains and 2,132 lookup rebindings. The sealed cache ran the five-waypoint mission to landing with all 14 regions active, 12,693 direct-BL links installed and zero guest-code hash checks. [Qualification and artifact identities](2026-12-03-firmware-index-page-mission.json)

After excluding the newly chained sources, this build’s steady training profile contained 74,468,409 successful lookup destinations across 8,312 guest PCs and 1,000 logical 4 KiB index pages. The two predetermined regions accounted for 42,216,222 visits, or 56.69%. All four page settings completed independent five-waypoint qualification flights with 14/14 regions active and zero guest hash checks. At landing, the original allocator, forced-small, two-region and dense policies had 0, 0, 4,096 and 16,384 KiB of anonymous huge-page backing. Their logical index pages occupied 6,164, 6,132, 7,368 and 16,100 KiB, respectively. Some kernel VMA extents also contain neighboring allocations. The primary endpoint is the change in active task throughput for the selected regions versus the original allocator. [Training counts and receipt hashes](2026-12-03-firmware-index-page-mission.json)

### Original ArduCopter measurements

All eight scheduled four-arm blocks completed. Using the same baseline task mix, the original allocator comparisons gave the following changes in per-task throughput. The 95% intervals cover zero for every comparison.

| Page setting | Change versus original allocator | Paired 95% interval |
|---|---:|---:|
| Two selected 2 MiB regions | −0.23% | −2.21% to +1.79% |
| Ordinary small pages | +0.45% | −2.05% to +3.00% |
| All available regions on huge pages | +0.52% | −2.23% to +3.36% |

Three original blocks (3, 4 and 6) met the quality thresholds in all four arms. The lowest tick retention in the primary original comparison was 88.70%. The raw point estimate is smaller than its uncertainty. A direct slowdown has not been established. Bounded replacement blocks are still collecting the matched estimate.

### Observer quality in the mission series

Four once-per-second host telemetry writers shared physical CPU 5 with the task observer. In the first eight attempts at one seed, all 32 flights landed and saw every guest scheduler tick. The observer discarded 72–98 ticks per flight after sample gaps exceeded 100 µs. Four individual arms met all timing-quality gates. None of those attempts qualified as a full quartet.

On a subsequent small-page flight, a separate reader on CPU 1 observed 80 telemetry activations on CPU 5. All 80 occurred within 2 ms of an observer run-queue wait exceeding 100 µs. The meter recorded 131 large sampling gaps. At flight boundaries the four passive writers moved to CPUs 1 and 3. The next original-allocator flight retained all 8,184 ticks and recorded zero large gaps. QEMU and the observer kept their registered CPU placements, and the study retained every original attempt. This diagnostic measures sampling quality. The page-policy throughput estimate uses the paired four-arm flights. [Observer and task-count receipts](2026-12-03-observer-scheduling.json)

## Page backing with the recorded destination order

A second replay used the first 65,536 successful lookup destination PCs from a broad-O4 flight. A matched control shuffled those same PCs. In both guests each destination dispatched directly to the next recorded address for 128 sweeps. Each of the 16 blocks included the same QEMU with ordinary pages, the two preselected 2 MiB regions and dense huge-page backing. The host memory maps confirmed the requested policy and residency in each arm. [Capture and replay method](2026-12-03-arm-lookup-getter.md#replaying-the-observed-destination-order)

| Increment over ordinary pages | Observed order, paired 95% interval | Shuffled, paired 95% interval |
|---|---:|---:|
| Two selected regions | **+0.71% [+0.15%, +1.27%]** | +2.49% [+2.15%, +2.83%] |
| Dense huge pages | **+0.78% [+0.33%, +1.22%]** | +3.12% [+2.65%, +3.59%] |

All 16 blocks qualified in both fixtures. The original chronological attempts gave +0.89% and +1.15%. The three mappings occupied 2,896, 5,368 and 18,432 KiB respectively in every qualified block, with identical resident sizes for both sequences. Dense backing gained just +0.07% [−0.42%, +0.55%] over the two selected regions in observed order. With frequencies held fixed, preserving the temporal locality reduced the measured advantage of larger pages. Hardware TLB miss counts are unavailable. [Block times and memory footprints](2026-12-03-firmware-index-page-order.csv)
