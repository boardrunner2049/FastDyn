# Counted sealed replay on FreeRTOS Compute

On the 25 MHz Cortex-M3 fixture with 32 external IRQs, the raw sealed cache used **1.51% less whole-process CPU** than ordinary uncached treb-wip. SCOPT O4 used **19.35% less**. Both comparisons use the same three held-out inputs. The SC-enabled build still showed a no-file cost. Changes in this investigation are confined to SCOPT's audit tooling, documentation and results.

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
