# Compact firmware PC index

Building FastDyn QEMU with `--enable-tcg-compact-firmware-index` increased throughput by **1.56%** (paired 95% interval **1.10% to 2.02%**) on a sealed Cortex-M4 replay of eight ArduCopter flight windows. Both builds used the same source and each used its own verified cache. The option defaults to off. The full five-waypoint O4 comparison has entered independent training.

## What changed

On a 64-bit host the flat index ordinarily stores one eight-byte TB pointer per guest Thumb halfword. The compact form stores a four-byte offset from the writable TCG code arena. Zero marks an empty slot. On a hit, the dispatcher recovers the original TB pointer and reads the live translation flags, including the invalidation bit. An unrepresentable descriptor leaves the slot empty and the normal lookup returns the TB. Cache flushes and mapping changes clear the same guest addresses in both representations.

For the 5,170,032-byte executable span of the FirmBOLT ArduCopter image, the index and its invalidation markers reserve **9.87 MiB per vCPU**, down from **19.73 MiB**. On the original guest the corresponding reservations are 5.31 and 10.62 MiB. These are allocation sizes; host residency depends on which pages the guest uses.

The recorded sequence contained 524,288 lookups at 5,957 distinct destination PCs. With the index array counted from a page boundary, the sequence touched 564 distinct 4 KiB index pages and 4,294 distinct 64-byte lines in compact form. With native pointers it touched 823 pages and 5,306 lines. The three active-flight baseline profiles had 5,801 samples inside generic lookup. Of these, 3,339 stopped at the instruction following the slot load or the first TB-key load. Instruction samples show where execution was observed. Hardware cache-miss counts were unavailable.

## Timings

Each run replayed the same ordered sequence four times and checked guest completion. Each registered study used 18 three-arm blocks with balanced order. Measurements used scheduled vCPU nanoseconds between guest markers and separate physical cores for the vCPU and I/O threads. A block qualified with zero major faults, at most 5% runnable wait on either thread, at most 1% memory pressure, and at most 20% load on either SMT sibling, with at most five percentage points difference across the three arms. All first attempts and qualified repetitions are available in the [block measurements](2026-12-03-compact-firmware-index-blocks.csv).

| Throughput comparison | Qualified blocks | Qualified change and 95% interval | All 18 first attempts |
|---|---:|---:|---:|
| First compact implementation vs original pointers | 16 | −1.82% [−2.59%, −1.05%] | −1.53% |
| First compact vs the same offsets padded to eight bytes | 16 | +1.85% [+1.02%, +2.69%] | +2.05% |
| Single empty-slot check, compact vs original pointers | 18 | +1.34% [+0.68%, +2.01%] | +1.80% |
| Single check, compact vs padded offsets | 18 | +1.74% [+1.25%, +2.22%] | +1.98% |
| Single check, padded offsets vs original pointers | 18 | −0.39% [−1.02%, +0.25%] | −0.18% |
| Packaged option on vs packaged option off | 16 | **+1.56% [+1.10%, +2.02%]** | +1.62% |
| Packaged option on vs original broad-memory O4 runtime | 16 | +1.99% [+1.37%, +2.62%] | +2.61% |
| Packaged option off vs original broad-memory O4 runtime | 16 | +0.42% [−0.23%, +1.08%] | +0.98% |

The first implementation made zero decode to a null pointer, then tested the decoded pointer before reading its fields. GCC emitted two conditional branches. At pointer-sized spacing that implementation lost 3.60% against original pointers. The revised implementation tests the offset once and uses the recovered address only for an occupied slot. The native code still adds the arena bias. Compact spacing gained throughput against its padded control in both studies. Changing the source also changed native instruction placement, so the individual cost of the second branch remains unmeasured.

## Correctness and mission scope

The original pointer control reproduced the flight executable byte for byte. Every compiled consumer of the flat slots was rebuilt, including all three invalidation units. The packaged on/off artifacts each filled and restored their own sealed replay cache with zero live guest-code hashes. Both passed the page-crossing self-modifying guest on ELF and raw firmware with indexing enabled and disabled. Boundary tests covered the first and last representable TB offsets, cold fallback, guest range limits and selective and full invalidation. A clean ARM system build from the maintained source also passed the runtime checks.

The [fallback test](../experiments/firmware_index/check_compact_slots.py) puts the arena outside the representable range before a test guest starts, then counts entries to the ordinary lookup with GDB. Extending the loop by 64 iterations added zero slow lookups under normal placement and exactly 128 under forced misses. The original, packaged-off and packaged-on binaries each passed 68 live flag, monitor and guest single-step observations. A hardware watchpoint on the test driver found that Python cleared the shared request word before writing the next value. The driver now encodes the word before publishing it and the guest accepts only its next sequence number. The corrected guest passed the same checks with a deliberate two-millisecond zero between requests.

The separately registered eight-pair mission study compares the released broad-memory O4 runtime (`5829863d744b0219…`) with packaged compact slots (`b343e9a326b13fe5…`). It uses the fixed callback mix and counter-free timing after independent cache training and qualification. The component figures above apply to ordered lookup replay.
