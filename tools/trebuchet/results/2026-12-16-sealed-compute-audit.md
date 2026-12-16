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

## How much of the no-file cost is translation?

On the 25 MHz board with its normal clock, SC-enabled QEMU used an additional **6.16 ms of process CPU** per run on average. **5.70 ms** of that difference landed on the vCPU between the firmware's benchmark markers. The release binaries ran directly with a diagnostic shared library that read the process and thread CPU clocks at the two markers. A second pair of diagnostic executables also timed entry to return of every `tb_gen_code` call on the translating thread. The table gives mean SC-enabled minus ordinary CPU milliseconds per launch and paired 95% intervals.

| Measurement | Normal clock | Instruction counting |
|---|---:|---:|
| Release process CPU, markers only | +6.16 [+4.45, +7.83] | −3.49 [−14.34, +2.94] |
| Release startup through first marker | +0.14 [−0.06, +0.31] | +0.11 [−0.00, +0.21] |
| Release vCPU between markers | +5.70 [+4.04, +7.33] | −3.78 [−14.54, +2.61] |
| Diagnostic process CPU, all translations timed | +3.95 [+2.53, +5.36] | −5.85 [−19.96, +8.31] |
| Diagnostic CPU inside translation, whole run | −0.04 [−0.11, +0.03] | −0.10 [−0.18, −0.02] |
| Diagnostic vCPU between markers, excluding translation | +3.67 [+2.29, +5.05] | −5.94 [−19.98, +8.18] |

The normal-clock diagnostic spent 9.57 ms translating in ordinary QEMU and 9.53 ms in the SC-enabled build. The counted diagnostic translated exactly 570 blocks before the start marker and 1,212, 1,232 or 1,247 between the markers, with both builds agreeing for each input. Every entry had a matching return. The normal-clock gap persisted outside translation. The counted cohort had wide intervals for total CPU and does not resolve the smaller counted difference in the preceding experiment.

Each clock used 96 four-arm blocks across four cores and three inputs. All 864 warm-up and measured launches matched the 16-word oracle. Positive blocks enter the estimates. The two release controls carried only the marker probe, so their translation columns in the CSV are unmeasured. The diagnostic wrap changes executable layout. Compare builds within each pair. Intervals resample whole blocks within core and input. [Per-launch CPU and translation counts](2026-12-16-compute-translation-phases.csv)

A separate normal-clock cohort sampled the vCPU roughly once per millisecond between the firmware markers. QEMU's perf map associated generated host instructions with guest PCs. The firmware ELF identified instructions from `main_compute.c`. In 96 paired blocks, the SC-enabled build added 6.72 samples per run [4.70, 8.74]. The difference in translated Compute code was +3.71 [−2.06, +10.67], TB and hash lookup +1.23 [−2.07, +4.67], and the NVIC functions +0.74 [−0.42, +1.90]. Named loader functions added 0.22 samples [0.14, 0.31]. The 200 measured and warm-up launches matched the guest oracle. This confirms additional vCPU time with the sampler present. The individual intervals do not identify the cause of the full difference. [Per-launch samples by code category](2026-12-16-compute-vcpu-samples.csv)

## What did checking the sealed replay mode cost SCOPT?

Checking the mode of a private deployment previously read every valid TB body and built the full public cache model. The mode query needs only the set of execution flags present among valid records. SCOPT now reads the header and public record array. For each distinct flags value, it checks commit, checksum and bounds until it finds one valid record. A damaged first record with a given value leaves later records eligible. The full validation and deployment proof still run at their normal entry points.

| Mean wall time for this Compute cache | Previous | Revised | Paired change, 95% interval |
|---|---:|---:|---:|
| Raw mode query | 235.7 ms | 5.6 ms | −230.0 ms [−232.9, −227.6] |
| O4 mode query | 234.5 ms | 5.5 ms | −228.9 ms [−231.2, −227.1] |
| Raw selector deployment, before guest launch | 910.5 ms | 711.8 ms | −198.7 ms [−266.6, −116.4] |
| O4 selector deployment, before guest launch | 1,393.2 ms | 1,129.5 ms | −263.7 ms [−342.9, −191.9] |

Both queries returned the same 58 distinct values in 64 paired blocks per image. The deployment comparison used 32 additional paired blocks per image across four cores. Each arm created a fresh run directory, copied the cache, passed the identity checks and recorded the same header, record count, record-array digest and counted replay mode. A fresh end-to-end selection on input 3 chose O4, and deployment of that decision on input 2 reproduced every expected word with zero appends. The time saved is in offline selection and deployment. It is excluded from the guest throughput numbers. [Per-operation wall times](2026-12-16-scopt-replay-mode-cost.csv)

## Does a higher SysTick rate amplify the no-file regression?

