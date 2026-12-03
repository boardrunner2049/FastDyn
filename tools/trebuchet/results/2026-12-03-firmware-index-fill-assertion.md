# Firmware-index PC check on cold publication

The FastDyn Cortex-M4 firmware index has one entry per aligned guest halfword in the configured firmware span. A firmware-index hit still checks the translation context and current TB flags. The tested compile-time option moves the subsequent PC assertion to both paths that fill the index. The translated dynamic-branch loop gained **22.90% throughput** with this option. In a second comparison where the executable differed by a single branch displacement byte, bypassing that assertion gained **23.68%**.

## What the option changes

The option is `CONFIG_FW_INDEX_PC_CHECK_ON_FILL`. Apply the experiment patch to FastDyn QEMU commit `1de54142ac8c4a55b0092fb67b30bc75ae50dfad` and compile `accel/tcg/cpu-exec.c` with `-DCONFIG_FW_INDEX_PC_CHECK_ON_FILL=1`. The option adds no runtime switch. The measured candidate was QEMU commit `f0d0f67d7d3581d889fc12a8ff551d03bf93255b`. [QEMU source patch](../../scopt/patches/qemu-firmware-index-check-on-fill.patch).

The ordinary htable-lookup fill and the newly generated TB fill both go through `tb_fw_store`. Before publication, each checks that the TB is PC-relative or that its guest PC equals the even PC that selected the slot. The mapping `(pc - fw_base) >> 1` is injective in the admitted range. The TB’s PC and PC-relative translation mode are fixed when the descriptor is created. Readers still validate the current `cs_base`, translation flags and atomic `cflags`, including invalidation. The original hashed fallback performs its original PC assertion. Page, TLB and full-cache invalidation retain their slot clearing and lifetime rules.

On the audited x86-64 release, a firmware hit originally reread `tb->cflags`, tested `CF_PCREL` and, for an absolute-PC TB, loaded and compared `tb->pc` before rejoining the helper. In the candidate it branches directly to that join. The normal breakpoint, profiling and logging paths remain reachable. In two earlier ArduCopter captures, just 38 of 16,753 task-active host stack samples landed within this assertion block. Those interrupted PCs measure where sampling stopped. They do not directly measure the latency saved by changing the branch destination.

## Translated-loop measurements

Each independently launched 32 MiB Cortex-M4 guest warmed the translated blocks, then executed 8,000,000 iterations. Each iteration loaded RAM, branched indirectly to one of two alternating targets and returned indirectly. The host clock measured vCPU running time between guest semihosting gates. All guest checksums passed. Each study ran 16 matched blocks with firmware indexing enabled and disabled. Each setting received 16 control and 16 candidate launches, with counterbalanced order. The intervals are paired 95% t intervals on log throughput ratios. The medians are per guest iteration, covering both dynamic lookups and the guest's other work.

| Pair | Firmware indexing | Control median ns | Candidate median ns | Throughput change, paired 95% interval |
|---|---|---:|---:|---:|
| Release and rebuilt candidate | On | 29.902 | 23.513 | +22.90% [+19.93%, +25.95%] |
| Release and rebuilt candidate | Off | 31.522 | 31.700 | −0.15% [−1.05%, +0.76%] |
| Same native layout | On | 29.654 | 23.814 | +23.68% [+20.31%, +27.14%] |
| Same native layout | Off | 31.932 | 31.963 | +0.05% [−0.71%, +0.83%] |

In the second comparison both arms were copies of the rebuilt candidate. One byte at ELF offset 3,031,189 sent a successful generic-helper firmware hit through the existing original assertion block. The other arm branched directly to the rejoin. All function addresses, cold fill checks and hashed hits were identical across the two files. The index-enabled effect reproduced. The tiny negative point estimate for the original hashed comparison spanned zero and did not reproduce in the unchanged hashed path of the one-byte comparison. The ratio of the firmware-enabled and hashed effects was +23.08% [+19.72%, +26.54%] in the release comparison and +23.61% [+20.37%, +26.95%] with native layout fixed.

