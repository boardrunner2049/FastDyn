# Sparse unsealed replay on 64-frame Compute jobs

A small unsealed cache cut loader CPU from **3.89 ms to 0.29 ms** against the exhaustive sealed raw cache. When unsealed replay missed, QEMU also persisted the new TBs. On this host, waiting for those writes at exit dominated elapsed time. A direct address-and-context index eliminated the bucket walk but had little effect on total CPU.

## What was compared

All runs used the 25 MHz Cortex-M3 board with 32 IRQs, a counted clock, single-thread TCG, the release FastDyn plugin and fixed host addresses. The released SC-enabled QEMU executable had SHA-256 prefix `f43dd445`. Ordinary uncached treb-wip used `0d643f98`. Both caches in the release comparison contained generic QEMU output.

Training ran three 64-frame, single-pass inputs generated with the Compute generator's train profile and seeds 101–103. QEMU collected 1,012, 1,023 and finally 1,030 TBs. The unsealed capture occupied 848 KiB of disk blocks on this filesystem. The exhaustive sealed image contained 19,866 public records and occupied 9.43 MiB. Timed runs used separate held-out inputs with seeds 201–203. Each arm started from a fresh private copy. The already-covered control first replayed the particular held-out input once and then started each measurement from that expanded copy. It measures reuse on a repeat visit.

The timing file includes 2,670 launches across seven cohorts. All reproduced the 16-word output for their input. Nonpositive block numbers mark discarded warm-ups and restore probes. Within each cohort, comparisons use paired log ratios with 20,000 bootstrap resamples within core and input. Whole-process elapsed time starts before launching QEMU and ends after it exits. Cache staging is outside that interval. The guest timer covers the firmware's benchmark window. [Per-launch timings, record counts and lookup probes](2026-12-16-sparse-unsealed-timings.csv)

## What happens on a lookup

The released ordinary path checks QEMU's jump cache and live TB hash table first. A live-table miss enters SuperCache. The default unsealed restore path hashes the full TB key and walks the bucket. The old flat path also has a candidate chain and a bucket fallback. On these normal unsealed captures, the ARM TBs were PC-relative. All 1,030 records had a stored PC of zero. Their physical instruction addresses varied. Two physical addresses had two distinct execution contexts each. [QEMU dispatch](https://github.com/boardrunner2049/qemu/blob/3ecddb2a96e3fb234706c2c1476bc7e5785e8837/accel/tcg/cpu-exec.c#L201) · [SuperCache lookup](https://github.com/boardrunner2049/qemu/blob/3ecddb2a96e3fb234706c2c1476bc7e5785e8837/tcg/supercache.c#L4473)

An offline diagnostic built a 39,060-byte index from the unsealed records. It assigned the five observed combinations of flags, count flags and CPU context to distinct slots in an eight-entry table. Each table entry located an array indexed by the physical halfword address. Out-of-range addresses and empty slots returned immediately to normal JIT translation. An occupied slot nominated one record for the existing full-key, invalidation, second-page and guest-code checks. No bucket fallback ran. The offline table selected the context plane using the high three bits of a 32-bit product. The multiplier was 783997143. Its input was the bitwise XOR of the low 32 bits of the CPU context base, TB flags shifted left by ten, and count flags rotated left by seven. Each plane stored its lowest physical address and a zero-or-record-ID slot for each halfword through its highest address. The diagnostic accepted this fixture's PC-relative, halfword-aligned records with unique full keys. It is an experimental reader and index builder, outside the released binary.

| Held-out input | SuperCache lookups | Released algorithm's candidate checks in diagnostic | Direct candidate checks | Restored TBs with either lookup | Direct empty misses | TBs appended by either |
|---|---:|---:|---:|---:|---:|---:|
| 201 | 1,015 | 1,107 | 1,003 | 1,003 | 12 | 10 |
| 202 | 1,029 | 1,121 | 1,017 | 1,017 | 12 | 10 |
| 203 | 1,065 | 1,127 | 1,022 | 1,022 | 43 | 33 |

Both paths ran in the same diagnostic executable with the same freshly captured image. Instrumented probes supplied the counts. A separate 288-block comparison with counters off measured **−0.26% process CPU** for direct vs hash lookup (95% interval **−0.98% to +0.39%**). Both paths still verified guest code for each actual restore under default validation. In a separate diagnostic on this fixed firmware, enabling the existing immutable-firmware setting removed the guest hash checks. With hash dispatch this changed median process CPU by −0.71% [−1.59%, −0.03%]. The released runs below used default validation.

## Why sparse misses can make shutdown slow

In the first 96-block release comparison, unsealed replay used 19.85% less process CPU than sealed raw [18.28%, 20.92% less] and 29.31% less than ordinary uncached QEMU [28.32%, 29.71% less]. The guest window was 9.30% slower than sealed raw. In 24 independent phase probes per arm, CPU before the guest start marker fell from 17.06 ms for sealed to 11.84 ms for unsealed. The loader itself accounted for 3.89 and 0.29 ms respectively.

An unsealed miss can record a new TB. Recording writes its code, its record and a new header. QEMU calls `fdatasync` at shutdown when it has dirtied the cache. In the concurrent storage probes the disk-backed sparse cache made one such call per launch, with a median observed wait of 1.106 s. The sealed cache and the already-covered unsealed cache made zero calls. The tmpfs copy with misses made one call. In a second six-launch-per-arm probe with a single worker, the disk wait had a median of 43.62 ms, the tmpfs call measured 1.09 ms, and both zero-append controls again made zero calls. Debugger timings include breakpoint overhead. [QEMU cache writes](https://github.com/boardrunner2049/qemu/blob/3ecddb2a96e3fb234706c2c1476bc7e5785e8837/tcg/supercache.c#L4029) · [Shutdown sync](https://github.com/boardrunner2049/qemu/blob/3ecddb2a96e3fb234706c2c1476bc7e5785e8837/tcg/supercache.c#L357) · [CPU phases and sync observations](2026-12-16-sparse-unsealed-phases.csv)

A serial, single-worker repeat using the released executables isolated the storage effect. Disk was this machine's overlay-backed temporary directory. Only the SuperCache copy moved to tmpfs. Both unsealed copies validated and appended the same TBs.

| Release mode | Median QEMU elapsed | Appended TBs per input |
|---|---:|---:|
| Ordinary uncached | 22.89 ms | — |
| Exhaustive sealed raw | 20.79 ms | 0 |
| Sparse unsealed, disk | 97.75 ms | 10 / 10 / 33 |
| Sparse unsealed, tmpfs | 15.28 ms | 10 / 10 / 33 |

Across 24 paired blocks, the tmpfs copy used **25.97% less elapsed time** than sealed [24.28%, 28.59% less]. A separate single-worker test of a disk cache already covering its input took 15.18 ms with zero appends. Reducing the configured arena from 2 GiB to 32 MiB retained all 1,030 training records and the same 848 KiB of allocated disk blocks. With misses, the smaller arena still took 106.74 ms. The disk timings are specific to the backing filesystem and write load.

A second diagnostic let unsealed misses run through QEMU's normal JIT while keeping newly translated TBs in memory for that process. The 1,030-record input was preserved. In 96 paired blocks the direct-index version took 16.90 ms median elapsed, the hash version with the same in-memory policy took 16.95 ms, and ordinary uncached QEMU took 24.85 ms. Direct vs hash under this policy changed elapsed time by −0.05% [−2.24%, +1.89%]. Keeping misses in memory trades persistence across launches for predictable exit time. This experiment changed no production lookup or write policy.