The Compute firmware programs SysTick to interrupt every 25,000 input clock cycles. A six-arm comparison ran the original firmware at board clocks of 2.5, 25 and 100 MHz, giving nominal tick rates of 100, 1,000 and 4,000 Hz. The vCPU, 32 external IRQ lines, input bytes, released plugin and both released executables were fixed. The table shows SC-enabled versus ordinary whole-process CPU time, with no cache file. Each interval is a paired 95% interval from 72 six-arm blocks across four cores and three inputs.

| Nominal tick rate | Normal clock | Instruction counting |
|---|---:|---:|
| 100 Hz | +1.27% [+0.51%, +2.57%] | +0.14% [−0.97%, +0.83%] |
| 1,000 Hz, production fixture | +0.62% [+0.40%, +0.85%] | +1.30% [+0.64%, +2.38%] |
| 4,000 Hz | −0.70% [−2.44%, +0.57%] | −0.26% [−0.45%, −0.07%] |

Raising the tick rate from 100 to 4,000 Hz increased CPU time in both builds. On the normal clock it cost ordinary QEMU 6.53% and SC-enabled QEMU 4.46%. With instruction counting it cost 8.68% and 8.25% respectively. At 1,000 Hz the counted tick probes recorded 1,001, 998 and 1,029 timer expirations on inputs 1, 2 and 3 in each build. At 4,000 Hz those counts became 4,016, 4,004 and 4,127. Only the three warm-up blocks on each core enabled timer tracing. All 1,008 warm-up and measured runs matched the original guest oracle. [Per-launch CPU time and traced expirations](2026-12-16-compute-tick-frequency.csv)

An independent comparison held the board at 25 MHz and changed the immediate in the firmware's SysTick reload instruction from 24,999 to 6,249. Those four instruction bytes were the only difference between the diagnostic firmware files. Each clock used 96 four-arm blocks. All 864 launches matched the guest oracle.

| Fixed 25 MHz board, SC-enabled versus ordinary | Normal clock | Instruction counting |
|---|---:|---:|
| 1,000 Hz, original firmware | +0.64% [+0.47%, +0.80%] | +1.10% [+0.60%, +1.87%] |
| 4,000 Hz, shorter reload | +0.85% [+0.66%, +1.04%] | −0.08% [−0.88%, +0.43%] |
| Change in the SC/ordinary CPU ratio, 4,000 vs 1,000 Hz | +0.21% [−0.03%, +0.45%] | −1.17% [−2.24%, −0.34%] |

At the production 1,000 Hz rate, both experiments reproduced the no-file penalty. With instruction counting, increasing the tick rate reduced the relative penalty in both experiments. On the normal clock the two interventions disagreed about the direction of that change. These results establish a tick-processing cost shared by both builds. They do not establish that additional SysTick delivery causes the production no-file gap. [Fixed-clock reload experiment](2026-12-16-compute-tick-reload.csv)

A separate test varied the amount of FreeRTOS queue processing. For each of three seeds (21515–21517), the fixture generator encoded 2,400 frames of unknown type 0x60, with consecutive sequence numbers and 64 pseudorandom payload bytes, repeated for 14 passes. One input had correct frame checksums and the other flipped one checksum bit in every frame. The firmware scanned equally long streams. It admitted all 33,600 frames in one arm and discarded all 33,600 before handing them to the worker in the other. An uncached FastDyn main run supplied the 16-word oracle for each of the six inputs.

On the counted probes, accepted frames produced 76,095–76,100 PendSV completions and rejected frames produced 430. Across 96 measured blocks per clock, the change in the SC/ordinary CPU ratio when frames were accepted was +2.87% [−0.13%, +6.06%] with instruction counting and +0.61% [−1.71%, +3.32%] with the normal clock. Each measured block compared both builds and both streams on the same core and seed. All 864 warm-up and measured launches matched the independent oracle. The extra queue and worker activity clearly costs CPU in both builds. These intervals leave its contribution to the build difference unresolved. [Per-launch timings and PendSV probes](2026-12-16-compute-frame-admission.csv)

## Can a rejected profile reach the optimizer store?

A real `scopt profile run --watch ... --store ...` on the sealed Compute snapshot returned `FAIL` after a watched file changed during the run. The command still wrote a profile under `store/profiles/<id>/profile.json`. With the publication fix, the same test reported the failing check, retained its local diagnostic profile, and left the store empty.

A second reproduction replaced a private training input after SCOPT copied it to the RAM bank. Before the fix, the launcher recorded the digest of frame 1 while the published profile identified frame 2. SCOPT was reopening the input pathname after the guest returned. The profile now takes its input identity from the launch record, which hashes the bytes written to guest RAM. Repeating this test recorded frame 1 at both points. The input file was outside the watch set for this test.