A separate 20-iteration GDB run observed 70 firmware hits going through the original assertion on the release and on the one-byte restored control. The candidate executed zero hot assertions across 70 firmware hits and three checked cold publications. With indexing off, both executables executed 70 hashed hit assertions. The debugger was absent during timing.

Both executables passed the guest invalid-Thumb-target and MPU regression with indexing enabled and disabled. Guest breakpoints stopped at `0x0800405c` and `0x08004068`, with one guest step to `0x0800405e`. All four runs of the short lookup fixture produced the same ordered 122 guest-PC trace records. On warm SuperCache replay, the release and candidate also matched every guest-keyed edge, counter and edge kind in the offline profile. Each profile recorded 24 TBs, 28 edge rows and 131 entries. With indexing enabled both builds recorded 79 lookup hits. With it disabled both recorded 80.

## Sensitivity to the guest branch pattern

Two more 16-block studies used three arms, the release, the rebuilt candidate, and the candidate with its one-byte hit assertion restored. Each guest ran with both firmware and hash indexes on CPU 3. The first study used three target tables. The independent repeat interleaved the original two-target loop with all three tables. Across each table's 4,000,000 iterations the caller loaded its next target from memory. Each leaf checked its own index before returning. The original two-target loop computed its next target by toggling a register bit and used an 8,000,000-iteration window.

| Firmware index enabled | First release comparison | Repeat release comparison | First one-byte comparison | Repeat one-byte comparison |
|---|---:|---:|---:|---:|
| Two register targets, 8 bytes apart | — | +23.02% [+18.91%, +27.27%] | — | +23.08% [+19.52%, +26.75%] |
| 16 table targets, 32 bytes apart | +1.17% [+0.73%, +1.62%] | +0.99% [+0.58%, +1.41%] | +1.04% [+0.78%, +1.29%] | +1.19% [+0.15%, +2.23%] |
| 128 table targets, 64 bytes apart | +0.16% [−2.73%, +3.14%] | +4.61% [−2.42%, +12.14%] | −0.12% [−3.13%, +2.99%] | +2.61% [+0.44%, +4.83%] |
| 128 table targets, 1,024 bytes apart | −3.47% [−10.10%, +3.65%] | +0.18% [−2.25%, +2.68%] | −3.50% [−10.24%, +3.73%] | +2.57% [−3.36%, +8.86%] |

The first widely spaced candidate run took 44.34 ns per iteration against 27.31 ns for the release in its block. The first series retained this observation. Across all 16 blocks its candidate median was 26.26 ns and the release median was 26.58 ns. The negative point estimate disappeared in the independent repeat. On hash lookup the widely spaced workload showed a small slowdown in the rebuilt release comparisons (−0.43% and −1.25%). The comparisons with all native code addresses fixed measured −0.10% and −0.36%, both with intervals spanning zero. The measured release rebuild changed additional native code placement. The repeated two-target result and the much smaller table results establish that the component effect is sensitive to the guest branch pattern.

### Which part of the guest changed the result?

Keeping the two original register-selected leaves and changing their guest spacing to 4, 8, 16, 32, 64, 128 or 1,024 bytes produced gains between +22.43% and +25.12%. All seven paired lower confidence bounds exceeded +18.5%. At fixed 32-byte spacing, a second experiment changed the code in the caller and the leaves independently. Each row used the same two targets and 16 counterbalanced pairs of the same one-byte native comparison.

| Change to the two-target guest | Original hit assertion, median ns/iteration | Cold fill assertion, median ns/iteration | Throughput change, paired 95% interval |
|---|---:|---:|---:|
| Original loop | 29.092 | 23.611 | +23.37% [+20.29%, +26.53%] |
| Caller also computes the target index | 30.730 | 23.417 | +31.04% [+28.85%, +33.26%] |
| Leaves also accumulate the target index | 23.783 | 23.622 | +2.60% [−1.30%, +6.64%] |
| Both changes | 24.407 | 23.655 | +3.01% [+2.06%, +3.97%] |

