# Counted sealed replay on FreeRTOS Compute

On the 25 MHz Cortex-M3 fixture with 32 external IRQs, the raw sealed cache used **1.51% less whole-process CPU** than ordinary uncached treb-wip. SCOPT O4 used **19.35% less**. Both comparisons use the same three held-out inputs. The SC-enabled build still showed a no-file cost. SCOPT now carries the sealed capture mode through import, audit, warm selection and deployment. QEMU and the FastDyn runtime use the same revisions throughout the release comparisons.

## Why the original audit rejected both caches

QEMU recorded the raw cache. SCOPT imported all 19,866 records, profiled the three training inputs, then produced a separate O4 cache. This firmware's counted sealed preparation verified a single-instruction entry for each of the 12,560 executable Thumb halfwords in its canonical context, 5,120 context-page entries and 31 IT entries. It also retained 1,907 multi-instruction hot records. SCOPT's O4 receipt included 161 static chains, 112 return chains and 725 helper specializations across the captured code. Those are compile-time edit counts.

The original dynamic audit started QEMU in ordinary appendable mode on a private copy of each image. On this configuration, counted sealed capture and replay load the FastDyn plugin before QEMU computes the host runtime signature. Ordinary replay loads it later. At the point where QEMU hashed the executable mappings, the debugger saw 22 mappings for sealed replay and 20 for ordinary replay. The two additional executable mappings belonged to the FastDyn plugin and libcjson. Setting the immutable-firmware flag alone left the count at 20. [QEMU plugin load order](https://github.com/boardrunner2049/qemu/blob/3ecddb2a96e3fb234706c2c1476bc7e5785e8837/system/vl.c#L3802) · [QEMU runtime signature](https://github.com/boardrunner2049/qemu/blob/3ecddb2a96e3fb234706c2c1476bc7e5785e8837/tcg/supercache.c#L195)

The ordinary audit changed the signature from 736604815231148228 to 5113585435385174185 and moved the code arena by 80 MiB. QEMU discarded the incompatible file and recorded 1,782, 1,802 or 1,817 TBs, depending on the input. The guest still finished. SCOPT's deployment proof rejected all six launches because their headers and record bytes had changed. None of those times enter the performance comparison.

Use `scopt audit ARTIFACT --dynamic --sealed --baseline SNAPSHOT -c CONFIG --inputs HELDOUT --out AUDIT` for a sealed pair. SCOPT checks that both images have exact-PC records and agree on instruction counting before launching either arm. Both the main audit and its diagnostic reruns use that mode. Ordinary audits retain their existing invocation.

All three sealed audit pairs passed with zero appends. The independent output and interrupt-trace checks passed too. The three traces matched on 463,343, 468,766 and 476,250 exception lines respectively. An additional O2b run failed because its B3 fixture-specific guest record pairs and end-counter tags are absent from both Compute logs. For Compute, the timing harness also checked all 16 expected output words against the held-out oracle on every launch.

## Whole-process timings

Each cohort used 96 paired blocks across four pinned cores and three inputs, plus 12 warm-up or instrumented blocks. A block ran its four arms on the same core and input in balanced order. All 864 launches across the two cohorts matched the guest oracle. All 540 cache deployments preserved the existing records and appended zero. Restore probes attempted 2,557, 2,652 and 2,625 restores on the three inputs, respectively. Each process started from a fresh, synced copy. Process CPU includes the emulator's startup and shutdown and excludes copying the input cache before launch. Both builds used the release FastDyn plugin, single-thread TCG, the same arena size and fixed host addresses. Main lacks the IRQ-count setting used by this fixture, so the reference here is the ordinary build of treb-wip.

| Comparison | Process CPU change | 95% paired interval |
|---|---:|---:|
| SC build, no cache file vs ordinary treb-wip | +1.01% | +0.45% to +1.90% |
| Sealed raw, trusted immutable firmware vs ordinary treb-wip | −1.45% | −1.88% to −0.85% |
| Sealed O4, trusted immutable firmware vs ordinary treb-wip | −19.27% | −19.47% to −19.07% |
| Sealed raw, default validation vs ordinary treb-wip | −1.51% | −2.04% to −0.77% |
| Sealed O4, default validation vs ordinary treb-wip | −19.35% | −19.56% to −19.13% |
| Sealed O4 vs sealed raw, both with default validation | −18.11% | −18.69% to −17.69% |
| Same O4 image, both trust and immutable flags enabled vs default validation | −0.13% | −0.48% to +0.27% |

The first three rows use the first cohort. The final four use the second. Default validation here means only `QEMU_SC_SEALED=icount` is set among those three switches. QEMU's public sealed restore path recorded zero guest hash checks in both modes. The O4 gain includes the full loading cost on this fixture.

## What the cache-aware hash lookup costs with no file

Two further 96-block cohorts exercised the no-file path on the same board with instruction counting disabled. Passing the incoming lookup state by pointer changed process CPU by −0.41% [−1.45%, +0.33%] versus the SC release. Passing the descriptor's address changed it by −0.36% [−1.38%, +0.29%]. An outlined file-backed path, selected by a single initial file check, changed CPU by −0.14% [−0.37%, +0.10%]. A diagnostic build that removed the sealed and appendable checks from this function entirely and padded its code section measured −0.20% [−0.43%, +0.02%]. That last build can only test no-file execution. Neither experiment establishes the hash checks as the cause of the whole no-file penalty. The QEMU pin stays at `3ecddb2a`.

## Do recovery checks explain the no-file cost?

A second experiment isolated the two calls into the loader when QEMU recovers guest state from a host PC. On a no-file run both functions return a null pointer. In private diagnostic copies of the SC executable, a five-byte substitution supplied that result at the call site for the host-PC lookup, the search-data lookup, or both. The three copies differed from the original by exactly 5, 5 and 10 bytes. All other code and data stayed at their original addresses. Each of the 864 launches checked all 16 output words. No diagnostic executable was used to load a cache.

| No-file diagnostic vs original SC executable | Normal clock, process CPU (95% interval) | Instruction counting, process CPU (95% interval) |
|---|---:|---:|
| Bypass host-PC lookup only | −0.49% [−1.15%, +0.09%] | +0.34% [−0.22%, +1.20%] |
| Bypass search-data lookup only | +0.44% [−0.24%, +1.44%] | +0.92% [+0.01%, +2.16%] |
| Bypass both | +0.22% [−0.47%, +1.17%] | −0.06% [−0.33%, +0.19%] |

Each column contains 96 four-arm blocks across three held-out inputs and four pinned cores. Removing both calls did not reproduce the measured 1.01% no-file CPU cost. The earlier deterministic trace establishes an instruction cost inside these calls. This experiment distinguishes that cost from a whole-process timing fix.

The CSV contains all six cohorts. Positive block numbers enter the estimates. Nonpositive blocks are warm-ups or restore probes. The process and guest-window columns are nanoseconds. Intervals use 20,000 paired bootstrap samples stratified by core and input. [Individual launches](2026-12-16-sealed-compute-timings.csv) · [Earlier no-file instruction counts, native samples and appendable results](2026-12-15-scopt-catalog-link-order.md#where-the-remaining-no-file-compute-cost-occurs)

## Does the SC-enabled build generate slower code with no file?

Ordinary and SC-enabled QEMU generated the same sequence of guest blocks for each counted held-out input. We logged `-d in_asm,out_asm` with fixed addresses on the 25 MHz fixture and compared the emitted x86-64 bytes. The prologues, guest code, TB sizes and addresses matched. Every differing instruction byte was part of the displacement of a reference to a helper in the TB's constant pool. The target of each reference matched by symbol, allowing for the SC build's dedicated no-file lookup function. No extra guest or host instruction was emitted in these translations.

| Input | TBs generated per build | Host instruction bytes per build | TBs with changed instruction bytes | Helper-pool slots reordered | References to reordered slots |
|---|---:|---:|---:|---:|---:|
| 1 | 1,782 | 833,328 | 426 | 1,112 | 2,553 |
| 2 | 1,802 | 844,732 | 426 | 1,109 | 2,536 |
| 3 | 1,817 | 844,792 | 415 | 1,085 | 2,476 |

QEMU sorts equal-width constant-pool entries by comparing their stored bytes. The two builds link helper functions at different addresses, which can change this ordering. A diagnostic SC binary selected either release's slot order during translation while calling its own actual helpers. Its instruction bytes, TB addresses and slot assignments reproduced the chosen release for all three counted inputs. [TCG pool insertion](https://github.com/boardrunner2049/qemu/blob/3ecddb2a96e3fb234706c2c1476bc7e5785e8837/tcg/tcg.c#L688)

| Uncached Compute, whole-process CPU | Counted | Normal clock |
|---|---:|---:|
| Released SC-enabled vs released ordinary | +0.71% [+0.52%, +0.90%] | +1.13% [+0.53%, +2.14%] |
| Ordinary slot order vs SC slot order, same diagnostic binary | −0.40% [−1.21%, +0.11%] | −0.44% [−1.43%, +0.17%] |
| Independent repeat of slot-order comparison | −0.03% [−0.61%, +0.56%] | −0.30% [−0.79%, +0.02%] |

Each clock and cohort used 96 paired blocks across four cores and three inputs. Each independent repeat rotated two labels per slot order, with equal-length environment settings and a common executable pathname. All 1,728 timed and warm-up launches matched the expected 16 guest words. These results narrow the no-file question to execution costs outside the emitted instruction sequence and possible costs of placement. They leave the timing effect of pool order unresolved. The comparator was confined to the diagnostic binary.

## Can SCOPT select and deploy the faster sealed image?

The original `select-warm` path attempted ordinary replay of both arms. On a counted sealed raw cache, its first warm control finished the guest but failed deployment proof. The selector returned `warm_control_invalid` and issued no deployment decision. A first attempt at this control overlapped a pathname timing experiment that changed the QEMU executable's link count. SCOPT correctly rejected that attempt as `source_changed`. The clean control ran after those links stopped changing.

SCOPT now binds the sealed coverage manifest to the original raw cache digest when importing a preparation. Profiling and deploying that raw snapshot, auditing against it, and measuring a warm selection reuse the captured mode. Both of a selection's arms must agree on their actual TB instruction-count flags. The candidate receipt checks the mode in every paired run and its deployment. A selected deployment applies the measured mode on launch. Historical imports can request the mode with `--sealed-replay`. [Selection and deployment commands](../../scopt/docs/workflow.md#sealed-caches)

| Held-out input | O4 wins / measured pairs, fresh import | Median raw time / O4 time, fresh import | Same ratio, historical import with explicit sealed replay |
|---|---:|---:|---:|
| 1 | 12 / 12 | 1.2255× | 1.2207× |
| 2 | 12 / 12 | 1.2205× | 1.2232× |
| 3 | 12 / 12 | 1.2238× | 1.2195× |

Both independent selections chose the same O4 artifact. The first used an explicit sealed request with the old snapshot, and the second used a new import with no replay switch. The 156 warm-up and measured runs passed the deployment proof and matched the reference guest transcripts with zero appends. A subsequent launch from each selected deployment passed with zero appends. The final deployment check used a held-out input already included in selection to verify that the chosen image runs as measured. A fresh end-to-end tuning run trained on input 1, confirmed on input 3, and deployed on input 2. The last launch matched all 16 expected words with zero appends. These inputs had appeared in the earlier selection campaigns. A separately packaged identity pipeline also retained its raw baseline through the identical-cache shortcut.

The `counted` and `clock` rows in the CSV include the two release controls. The `repeat-*` rows measure the two slot orders in one executable. Nonpositive block numbers are discarded from those timings. The `*-selection` rows instead use block −1 for the discarded warm-up pair and blocks 0–11 for the selector's guest-window comparisons. [Per-launch measurements](2026-12-16-compute-helper-slots-and-selection.csv)