Each successful repetition also used to reconstruct the original snapshot's unit table. SCOPT now builds that table once per campaign. It continues to check every staged record and its code against the original during each join. Real three-input campaigns before and after the change agreed on all 19,866 unit rows, edge tables and dispatch counts for each input, with zero cache appends. Both campaigns passed and published their merged profiles. Applying each result to the original snapshot with `scopt profile show` reported complete coverage and the same five hottest boot-phase units and counts.

On the same three saved profiles and staged caches, the three joins took a mean of 11.89 CPU seconds with repeated reconstruction and 11.17 seconds with reuse. That saved **0.73 seconds [0.62, 0.82]**, or 6.10% [5.26%, 6.91%], over 16 paired blocks on four cores. Both arms reproduced all three original profile IDs. This timing covers offline ingestion. [Per-block times](2026-12-16-scopt-profile-ingest.csv)

## Why direct deployment could rebuild a sealed cache

The raw Compute snapshot carried its counted replay mode in a store receipt. Compiling it with the identity pipeline preserved the cache bytes, but the published artifact lost that receipt. Direct `scopt deploy` therefore launched QEMU without the captured mode. The guest returned the expected words, yet the cache changed during execution and the launcher returned `INVALID_artifact_not_used`.

SCOPT now records the verified source mode in the artifact sidecar and checks the output record flags before publication. The artifact manifest binds the sidecar and the compiled cache. Direct deployment of the identity artifact, deployment after copying it to another directory, and deployment after reimporting it all selected counted replay and passed with zero appends. The portable image also passed a paired audit against the historical raw cache and a profile run with 122,461,789 dispatches.

A fresh O4 build from the 19,866-record snapshot produced the same cache SHA-256 as the previously timed O4 image (`63a5385bfb9fe863ea768b5ae14d493a253a794e5b819806e4285c03ea4831f9`). Both its native intermediate and final artifact carried the counted mode. The final artifact deployed directly on held-out input 1 and matched all 16 words with zero appends. On held-out input 3, warm selection used counted replay for both arms and chose O4 in 12 of 12 measured pairs (median paired speedup 1.166×). Deploying that selection on input 2 also matched the oracle with zero appends. None of those commands supplied a manual sealed-mode override.

## Do the inactive checks add up to the normal-clock gap?

Two diagnostics used private copies of the released SC executable with all functions at their original addresses. The first bypassed the inactive profiling checks at exception and IRQ delivery in the ordinary execution loop. The second also bypassed the two cache checks in TB hash lookup, the hook query at loop selection, the exact-PC and sealed deadline checks on re-entry, the two cache recovery calls, and the sealed-mode query and recorder call in translation. Each substitution supplied the result those sites produce with no cache and no profiling. Only no-file runs used these executables.

The two release controls and the two diagnostic copies ran in 192 balanced four-arm blocks on eight cores at the production 1 kHz tick rate. All 864 launches, including warm-ups, matched the 16-word guest oracle. A few runs consumed up to 2.05 seconds of CPU against a typical 1.03 seconds. The table gives both the original geometric mean of paired CPU ratios and a median sensitivity analysis. Both intervals use 20,000 block bootstrap samples within core and input.

| Comparison | Geometric mean change [95% interval] | Median change [95% interval] |
|---|---:|---:|
| Released SC vs ordinary treb-wip | −0.68% [−2.04%, +0.49%] | +0.74% [+0.68%, +0.84%] |
| Bypass exception and IRQ profiling checks vs released SC | +0.19% [−1.02%, +1.42%] | −0.05% [−0.13%, +0.03%] |
| Bypass all tested checks vs released SC | +1.05% [−0.30%, +2.53%] | −0.14% [−0.21%, −0.01%] |
| Bypass all tested checks vs ordinary treb-wip | +0.36% [−0.74%, +1.29%] | +0.53% [+0.45%, +0.71%] |

The two groups of four cores gave median release gaps of +0.74% and +0.76%. Both gave a −0.14% median change when the combined diagnostic bypassed the checks. The mean intervals were wide. Even after bypassing all tested checks, the typical SC run still consumed more CPU. This experiment leaves the cause of that residual difference open. [Per-launch timings](2026-12-16-compute-inactive-checks.csv)

## Does the placement of translated blocks explain the no-file gap?

Using the same two release executables, a debugger advanced the start of the first translation region by 0, 64, or 2,048 bytes at startup, then detached before the firmware ran. This moved the block descriptors and generated host code together. The host executable and TCG prologue stayed in place. On counted input 1, the six perf maps agreed on the order, lengths and labels of all 12,322 generated entries. Each address moved by exactly the requested offset. All six probes matched the guest oracle.

The normal-clock timing compared all six arms in each of 144 balanced blocks on eight cores and three held-out inputs. All 1,008 timed and warm-up launches matched the 16-word oracle. Process CPU was charged to the QEMU child. The intervals use 20,000 paired block bootstrap samples stratified by core and input.