The leaf change added zero or one to guest register R9. The guest checked the accumulated value after the loop. QEMU eliminated the add-zero native operation. The other leaf grew from 144 to 152 host bytes. Its lookup call moved from `0x7ffff4c013b1` to `0x7ffff4c013b9`; the TB entry, first leaf’s call, caller’s calls, and lookup-helper address all stayed fixed in the leaf-only comparison. The runtime emitted byte-identical translations for the two assertion arms for each guest. The guest kept the same indirect call and return sequence. The leaf update reduced the original-assertion arm by 5.31 ns per iteration, while the cold-fill arm moved by only 0.01 ns. The number of targets, their spacing, and the number of lookups therefore do not account for the large gain in the original loop. The experiment identifies sensitivity to the native code around the return call. It does not distinguish individual processor effects such as branch prediction and instruction fetch.

## Reproduction

Build an unmodified control and the option-enabled candidate using the same QEMU toolchain and flags. Run the command on a quiet physical core with Arm GNU binutils, Linux task scheduling statistics and ASLR disabling available. It emits the executable and guest digests, raw paired vCPU times and intervals. [Guest loop](../experiments/firmware_index/lookup_loop.S) · [Measurement driver](../experiments/firmware_index/compare.py).

```sh
python3 tools/trebuchet/experiments/firmware_index/compare.py \
    /path/to/control/qemu-system-arm /path/to/candidate/qemu-system-arm --cpu 2
```

The driver also accepts `--layout table-16x32`, `table-128x64` or `table-128x1024`. To use the guest independently, assemble it with the fixture generator. The structural regression checks the target addresses, Thumb function pointers and guest marker instructions. The four layouts also passed on the option-enabled runtime with firmware indexing both on and off. [Generator](../experiments/firmware_index/fixture.py) · [Structural tests](../tests/test_firmware_index_fixture.py).

```sh
python3 tools/trebuchet/experiments/firmware_index/fixture.py /tmp/lookup.elf \
    --layout table-128x1024 --iterations 4000000
```

| Measured artifact | SHA-256 |
|---|---|
| Reference QEMU | `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f` |
| Rebuilt QEMU | `a2f7697f9526ca4f9d1b9d3c19f26948f52d56b670e417d7a71563aaea016404` |
| Same-layout control | `f89d8338814ceef851187214f5472ef2d914a6163ab61b9408cb7b9f1d3dee9d` |
| 8,000,000-iteration guest | `74d9e30b23f639b911ee710a6cfaf55982acc18b199b5f7717261e9963627953` |

## ArduCopter

Eight paired five-waypoint flights measured **+0.56% [−0.49%, +1.62%]** in completed callbacks per active host second at the reference task mix. Both runtimes used the selected broad-memory O4 configuration. Each used an independently captured, profiled, optimized and sealed cache bound to its own QEMU. The interval includes zero. [All 83 task rows, their paired intervals and eight within-pair ratios](2026-12-03-firmware-index-fill-assertion-tasks.csv)

| Eight-pair series | Fixed-mix throughput change | Paired 95% interval | Lowest retained tick fraction |
|---|---:|---:|---:|
| First complete attempt at each registered seed | +0.44% | −0.40% to +1.30% | 98.87% |
| All registered quality gates passed | +0.56% | −0.49% to +1.62% | 99.09% |

The candidate in the first complete attempt at seed two retained 98.87% of scheduler ticks. Both arms of that pair ran again in their original order and at the same cadence. The qualified pairs shared 82 timed callbacks, covering over 99.999% of active time. The watchdog-status callback lacked sufficient observed active time in at least one arm of a pair. Maximum vCPU runqueue wait was 0.46%. The standard deviation of paired log throughput ratios was 1.26%, compared with 2.99% across the eight control flights at a common task mix.