| Additional bytes before first TB | SC vs ordinary, geometric mean [95% interval] | SC vs ordinary, median [95% interval] |
|---:|---:|---:|
| 0 | +1.60% [+0.39%, +2.97%] | +0.82% [+0.70%, +0.94%] |
| 64 | +0.75% [−0.37%, +1.95%] | +0.63% [+0.52%, +0.84%] |
| 2,048 | +1.01% [−0.22%, +2.31%] | +0.82% [+0.72%, +0.90%] |

Moving the first TB one cache line increased typical CPU time by 0.36% on ordinary QEMU and 0.29% on SC-enabled QEMU. The paired median change in their ratio was −0.15% [−0.36%, +0.05%] at 64 bytes and −0.08% [−0.27%, +0.08%] at 2,048 bytes. The placement of generated code affected both executables. The gap persisted at each tested placement. [Per-launch timings and addresses](2026-12-16-compute-jit-placement.csv)

## Why profile setup read the sealed cache twice

Before the first profiling launch, SCOPT checked the sealed capture's SHA-256 and then hashed the same cache again for the isolation check. Each pass over the 2.15 GB logical O4 file took about 1.2 CPU seconds, including its sparse holes. SCOPT now uses the initial isolation digest for replay verification. It still checks the artifact manifest and computes a fresh digest at the end of the campaign. Overlapping watch paths share one observation of each file in each check.

Timing from the public profiling entry point to the first deployment used 16 paired blocks per image on four cores. Mean preflight CPU dropped from 3.07 to 1.89 seconds on the raw snapshot, saving 1.18 seconds [1.18, 1.19]. On the compiled O4 artifact it dropped from 2.41 to 1.23 seconds, saving 1.18 seconds [1.17, 1.19]. A real profile of the portable identity artifact with its cache also explicitly watched passed with zero appends. It matched the earlier campaign on all 19,866 units, the edge tables and 122,461,789 dispatches. In a repeat with the same run name, the only differences in the 402,096-byte QEMU profile were the creation timestamp and its header checksum. The resulting SCOPT profile differed only in the recorded QEMU profile digest and the derived profile ID. [Per-block CPU times](2026-12-16-scopt-profile-preflight.csv)

Taking the entire isolation snapshot before deciding whether a profile could run delayed rejection of an unmarked exact-PC cache. In a traced reproduction, that intermediate implementation used 2.57 CPU seconds and hashed the 2.15 GB cache. SCOPT now records the cache fingerprint when a verified mode declaration needs it and collects the remaining watched files only after mode checks pass. The same input returned `exact_pc_needs_sealed` in 0.019 CPU seconds with zero full-cache hashes. A valid campaign that changed a watched file after deployment still failed isolation and left the optimizer store empty.

## Does the ordinary dispatcher recover the remaining time?

A private SC executable linked a second copy of the execution loop from the ordinary QEMU object. The control called its usual SC-build loop. Changing four bytes of one call displacement selected the ordinary loop and its local lookup code for the treatment. The generated-code lookup helper, translator, recovery functions, interrupt controller and their addresses remained the same between these two executables. The experiment includes the different address of the selected loop. Each run used the release plugin, the original firmware and no cache file.

On the normal clock, selecting the ordinary loop changed whole-process CPU by −0.01% [−0.47%, +0.44%] using geometric means and −0.10% [−0.25%, +0.06%] using medians. The median difference from the ordinary release was still +0.68% [+0.47%, +0.81%]. With instruction counting, selecting the ordinary loop changed CPU by −1.58% [−4.14%, +0.97%] on the geometric mean and +0.19% [+0.07%, +0.37%] on the median. Each clock used 96 paired four-arm blocks. All 864 measured and warm-up launches matched the guest oracle. These measurements supply no basis for shipping a duplicate execution loop. [Per-launch timings](2026-12-16-compute-dispatch-object.csv)

## Does matching the ordinary lookup helper's address within a page recover the gap?

Three private links placed the no-file lookup helper at page offsets `0x6e0` (the SC release offset), `0x730` and `0xf30` (the ordinary release offset). Across these links, only the 477-byte helper and its 39-byte setup routine moved among 65,326 defined function and object symbols. On all three counted Compute inputs, offsets `0x730` and `0xf30` produced identical host instruction bytes and helper-slot ordering for every translated block. Compared with `0x6e0`, both reordered helper addresses in the constant pools. All changed host instruction bytes were displacements to the same helper symbols.

Each of three cohorts compared the three links and both release executables in 120 balanced five-arm blocks on four cores. All 1,980 launches including warm-ups matched their guest oracle. The table gives the median whole-process CPU change relative to the private link at `0x6e0`, with paired 95% intervals. Compute ran on the same 25 MHz board and Libbench used three final inputs on its 25 MHz fixture.

| Helper offset | Compute, normal clock | Compute, counted | Libbench, normal clock |
|---|---:|---:|---:|
| `0x730` | +0.34% [+0.08%, +0.52%] | +0.06% [−0.18%, +0.19%] | +0.49% [+0.22%, +0.92%] |
| `0xf30` | +0.03% [−0.15%, +0.32%] | −0.12% [−0.31%, +0.08%] | +0.72% [+0.35%, +1.29%] |

The geometric-mean intervals for all six comparisons included zero. At the ordinary helper offset, the normal-clock Compute median remained +0.67% [+0.48%, +0.97%] above the ordinary executable. Matching this individual offset did not recover the slowdown and increased typical Libbench CPU relative to the diagnostic control. The production link keeps its existing placement. [Per-launch timings](2026-12-16-compute-lookup-placement.csv)

## When does an O4 cache cost more than raw?

On counted Compute, O4 used 3.96% more QEMU process CPU than raw at 64 frames even though it ran the timed firmware section 11.27% faster. The guest starts that timer after QEMU has loaded the cache. At 64 frames O4 saved a median 0.288 ms inside that window, while the complete emulator used an extra 0.865 ms of CPU. At 256 frames the guest saved enough time to cover the extra loading work. These are points measured on this firmware and host.

| Frames × passes | Raw vs ordinary, process CPU | O4 vs ordinary, process CPU | O4 vs raw, process CPU [95% interval] | O4 vs raw, guest timer |
|---|---:|---:|---:|---:|
| 4 × 1 | −3.11% | +1.98% | +5.50% [+4.81%, +6.45%] | +0.87% |
| 64 × 1 | −11.78% | −7.85% | +3.96% [+3.24%, +4.80%] | −11.27% |
| 256 × 1 | −10.08% | −11.95% | −1.59% [−2.30%, −0.98%] | −16.37% |
| 1,024 × 1 | −7.05% | −15.48% | −9.59% [−10.23%, −8.74%] | −18.34% |
| 2,400 × 1 | −4.90% | −17.09% | −13.06% [−13.34%, −12.75%] | −17.91% |
| 2,400 × 14 | −1.48% | −18.97% | −17.76% [−18.12%, −17.41%] | −18.19% |

The table reports paired medians. Ordinary means the uncached ordinary treb-wip build. Each of the first four rows uses 144 blocks on four cores and three inputs. The final two use 96 blocks each. Bootstrap intervals resample blocks within core and input. Each of the 2,736 warm-up and measured launches reproduced the oracle. Every cache ran from a fresh private copy and appended zero TBs. The process clock excludes copying the image before launch. [Per-launch timings](2026-12-16-compute-sealed-work-length.csv)

In 72 separate debugger launches, the median CPU inside the cache loader was 4.210 ms for raw and 5.022 ms for O4. O4 spent 0.782 ms loading its extension, including 0.616 ms sorting 19,866 record indices by host-code offset. Raw's public cache skipped this extension. The sealed lookup preparation sort shared by both images took 0.877 ms for raw and 0.875 ms for O4. The O4-only extension work accounts for most of the observed loader difference. Each diagnostic used the released executable, process CPU clocks at the function or call boundaries, and a guest output check. The throughput table uses separate launches without debugger probes. [Loader phase measurements](2026-12-16-compute-loader-phases.csv)

The native intermediate produced by the same O4 compilation also uses the public format. In a separate 72-block comparison per length, it used more process CPU than raw at 4 frames (+1.44%, 95% interval [+0.58%, +2.79%]), 64 frames (+1.75% [+1.05%, +2.76%]) and 256 frames (+1.68% [+0.67%, +2.29%]). The guest-timer intervals included zero at all three lengths. All 504 launches matched the oracle and appended zero TBs. This intermediate also failed to improve on raw for the short workloads. [Intermediate vs raw timings](2026-12-16-compute-native-stage-short.csv)

The previous SCOPT selector promoted O4 at 64 frames. It won 11 of 12 guest measurements, but its 12 complete launches took 2.782 seconds against 2.716 seconds for raw. SCOPT now reuses the launcher's monotonic clock from process start through exit, covering FastDyn startup, QEMU, guest execution and shutdown. It requires a lower total and paired evidence of improvement on both clocks for every confirmation case. Training ranks candidates on both clocks too. A new 64-frame campaign retained raw. O4 won all 12 guest measurements and just 3 complete launches. At 2,400 frames × 14 passes O4 won all 12 pairs on both clocks, with total launch time of 13.551 seconds against 15.820 seconds. Both selections deployed in counted sealed mode and matched their guest oracle with zero appends. Deployment also accepted the earlier long-run candidate receipt and rejected the older short-run promotion after recomputing the launch evidence. [Selection trial times](2026-12-16-scopt-whole-launch-selection.csv)