The two callbacks consuming the most reference time accounted for 69.52% together. Read AHRS measured +0.58% [−0.38%, +1.55%] and flight-mode update measured +0.16% [−0.29%, +0.61%]. In the translated loop both dynamic transfers in every iteration ran the optimized lookup on two alternating targets. The flight retained the getter, context checks, misses, translated guest work and other helpers. Prior task-active profiles placed 38 of 16,753 sample instruction pointers in the removed assertion block, and the mission has thousands of distinct residual lookup targets. These observations explain the difference in exposure. They cannot attribute the small signed mission estimate to the assertion alone. [Residual target distribution](2026-12-03-firmware-index-page-backing.md)

Both sealed O4 caches flew all five waypoints, loaded 32 WHOPR members, activated all 14 regions and performed zero guest-code hash checks. The reference installed 12,712 direct BL links and the changed runtime installed 12,744. Their sealed cache SHA-256 prefixes are `aefb3d0dea8d` and `cd9ca7b6e475`. Each timing arm used its qualified cache.

| Offline O4 selection | Reference | PC check on fill | Matched by guest context |
|---|---:|---:|---:|
| Bound hot translation blocks | 53,215 | 53,015 | 44,985 |
| Native helper inline sites | 17 | 17 | 17 |
| Translation blocks affected by WHOPR | 30 | 30 | 30 |
| Multi-instruction direct BL sources | 1,864 | 1,856 | 1,600 |
| Memory-access direct BL sources | 10,871 | 10,840 | 10,156 |
| Lookup-state reuse sources | 2,142 | 2,153 | 1,870 |

Matching used guest instruction addresses and hash, execution flags and physical pages. Native inline sites also matched on symbol and host call offset. Most differing source selections were cold in the recorded training phase. Memory-access BL sources selected only in the reference accounted for 97 TB entries out of 34,226,503. Sources selected only in the changed build accounted for 116 out of 34,162,780. The corresponding unmatched counts for multi-instruction BLs were 39 and 40, and for lookup-state reuse they were 49 and 43.

In two independently profiled broad-O4 missions that passed the host-quality limits, the reference vCPU stopped on the five post-hit PC/cflags instructions in either lookup helper in 20 of 14,668 active callback samples (0.14%). Those native instructions serve both the firmware and hash paths. Instruction samples describe where the vCPU stopped. A paired runtime measurement also captures changes in dependent-load and branch latency. [Native profile](2026-12-03-arducopter-post-memory-profile.md)

### Declining task estimates

Of 82 paired task estimates, 29 had a negative point estimate. Five had an unadjusted 95% interval entirely below zero. Together those five used 0.172% of reference active time and added 0.018 percentage points to the estimated fixed-mix cost. All five had a Holm-adjusted p-value above 0.36 across the 82 comparisons.

| Callback | Throughput change | Reference active time | Sampled stops in two additional flights, reference / changed | Steady lookup sites in callback body |
|---|---:|---:|---:|---:|
| Update home from EKF | −10.40% | 0.0703% | 7 / 8 | 2 |
| Arm motors check | −18.35% | 0.0061% | 1 / 1 | 4 |
| Auto disarm check | −12.06% | 0.0091% | 1 / 0 | 6 |
| Update throttle hover | −7.96% | 0.0850% | 4 / 9 | 13 |
| Sprayer update | −19.30% | 0.0012% | 0 / 0 | 4 |

Both independently compiled O4 caches made identical TB-chaining decisions at all 29 lookup sites observed in these five callback bodies during steady training. For example, both chained the call at guest PC `0x0840a0b4` and retained the return lookup at `0x0840a0fc`. The return executed 8,287 and 8,272 times. Throttle hover took different paths through the same code. Entries at `0x080132c0` rose from 1,019 to 1,332 while entries at `0x080132c2` fell from 1,007 to 687. That variation affects the work measured per callback.

The two additional diagnostic flights captured 7,235 and 6,919 active-callback instruction pointers across all tasks. The ordinary lookup helper accounted for 1,926 and 1,875 stops, about 27% in both arms. The five short callbacks collectively supplied only 13 and 18 stops. Their mean reference duration ranged from 0.53 to 2.76 µs, compared with the primary observer's 2.75 or 3.25 µs sampling interval. The callback traces rule out lost TB chaining within these function bodies. The available samples do not resolve a separate runtime regression in any one of them.