## Does the placement of the CPU and jump cache explain the no-file cost?

With the normal clock, the median SC-enabled vs ordinary process CPU gap was +0.69% [+0.46%, +0.84%] at the allocator's original addresses. Giving both builds the same address for the Cortex-M CPU object yielded +0.63% [+0.49%, +0.82%]. Matching the TB jump cache yielded +0.52% [+0.30%, +0.76%]. Matching both yielded +0.60% [+0.40%, +0.83%]. The paired median change from matching both was −0.09% [−0.66%, +0.35%]. With instruction counting, the median gap at matched addresses was +0.21% [−0.08%, +0.41%].

Each clock used 96 eight-arm blocks on four cores. All 1,728 launches matched the guest oracle. A diagnostic allocator supplied the same page-aligned buffers to both released builds, and eight independent debugger launches verified the addresses used at CPU execution. The normal-clock geometric-mean interaction for matching both was −3.92% [−7.38%, −0.59%], indicating sensitivity to long runs. The typical no-file gap persisted. Its cause remains open. [Per-launch addresses and timings](2026-12-16-compute-cpu-state-placement.csv)

## Which no-file checks grow with the workload?

On the 25 MHz counted fixture, the vCPU called the SC TLB mapping-change hook eight times at each of 64, 256 and 1,024 frames on both inputs. Other hooks did scale with work. On input 1, going from 64 to 1,024 frames added 3,756 execution-loop hook queries, 1,848 host-PC lookups, 1,848 recovery-data lookups and 115 record calls. In Callgrind the release vCPU executed an additional 481,646 instructions relative to ordinary QEMU over this increment (+0.104%). On input 2 it executed an additional 498,756 (+0.105%). These are instruction counts from counted runs. They do not attribute the normal-clock CPU gap.

One guard still executed after the earlier combined bypass. The I/O recovery routine checks the sealed mode even with no file. Debugger probes reached I/O recovery on all three full inputs on both builds and clocks. A private SC executable jumped straight to the existing no-file continuation at that one site. On the normal clock this changed median process CPU by −0.00% [−0.61%, +0.47%] against the SC release. Bypassing this guard and all the previously tested guards still left a +0.53% [+0.17%, +1.26%] gap against ordinary QEMU. The 60 balanced five-arm blocks used four cores and three inputs. [No-file timings](2026-12-16-compute-context-placement.csv)

## Does the ARM context lookup's address explain the remaining gap?

The release executables contain identical 488-byte implementations of `arm_get_tb_cpu_state`. On the counted 64-to-1,024-frame increment on input 2, each made 571,677 calls and executed 5,145,093 conditional branches in the routine. Callgrind's predictor estimated 16,901 misses for ordinary QEMU and 105,241 for SC. Two diagnostic links per build verified an address effect in the simulator. With identical copies of the routine at offsets ending in `94f0` and `baa0`, the SC estimates were 18,895 and 111,709. The matching ordinary estimates were 23,456 and 105,362. Simulated cache and predictor events describe the model. [vCPU counters by input, build and routine](2026-12-16-compute-context-events.csv)

Real CPU timing gave a smaller effect. Switching from `baa0` to `94f0` in the SC link changed median whole-process CPU by −0.13% [−0.48%, +0.52%] with the normal clock and −0.46% [−0.93%, −0.04%] with instruction counting. A separate normal-clock cohort retained both copies in the ELF and also tested its original ARM callback. Selecting either copy instead of the original changed the SC median by +0.35% [−0.10%, +0.54%] or +0.03% [−0.26%, +0.49%], respectively. Within each build, the alternatives had identical executable instructions and named function addresses. The binding, its relocations and the ELF build ID differed. Each cohort used 72 six-arm blocks. Moving this routine supplied no demonstrated normal-clock improvement. [Native timings](2026-12-16-compute-context-placement.csv)

The two release images also started their heaps 31,952,896 bytes apart with ASLR disabled. Private copies changed only the final writable ELF segment's zero-fill size, leaving the release text and its addresses intact. Debugger checks confirmed a common heap start at each of two tested addresses. Initial process RSS at vCPU entry was about 31 MiB in both releases. At their natural heap addresses the normal-clock release gap was +1.38% [+1.16%, +1.64%]. At matched addresses the gap was +0.91% [+0.35%, +1.50%] and +0.78% [+0.42%, +1.15%]. Padding ordinary QEMU alone to the SC heap start increased its median CPU by 0.30% [+0.08%, +0.62%]. Matching the heap moved the comparison partly by slowing ordinary QEMU. It did not eliminate the SC no-file cost. Each clock used 72 six-arm blocks. All reported native launches matched the guest oracle. Intervals use 20,000 paired block resamples within core and input. [Heap placement timings](2026-12-16-compute-context-placement.csv)

## Can a public-only SCOPT cache improve short counted jobs?

`scopt sfb package` built an alternative from the same raw cache. It rewrote the instruction-count check at 225 public TB entries covering 95% of eligible training entries. It moved 44 TBs and added 3,600 code bytes. QEMU can load this image without the O4 extension. Each length below used 144 paired blocks across four cores and three held-out inputs. All 1,872 launches including warm-ups reproduced the guest oracle and appended zero TBs.

| Frames, one pass | Public-entry cache vs raw, QEMU process CPU [95% interval] | Public-entry cache vs raw, guest timer | Full O4 vs raw, process CPU |
|---:|---:|---:|---:|
| 4 | −0.36% [−1.52%, +0.60%] | −0.75% | +6.06% |
| 64 | +1.34% [−0.41%, +2.09%] | −3.74% | +5.01% |
| 256 | −0.84% [−2.28%, −0.10%] | −6.15% | −0.92% |
| 1,024 | −3.68% [−4.51%, −2.53%] | −6.43% | −8.63% |

At 64 frames even the lighter cache failed to establish a process CPU win over raw. The real selector retained raw on its 12-pair 64-frame confirmation, and that selection passed a separate deployment and oracle check. The 256-frame and 1,024-frame runs show the entry rewrite can pay for itself as the workload grows. These medians come from comparisons within each block. [Public-entry, raw and O4 launch records](2026-12-16-compute-public-entry-short.csv)

## What did exhaustive native validation cost SCOPT?

This cache had 28 distinct entry forms. For each form the offline validator exercised 65,536 counter values with each of two interrupt states. It previously saved all 131,072 old exit decisions and copies of the 32-byte state buffer, then compared the new form in a second pass. It also called `ctypes.memset` before packing each input. SCOPT now keeps both native entry functions available, initializes the same buffer from the same bytes for each call, and compares each exit and state immediately.

Across 32 paired measurements on four cores, validating groups of seven real forms used **61.15% less validator CPU [60.98%, 61.23% less]**. Median peak RSS growth over each validation process's initial high-water mark fell from 23,808 to 1,280 KiB. A separate 64-block four-way test isolated the changes. Streaming the comparisons alone saved 9.77% CPU. Initializing the state in one buffer assignment while retaining all old outputs saved 47.87%. Both changes together saved 60.89%. The full old and new runs agreed on all 3,670,016 input combinations, and 84 deliberate entry mutations produced identical rejection diagnostics. [Validation measurements and intermediate versions](2026-12-16-scopt-entry-validation.csv)

Repackaging the raw snapshot produced byte-identical sparse caches (2,149,615,248 logical bytes), capture metadata, sidecars and validation reports. A three-input sealed differential audit of the revised artifact against raw passed with zero appends in all six launches. The artifact directory IDs differ because their acceptance ledgers include publication timestamps. A fresh deployment of the revised package matched the 64-frame oracle with zero appends. The time saving applies to offline validation.

## How much no-file time is attributable to linking the SCOPT catalog?

On the 25 MHz fixture, ordinary treb-wip, the bare SC-enabled QEMU executable from the same build, and its SCOPT relink ran without a cache. All three used the release plugin, a 2 GiB TCG arena, fixed addresses and the same executable pathname. All six launch orders were represented equally per core and input. The 504 launches across the two clock configurations reproduced all 16 expected words. Each clock supplied 72 timed three-arm blocks for the paired estimates below.

| Normal-clock process CPU | Median [95% interval] | Geometric mean [95% interval] |
|---|---:|---:|
| Bare SC-enabled build vs ordinary | +0.53% [+0.28%, +0.69%] | +0.87% [+0.29%, +1.55%] |
| SCOPT relink vs bare SC-enabled build | +0.40% [+0.25%, +0.59%] | +0.07% [−0.69%, +0.73%] |
| SCOPT relink vs ordinary | +0.85% [+0.66%, +0.94%] | +0.94% [+0.46%, +1.48%] |

The release build already had a measurable no-file cost before SCOPT linked its passive helper catalog. The relink also had a small median cost, with a wider interval for its mean. In that relink, the generic execution and lookup routines moved by 4,096 bytes and retained their offsets within a page. The release-vs-ordinary median on the counted clock was +0.52% [+0.36%, +0.65%]. These comparisons measure executable differences under a fixed configuration. [Individual launches, guest timers and warm-up SysTick probes](2026-12-16-compute-release-catalog.csv)

A second comparison removed the inherited `QEMU_SC_STABLE_PLUGIN_LAYOUT` setting altogether. On Linux the SC build uses the enabled setting to wait for the RCU worker before startup allocations. On the normal clock, SC vs ordinary median process CPU was +0.76% [+0.60%, +0.80%] with the variable absent, +0.78% [+0.65%, +0.95%] with it set to zero, and +0.72% [+0.49%, +0.85%] with it enabled. The counted-clock gap with the variable absent was +0.43% [+0.37%, +0.59%]. All 1,008 launches passed the oracle. Removing the setting left a typical no-file gap. The normal-clock geometric mean with the setting absent was −0.30% [−2.20%, +0.80%], reflecting longer individual runs. [Paired no-file timings with all three settings](2026-12-16-compute-nofile-startup-setting.csv)

## Do public helper calls and entry rewrites repay startup at 64 frames?

SCOPT applied its existing public helper and counted-entry passes directly to the generic raw snapshot. The diagnostic retained all 19,866 public TBs and their entry addresses. It bound 726 helper calls and rewrote 14,460 entries in place. It used the public cache format, so loading it skipped the semantic extension. Two controls were the original raw image and a byte-identical repack. A fourth arm applied helper specialization alone.

| Frames | Helper-only vs raw, process CPU | Both passes vs raw, process CPU [95% interval] | Both passes vs raw, guest timer |
|---:|---:|---:|---:|
| 4 | −0.57% | +0.33% [−1.01%, +1.19%] | +0.54% |
| 64 | −0.96% | −1.52% [−2.88%, +0.20%] | −5.38% |
| 256 | +0.50% | −1.47% [−2.63%, −0.50%] | −6.15% |
| 1,024 | −0.27% | −4.28% [−5.07%, −3.34%] | −6.68% |

At 64 frames, the raw guest timer covered a median 2.69 ms and the emulator used 22.57 ms of process CPU. A faster timed guest loop has limited influence on a launch that short. Relative to the byte-identical repack, the combined passes changed median process CPU by −0.17% [−1.09%, +0.95%]. At 256 and 1,024 frames the combined passes beat both raw controls. The table gives paired medians from 96 blocks per length on eight cores and three inputs. All 1,632 launches matched the oracle and appended zero TBs. [Per-launch process and guest timings](2026-12-16-compute-public-helper-entries.csv)

The separately packaged candidate passed the three-pair sealed differential audit with zero appends. On the 64-frame selection case it won 12 of 12 guest timings and 3 of 12 complete launches. Total FastDyn-plus-QEMU time was 2.895 s for the candidate and 2.842 s for raw. The released selector retained raw and its deployment reproduced the expected output with zero appends. The candidate remains experimental.

## Why did confirming the original warm cache take over two seconds?

When tuning found no winning candidate, its final confirmation supplied the same cache pathname for both arms. SCOPT computed SHA-256 over the full 2,149,615,248 logical bytes twice before returning the raw selection. It now freezes the source fingerprint and hashes each distinct cache pathname once per selection. Separate files still receive independent content checks, including when they contain identical bytes.

In 24 paired measurements on four cores, the median CPU for this selection fell from 2.361 s to 1.187 s. The median paired reduction was 49.64% [49.50%, 49.78%]. The old and new commands produced equal selection documents in every block. This saving occurs during SCOPT selection before emulator launch. [Paired confirmation costs and hash counts](2026-12-16-scopt-selection-hashing.csv)

## Can SCOPT save the O4 startup cost by presorting public records?

The sealed loader groups records by guest PC and execution context. The O4 extension also looks up records by host TB offset. The two orders differ. Diagnostic copies rearranged only the on-disk record array, preserving all generated code, host addresses and the relative order of every group of duplicate dispatch keys. Sorting O4 by guest PC and context changed the slots of 19,856 records. Sorting by host offset changed 18,937. The raw cache was already in host order.

| O4 record order | Median sealed key sort | Median extension offset sort | Median entire loader |
|---|---:|---:|---:|
| Published | 0.819 ms | 0.604 ms | 4.689 ms |
| Guest PC and context | 0.642 ms | 0.915 ms | 4.814 ms |
| Host TB offset | 0.842 ms | 0.500 ms | 4.698 ms |

Guest-key order saved 0.177 ms in the sealed sort and added 0.311 ms in the extension sort. In a separate 72-block timing comparison on 64-frame jobs it increased median O4 process CPU by 1.47% [+1.07%, +1.84%] and guest time by 2.78% [+1.83%, +3.39%]. Host order changed process CPU by −0.98% [−1.80%, +0.98%]. A duplicate raw control, in its existing host order, measured +1.13% [+0.14%, +2.01%] versus raw, showing the scale of run variation at this length. All 504 timing runs and 72 separate debugger probes matched the oracle and appended zero TBs. Presorting the records supplied no end-to-end fix. The published artifact retains its original order. [Whole-process and guest timings](2026-12-16-compute-sealed-record-order.csv) · [Loader phase measurements](2026-12-16-compute-sealed-record-order-phases.csv)
