# How SCOPT's catalog link affected uncached dispatch

On this x86-64 host, adding SCOPT's passive helper objects at the front of the emulator link made one uncached Cortex-M3 indirect-branch workload 34.09% slower than the same SC-enabled build without those objects. No cache was open. Moving the three objects behind the emulator objects and ahead of the libraries reduced elapsed time by 25.48% against the old catalog link. That gain depended on where Linux mapped QEMU's generated code. With ordinary address randomization the same link-order comparison gave +0.19% [−0.63, +1.22]. The remaining whole-program no-file Compute difference has only a partial explanation.

The December 16 Compute measurements cover the remaining no-file cost and the eight translations missing from the raw capture. [No-file profiling](#where-the-remaining-no-file-compute-cost-occurs) · [Raw and O4 replay](#why-a-freshly-recorded-raw-compute-cache-can-lose-throughput) · [Coverage fix and verification](#covering-the-missing-compute-paths-during-capture) · [Release plugin and offline specialization](#the-release-plugin-raw-capture-and-offline-helper-specialization)

The counted sealed follow-up compares ordinary execution, no-file SC, raw and O4 on the 25 MHz fixture. [Sealed replay, audit failure and hash-lookup diagnostics](2026-12-16-sealed-compute-audit.md)

## What executed

Each of four million guest loop iterations jumped to two targets and checked the result of adding one and three. Two register-indirect jumps to guest addresses `0x08004180` and `0x080041c4` evicted each other from QEMU's per-CPU jump cache. Moving the second target to `0x08004240` allowed both entries to remain resident. In a Callgrind comparison of 2,048 and 1,024 iterations, the additional iterations made exactly 2,048 indirect lookups in each build. Every lookup reached the TB hash table in the collision case, and zero reached it in the distinct-slot case. Direct branches with the same targets and arithmetic made zero indirect lookups. The real Compute input-1 trace had 620,284 hash lookups from 18,394,748 indirect lookups in plain QEMU, about 3.4%. The all-collision timing therefore cannot be applied to the whole guest.

The original SCOPT link shifted the within-page offsets of `helper_lookup_tb_ptr` from `0x3f0` to `0x610` and `tb_htable_lookup` from `0xe10` to `0x030`. The new link preserves the original within-page offsets of both functions. It uses the same generic QEMU objects, passive native helper bodies and 11,239-byte catalog. An independent reconstruction of the old link had the deployed executable's SHA-256. The diagnostic new link matched every allocated ELF section of the production linker output, including addresses, sizes, flags and contents. The effect can be attributed to host layout. These timings do not identify a particular hardware predictor or cache.

| Guest or host control | Elapsed-time change, new link versus old |
|---|---:|
| Two colliding indirect targets, fixed addresses and 32 MiB TCG arena | −25.48% [−25.90, −25.05] |
| Two distinct indirect targets, otherwise identical | +0.03% [−0.62, +0.69] |
| Eight other colliding guest-target pairs, fixed addresses | −23.84% to −24.69% across pairs |
| Same ELF path and arguments, fixed addresses, ordinary environment | −26.13% [−26.88, −25.46] |
| Separate fixed-address validation at 52 and 68 MiB | −26.30% [−28.52, −24.74] and −26.29% [−27.69, −24.44] |
| Separate repeats at 28 and 72 MiB, averaging identical-binary controls within each block | +0.43% [+0.11, +0.77] and +0.41% [+0.08, +0.73] |

In the first eight arena sizes, the large gain occurred at 16 and 32 MiB. Both JIT mappings ended in `c00000` in the low 24 address bits. In eight further sizes, the two mappings with those low bits again showed the large gain. The initial 28 and 72 MiB measurements showed losses of 4.50% and 4.23%. A separate 64-block repeat at each size, using the same executable path and two independent run labels per binary, narrowed both estimates to about 0.4%. The measured process CPU penalties in that repeat were +0.38% and +0.32%. Selecting a special TCG arena size at runtime would require assuming that these results generalize to other hosts. The change is confined to SCOPT's offline link order.

## Does the optimized cache beat uncached QEMU?

The following comparisons used fresh generic captures and separately compiled SCOPT O4 caches bound to the new executable. The shift comparison used 60 paired blocks across two pinned cores. Compute used 24 paired blocks across two cores and three held-out inputs. Compute ran with its fixture's 25 MHz clock and 32 external IRQ lines. Every run matched all 16 expected words. On Compute the restore receipts recorded 530–572 attempts within the benchmark. Shift receipts recorded 88 validated blocks and 14 restore attempts per launch. O4 specialized 17 shift helper calls, rewrote 72 counted entries and passed the standalone native audit.

| Time relative to uncached plain treb-wip | Cortex-M4 counted arithmetic shift, sealed | Cortex-M3 FreeRTOS Compute, ordinary |
|---|---:|---:|
| Newly linked SC-enabled executable, no file | +0.33% [+0.05, +0.62] | −0.72% [−4.35, +1.53] |
| Raw capture | +7.19% [+6.82, +7.53] | −1.43% [−5.05, +0.77] |
| SCOPT O4 replay | −25.39% [−25.68, −25.10] | −11.77% [−15.24, −8.22] |
| O4 relative to its own raw input | −30.39% [−30.64, −30.14] | −10.50% [−12.34, −7.57] |

In the same shift blocks, plain treb-wip versus uncached main was −0.09% [−0.45, +0.27], and O4 versus uncached main was −25.46% [−25.73, −25.19]. In a separate comparison with each executable's own freshly trained cache, new versus old O4 was +1.01% [−2.37, +5.35] for Compute. On shift, a 96-block repeat gave +0.20% [−0.84, +1.44]. These checks establish an O4 gain over uncached execution on the two fixtures. They leave small differences between O4 executables unresolved.

Compute on the generic board defaults remains a negative finding. In the randomized-address, clock-instrumented comparison, the new no-file executable used **3.92% more vCPU time** than plain treb-wip [+0.13, +8.68]. Against the old catalog build the same comparison gave −3.71% [−7.84, +0.48]. Earlier controls isolated time in indirect lookup and NVIC priority scans. The large synthetic collision effect does not explain the full board-default result. [No-file Compute profiling and prior controls](2026-12-14-scopt-regression-root-causes.md#sampling-the-no-file-lookup-and-interrupt-controller-costs)

## Reproducing the collision control

Assemble the guest with GNU Arm binutils. Use `--defsym DISTINCT=1` for the distinct-slot case and `--defsym DIRECT=1` for direct branches. All four assembled firmware images matched the measured guest bytes. Build the old and new executable with the same Meson link inputs and helper catalog. Time between the two semihosting markers and require exit status zero. The retained measurements used an Intel Xeon w5-3435X and Linux x86-64. Negative percentages mean less time. The intervals are 95% paired bootstrap intervals on geometric mean time ratios, resampling within core and, for Compute, input. [Guest source](../../scopt/tests/qemu/catalog_dispatch.S) · [Run order, addresses and individual timings](2026-12-15-scopt-catalog-placement.csv)

```sh
arm-none-eabi-as tools/scopt/tests/qemu/catalog_dispatch.S -o lookup.o
arm-none-eabi-ld -Ttext=0x08004000 -e reset lookup.o -o lookup.elf
taskset -c "$CORE" setarch x86_64 -R "$QEMU" \
  -M cortexm,memory-backend=ram0 -cpu cortex-m3 -m 32M \
  -object memory-backend-ram,id=ram0,size=32M \
  -global cortexm-soc.ram_baseaddr0=0x20000000 -global armv7m.init-nsvtor=0x08004000 \
  -display none -semihosting-config enable=on,target=native \
  -kernel lookup.elf -accel tcg,thread=single,tb-size=32
```

## Training reliability

Fresh profile collection exposed a second SCOPT defect. GDB collected the counters at the target's exit syscall, then tried to inspect a thread that QEMU had already destroyed. A successful training run could be rejected with `Couldn't get registers: No such process`. The collector now detaches after saving the counters and reads the actual process status reported by QEMU's waiting parent. Both a valid counter dump and a successful target exit are required. The stress control classified all 128 runs correctly, including 64 deliberately unsuccessful exits. Automatic profile collection and O4 publication also completed on FreeRTOS Compute. The two changed unit-test files had 23 passes and two LLVM-dependent skips in the available environment. The complete SCOPT suite had 2,534 passes, 698 skips and the same 23 failures as the comparison revision. [Profile collector fix](https://github.com/boardrunner2049/FastDyn/commit/d88b264113644f2ef793949a66b7a10c20100bd0)

## Can unused catalog relocations explain the remaining no-file time?

**A build without the catalog still showed the slowdown.** Across 48 paired blocks on two cores and three held-out inputs, bare SC-enabled QEMU used 1.78% more vCPU time than plain treb-wip [+0.99, +2.41] with the default board clock and randomized addresses. Both executables ran without a cache. The bare executable contained neither SCOPT's helper implementations nor its catalog. This measurement puts part of the regression outside SCOPT's catalog link. It does not attribute that difference to any individual loader check.

The 99-entry scalar catalog also made the ELF loader relocate 99 pointers on every launch. SCOPT uses those references to keep helper implementations callable when the linker removes unused sections. QEMU never reads them. A diagnostic replaced the pointers with link-time relative offsets and moved the 11,239-byte catalog JSON outside the loadable segments. The JSON bytes and callable implementations were preserved. Dynamic relocations fell from 143,489 to 143,390 and total loadable file bytes from 29,887,397 to 29,873,773. The generic lookup and NVIC priority routines returned to their exact addresses in the bare executable. Linux loader statistics independently counted 99 fewer relative relocations. These operations finish before the guest benchmark begins.

| Diagnostic versus previous scalar catalog | Change in time, paired 95% interval |
|---|---:|
| Complete `--version` process CPU time, 128 blocks with duplicate run labels and the same pathname | −1.51% [−2.57, −0.45] |
| Relocation cycles reported by the dynamic loader in that comparison | −0.05% [−1.07, +0.99] |
| No-file Compute vCPU time, default board and randomized addresses, four executables | +0.13% [−0.30, +0.60] |
| Same workload, equal executable pathname, duplicate run labels | +1.81% [+0.21, +3.94] |
| Same workload, independent two-executable comparison, 96 pairs | −0.34% [−1.32, +0.57] |
| Zero-tick Compute vCPU time, fixed addresses, four executables | +3.00% [+0.29, +6.69] |
| Zero-tick repeat, equal pathname and duplicate run labels | +0.08% [−1.11, +1.30] |

Freshly captured and independently optimized caches also replayed correctly with the diagnostic. On counted shift O4 beat plain by 25.40% [24.97, 25.86], while raw replay lost 7.20% [6.58, 7.73]. On Compute, O4 beat plain by 7.49% [3.83, 10.55] and raw replay lost 3.51% [1.54, 5.77]. Comparing the two binaries' freshly trained raw Compute caches directly gave +2.28% [−2.37, +7.59]. All held-out Compute launches checked all 16 words. The relocation experiment reduced loadable bytes and runtime relocations, but produced conflicting guest timings, including a measured loss. The deployed scalar catalog keeps its existing representation. [Run order and measurements](2026-12-15-scopt-catalog-retention.csv)

## When the linker discarded the specialization catalog

SCOPT first combines native helper objects into a relocatable bundle. A later link incorporates that bundle into the emulator. With GNU gold 1.16 (binutils 2.42), the intermediate link dropped the GNU ELF section-retention flag. The final link with `--gc-sections` discarded the catalog and its otherwise unreferenced helper implementations. O4's automatic capability check then found an executable without a catalog. This was reproducible with a single helper. With the same compiler and BFD as the partial linker, both the catalog and the callable function survived.

SCOPT now verifies that flag before publishing a bundle. If the partial linker lost it, SCOPT repeats that step with BFD, verifies the result and leaves the final linker selection to the caller. In the 99-helper build, the corrected gold path and the previous BFD path produced byte-identical bundles and byte-identical QEMU executables (executable SHA-256 `1b515096749e44b0dd61b40345d43b61790db738f36e69253d846f3587363d63`). On a fresh counted-shift capture from that executable SCOPT specialized 17 helper sites. The standalone native audit accepted the result. Raw and optimized replay both passed the guest and each recorded 88 validated blocks and 14 restore attempts. The regression test also checks that the linker still discards an unrelated function. [Linker test](../../scopt/tests/unit/test_prepare_helper_catalog.py)

## How much do inactive dispatch checks cost?

Compute input 1 reached the TB hash table on about 3.37% of its indirect lookups. To reproduce that mix, build the dispatch guest above with `--defsym CONFLICTS=17`. Both indirect jumps execute every iteration. A 512-entry target table sends the second jump to a colliding address on 17 iterations. The two colliding targets evict each other. Subtracting Callgrind runs of 1,024 and 2,048 iterations gave 68 hash lookups in 2,048 indirect jumps (3.32%). Counts below are exclusive x86-64 instructions in the two QEMU functions.

| No-file build in the mixed-target guest | Indirect lookup helper | Hash lookup |
|---|---:|---:|
| Plain treb-wip | 164,384 | 5,848 |
| Bare SC-enabled | 175,032 | 6,596 |
| Compile out the two inactive profiling tests | 164,656 | 6,596 |
| Compile out the three inactive cache-loader tests | 170,664 | 5,848 |
| Compile out both sets | 164,384 | 5,848 |

This accounts for 11,396 extra host instructions in those functions, or 5.56 per indirect lookup. The counts include changes in code generated by the host compiler. When every indirect jump hit the per-CPU jump cache, the helper alone executed 85 instructions per lookup in the enabled build and 80 in plain QEMU.

On actual Compute input 1, Callgrind measured 88.73 instructions per lookup across these two functions with SC enabled, 83.16 in plain QEMU and 83.16 with both sets of checks compiled out. Each replay made more than 18.35 million indirect lookups and reproduced the 16 expected output words. This independently confirms 5.57 extra instructions per lookup on the real workload.

Elapsed time depended on the guest. With all targets colliding and ordinary address randomization, compiling out the profiling tests reduced guest time by 3.24% [1.30, 5.62]. At the representative 3.32% hash lookup rate, removing both sets changed time by −1.21% [−5.13, +2.19]. On three real Compute inputs with default board settings and randomized addresses, removing both sets changed vCPU time by +0.50% [−2.30, +3.56], across 48 paired blocks. Those tests explain extra executed instructions. Their contribution to the full board-default elapsed-time difference remains unresolved.

A second diagnostic moved the mismatched instruction-budget check to the sealed deadline lookup. From the same guest PC the normal dispatcher selected a seven-instruction TB and cached it in the ordinary jump cache. With a one-instruction budget the dispatcher selected the one-instruction TB and kept it out of that slot. Both executable variants passed both activation orders and the flush tests. In the catalog-linked executable, the change moved no-file Compute vCPU time by −0.78% [−1.75, +0.59] with ordinary address randomization and default board settings. In the 3.32% synthetic guest, the bare diagnostic took 2.94% longer [+1.21, +4.78] in the first comparison. An independent 80-pair repeat on two other cores gave −2.66% [−5.76, +0.49]. These timings do not establish a reliable benefit. The production dispatcher retains its existing loader checks.

## Which fixes belong in SCOPT?

Automatic helper training rejected a valid compiled FastDyn launch when the executable's basename differed from `qemu-system-*`. The same binary had recorded the raw cache and successfully collected all three edge profiles. The replay collector now verifies the executable's device, inode, size and modification time against the capture and accepts the recorded executable under its actual name. A different executable with the conventional filename still fails the identity check. The fixed-address requirement, plugin identity, firmware digest and captured settings still apply.

The same three profiles and raw cache then produced O4 without a recapture or executable rename. The standalone native-stage audit accepted the helper edits. The final loader check accepted all 1,091 records, and the raw and O4 held-out runs reproduced all 16 guest words. Across 24 paired blocks, the diagnostic executable's raw Compute replay took 3.87% longer than plain QEMU [+0.20, +8.52]. Its O4 cache took 10.76% less time than plain [8.66, 12.62] and 14.09% less than its raw input [11.65, 16.89]. The production executable's O4 in the same blocks beat plain by 8.79% [5.53, 11.33]. In a separate direct comparison, the diagnostic and production O4 caches differed by −0.76% [−2.97, +1.88]. Each executable trained and consumed its own cache.

SCOPT also copied each successful positional read into a bytearray and back into bytes while parsing the raw records and TB bodies. Returning a complete read directly avoids both copies. Short reads still accumulate subsequent data until the request is complete or reaches EOF. With warm filesystem pages, strict parsing used 3.08% less process CPU on the 1,091-record Compute cache [2.27, 3.93] across 120 pairs, and 3.46% less on the 51,119-record flight cache [3.13, 3.78] across 40 pairs. Snapshot identities matched for every pair. In 24 pairs per fixture the complete `scopt sc dump --no-records --check --json` command produced identical output and changed process CPU by −0.47% [−3.82, +3.00] for Compute and −1.82% [−2.95, −0.41] for flight. These are offline costs. [Per-run measurements](2026-12-15-scopt-dispatch-and-cache-reads.csv)

The full SCOPT suite had 2,544 passes, 698 skips and the same 23 failing test cases as the comparison revision.

## Does O4 cover the overhead on the generic board defaults?

SCOPT trained on a fresh ordinary raw capture with the Cortex-M3 board defaults used in the no-file investigation (168 MHz, 240 external IRQ lines, icount off). The same executable recorded the 1,101 TBs and loaded the resulting raw and O4 caches. The three training profiles completed with zero appends. All timings below are on three held-out inputs. Every launch reproduced all 16 expected words. Warm-up receipts recorded between 526 and 572 restore attempts inside the Compute window, depending on input and cache. Each timed replay used a fresh cache copy.

| Comparison | Change in time (95% paired interval) |
|---|---:|
| Plain treb-wip vs uncached main, fixed host addresses | −2.55% [−4.91, −0.48] |
| SC-enabled, no file vs plain treb-wip, fixed | +6.65% [+2.34, +12.57] |
| Raw replay vs plain treb-wip, fixed | +3.74% [+1.68, +6.28] |
| O4 vs plain treb-wip, fixed | −10.47% [−11.45, −9.41] |
| O4 vs uncached main, fixed | −12.75% [−15.17, −10.57] |
| O4 vs its raw input, fixed | −13.70% [−15.73, −12.00] |
| Plain treb-wip vs uncached main, ordinary randomization | +1.00% [−1.52, +3.89] |
| SC-enabled, no file vs plain treb-wip, ordinary randomization | +0.19% [−3.03, +3.29] |

The fixed-address comparison used 60 paired blocks across two cores. The no-file randomized comparison used 36. In the fixed-address run the median paired no-file penalty was 2.09%. On core 2, two SC-enabled launches took 3.69 and 3.13 seconds against 1.14 and 1.13 seconds for plain in the same blocks. Those two pairs contributed 57% of the sum of the 60 log time ratios. Both are included above. This experiment did not measure the reason those processes stalled.

A separate no-file repeat used two different cores, the same executable pathname for every launch, and duplicate run labels for each binary. Averaging the duplicate labels within 24 balanced blocks gave **+0.94% [+0.07, +1.78]** for guest-window elapsed time, **+1.43% [+1.14, +1.72]** for whole-process CPU time, and −0.15% [−2.44, +2.01] for whole-process elapsed time. Even the two labels for plain QEMU differed by 1.66% in guest elapsed time. A small CPU cost persists. A fixed 6% charge per run would misrepresent these results.

In a separate 36-block comparison the native stage inlined two calls to `helper_shl_cc` and changed guest time by −2.53% [−10.05, +3.81] against raw. The full cache reduced time by a further 9.81% [2.81, 16.51] against that native stage. Additional changes included 104 return-chain edits, 148 static-chain edits and 27 helper specialization sites. The comparison measures their combined effect. The native-stage standalone audit passed V24. [Run order and individual measurements](2026-12-15-scopt-board-defaults.csv)

## Audit regressions found during replay

* An older artifact with a stored verdict could pass V8 after losing a capture file. The auditor regenerated the missing evidence from the source snapshot. SCOPT now reimports the captures shipped with these artifacts, in capture order. On a real 1,101-TB Compute archive the public audit accepted the complete artifact and rejected the missing-capture control. A separate two-capture test verifies that losing just the second file also fails. On a 64-TB archive the corrected audit used 12.29% less process CPU [11.77, 12.86] across 16 pairs.
* The dynamic comparison rejected matching raw and O4 Compute executions because FastDyn's `debug_log` virtual prints the fractional QEMU virtual-clock time beside each message. With icount off this field varies with elapsed execution time. For a configured debug message SCOPT now compares its CPU number, text and position, and records when timestamps accounted for a hash difference. The original hashes are preserved. With icount on the entire timestamp is compared. Two real counted replays produced identical marker times (0.004231 and 0.006590). Six held-out raw/O4 differential checks across all three inputs passed. SCOPT's semantic-region compiler receipt now names the dynamic audit command and its required arguments.
* SCOPT reports a missing bundle or runtime identity before linking, and links a publication failure to the acceptance entry it supersedes. The layout and relocation tests run the independent audit explicitly. An omitted fixup or an unrelated changed byte still fails the audit. [Audit regression tests](../../scopt/tests/unit/test_compiler_audit_split.py)

On the tested tree the complete SCOPT test invocation finished with 2,571 passes, 698 skips and zero failures. Recompiling the board-default Compute snapshot with the saved edge profile and helper counts reproduced both timed cache files byte for byte. The full cache SHA-256 was `0c18386f4c14b95d9b143ba23fdd0103941d07c5ff228f97d261b78dc5b93da9`. The regenerated artifact passed its advertised dynamic audit against the raw snapshot on held-out input 1.

## What the Compute cache saves in the guest window

These experiments use the production SC-enabled executable, its 1,101-record generic capture, the 168 MHz Cortex-M3 board with 240 external IRQ lines, and three held-out inputs. Each run checked all 16 guest results. Each cache replay started from a fresh copy. The timed runs used the original executable pathname with fixed host addresses. Warm-ups for each treatment and input required evidence of TB restores inside the benchmark window.

| Guest elapsed time, 60 paired blocks | Change (95% interval) |
|---|---:|
| Raw cache vs plain treb-wip | +0.56% [−1.22, +1.93] |
| Native stage with two inlines vs raw | +1.44% [−0.54, +4.46] |
| Full O4 vs raw | −12.94% [−15.52, −10.84] |
| Full O4 vs plain treb-wip | −12.46% [−15.11, −10.36] |
| Full O4 vs the same pipeline without 27 helper-site specializations | −0.56% [−2.96, +1.58] |

To isolate chaining, SCOPT built three custom pipelines from the same inputs. All four caches shared byte-identical native-stage output, the six return-specialization edits, three simplification edits and 27 helper specializations. The custom pipelines omitted the named chaining passes. Each passed publication without a downgrade. Only the full pipeline was used as the O4 treatment.

| Enabled SCOPT passes vs a cache with the named pass omitted | Guest time change, 48 paired blocks (95% interval) |
|---|---:|
| Full vs no static chaining (148 edits) | −7.90% [−9.57, −6.81] |
| Full vs no return chaining (104 edits) | −5.92% [−6.35, −5.51] |
| Full vs neither chaining pass | −12.77% [−13.31, −12.32] |

Both kinds of chaining save time on these inputs. A chain lets execution continue at the next cached TB directly or through a checked target, avoiding a trip back through the ordinary dispatcher when the link applies. The individual percentages use different denominators and include interactions between passes. Warm-up receipts for the two pass comparisons recorded 503–572 in-window restore attempts.

The original raw capture grew from 1,101 to 1,109 TBs on each held-out input. For a second measurement, each input received the cache that its own first replay had populated. All original TB records and bodies matched byte for byte. The second replay appended zero records in all six core/input combinations and still attempted 534–580 in-window restores. Across 36 paired blocks it changed guest time by +2.76% [−1.44, +7.92] against the original raw cache. Filling those eight entries did not recover measurable throughput. The extra warm-up uses held-out data solely to test this explanation.

### Checking which executable loaded the cache

Launching the same QEMU inode through a different hard link produced the expected guest output and a nonzero validated-record count, yet **zero restore attempts**. The loader hashes executable mapping lines from Linux `/proc/self/maps`, including their pathnames. The two names therefore give different cache signatures even with identical file contents, inode and fixed addresses. In ordinary mode QEMU can translate the guest and finish successfully in that situation. Those failed warm-ups were excluded before timing began.

SCOPT's helper and edge training now checks the resolved path for QEMU and its plugin when the capture recorded it. Real edge collection through the captured pathname and a symbolic link to it both produced clean, warm profiles with 1,101 loaded records. The different hard link failed preflight. The complete SCOPT suite passed 2,573 tests with 698 skips. [Collector regression tests](../../scopt/tests/unit/test_helper_pgo_collector.py)

### Why the no-file case is separate

A diagnostic selected the ordinary indirect-lookup helper once at startup when no cache path was supplied. On a jump-cache hit the diagnostic executed 80 host instructions in the helper, versus 85 for the existing path in the same executable. On the mixed-target guest both paths made 2,048 indirect lookups and 68 hash lookups. The change removed 10,376 helper instructions, or 5.07 per lookup. Both sealed activation orders and the flush tests passed. On the real Compute inputs the same-executable change in guest time was −0.38% [−4.40, +3.24] with fixed addresses and +0.12% [−2.24, +2.95] with normal address randomization, each in 48 paired blocks.

A separate production comparison kept a full, private MMIO trace in each launch. The traces were 18.0–18.7 MB per run. The enabled binary with no file took 1.13% longer [+0.39, +1.80] than plain with the traces on disk and 1.37% longer [+0.98, +1.79] with the traces on tmpfs. Moving the output to tmpfs reduced guest time by 0.65% for the enabled binary and 0.89% for plain. Disk output therefore accounts for part of total time. The enabled-versus-plain difference persisted with both destinations.

An independent fixed-address repeat ran each helper in the same diagnostic executable across 48 more pairs. Selecting the no-file helper reduced whole-process CPU time by 0.82% [0.35, 1.29] and changed guest time by −0.64% [−1.33, +0.04]. In the initial fixed-address comparison, replacing the existing bare executable with the diagnostic as a whole increased process CPU time by 2.94% [+0.31, +6.41]. The separate binary comparison includes layout changes. The same-binary experiment isolates the helper choice. These results support leaving the runtime as deployed. [Per-run timings, cache hashes and warm-up restore counts](2026-12-15-scopt-compute-pass-controls.csv)

## Which QEMU does an uncached launch actually run?

Two real Compute runs used the FastDyn build record, with no TOML executable override and no `FASTDYN_QEMU`. Without a cache setting, FastDyn ran `build/qemu-system-arm` (SHA-256 prefix `12a624fa`) and created no cache. With a cache file configured, it ran `build-sc/qemu-system-arm` (`6f3e7cbe`) and produced a generic capture. Explicitly choosing an SC-enabled binary for a no-file run exercises a different path from that first ordinary launch.

An older `scopt run --qemu` campaign accepted a Compute timing sample although its recorded QEMU digest was null. FastDyn selected an executable through a symbolic link whose name contained spaces. SCOPT's log parser stopped at the first space, and its campaign check accepted the missing digest. In quiet mode FastDyn writes its successful launch command to the timing file. SCOPT now reads that evidence as well, resolves names using the child's working directory and PATH, and checks the observed digest for samples and automatic warm captures. In two real paired campaigns, one quiet and one verbose, the generic capture, warm replay and uncached run all identified the expected executable. Regenerating the earlier campaign's report excluded its unverified row. No guest timing from that row enters the comparisons below.

With both a pinned configuration and an explicit QEMU, cached campaigns also check the resolved pathname before running. The Linux cache signature includes the executable's mapping path. A real hard link to the same inode failed cached preflight, while a symbolic link to the original worked. A no-cache-only comparison through the hard link also succeeded. Previously preflight read the entire 94.8 MB executable four extra times to compare the base and no-cache configurations against the requested binary. Comparing resolved paths first leaves the campaign's frozen digest and after-run recheck intact. Across 24 paired preflights on two cores, process CPU fell by **79.25% [79.08, 79.40]**. This saving is in SCOPT setup, outside the guest benchmark. [Preflight CPU times](2026-12-15-scopt-campaign-preflight.csv)

### Does the MMIO log writer cause the no-file slowdown?

I ran 48 four-way blocks on the 168 MHz, 240-IRQ Cortex-M3 Compute configuration. Each block used one held-out input for all four arms. The QEMU process started paused with host address randomization disabled. Before continuing, QMP identified the vCPU and a debugger stack identified the FastDyn MMIO writer. The debugger detached before guest execution. The vCPU stayed on its assigned physical core. Only the writer's affinity changed. Both binaries produced full private MMIO logs on disk. All 192 timed launches returned the 16 expected words. Positive percentages below mean more elapsed time inside the guest benchmark.

| No-file SC-enabled QEMU vs plain treb-wip | First 24 blocks | Independent 24 blocks | All 48 |
|---|---:|---:|---:|
| Writer shares the vCPU core | +3.11% [+1.52, +5.57] | +1.36% [+0.56, +2.15] | +2.23% [+1.29, +3.48] |
| Writer on a separate physical core | −0.24% [−3.48, +2.35] | +2.02% [+1.31, +2.69] | +0.88% [−0.75, +2.25] |

In the second cohort the enabled build still ran slower with the writer on its own core. The estimated change in the relative build cost across all 48 blocks was −1.32% [−3.80, +0.67] when moving the writer. The experiment does not establish writer placement as the cause or justify changing FastDyn's scheduling.

Another 24 blocks used ordinary address randomization, no debugger, and two available physical cores with Linux scheduling every QEMU thread. Four executables ran the same firmware (`0ece0a49`) and FastDyn plugin (`b36c4481`) with no cache file. The executable SHA-256 prefixes were `539f9e17` for main, `12a624fa` for plain treb-wip, `6f3e7cbe` for bare SC-enabled and `a199408c` for the catalog build. Plain treb-wip changed guest time by **−0.47% [−1.13, +0.22]** versus uncached main. Bare SC-enabled QEMU took **2.35% longer [+1.15, +3.68]** than plain treb-wip. The SCOPT-catalog executable took **1.83% longer [+1.01, +2.57]** than plain. Adding SCOPT's catalog changed time by −0.51% [−1.64, +0.41] versus bare SC-enabled QEMU. This isolates the build comparison from the catalog and confirms the first experiment's shared-core result under a second scheduling setup. Intervals resample full blocks within CPU assignment and guest input.

A further 24 blocks applied the same two-core scheduling protocol to the lookup diagnostic. Selecting the generic no-file helper instead of the existing helper in the **same executable** changed guest time by +1.52% [−0.95, +5.61] and whole-process CPU time by −0.77% [−1.66, +0.08]. The existing helper in the diagnostic differed from the bare production executable by less than 0.01% [−0.49, +0.51] in guest time. The production bare build again trailed plain, by 1.41% [+0.78, +1.95]. The diagnostic's five-instruction saving per lookup did not yield a repeatable guest-window recovery. All 96 launches in this comparison passed the guest oracle. [Per-run thread placement and no-file measurements](2026-12-15-no-file-thread-comparisons.csv)

## FreeRTOS replay on Libbench and Kernbench

SCOPT consumed a fresh generic QEMU capture for each workload. Three training inputs supplied the TBs and edge profiles. SCOPT applied O4 offline, including helper-site profiling. Both artifacts published without a downgrade. The firmware was the same FirmBOLT-built ELF in every arm of a workload. These comparisons measure ordinary .sc replay. They used the production SC-enabled catalog executable with trusted input, fixed host addresses, and a Cortex-M3 with 32 external IRQ lines at 25 MHz. Uncached main refused this board's `num-irq` property, so plain uncached treb-wip is the reference for these two workloads. The Compute comparison to main above uses a board configuration that main supports.

| Change in guest-window elapsed time | Libbench, 95% interval | Kernbench, 95% interval |
|---|---:|---:|
| SC-enabled with no file vs plain uncached | −0.18% [−0.66, +0.30] | +2.52% [+0.70, +4.61] |
| Raw generic replay vs plain uncached | +0.83% [+0.34, +1.29] | +1.24% [−0.08, +2.49] |
| Raw generic replay vs SC-enabled with no file | +1.01% [+0.45, +1.55] | −1.25% [−3.12, +0.28] |
| O4 vs its raw input | −34.21% [−34.46, −33.98] | −12.24% [−12.94, −11.52] |
| **O4 vs plain uncached** | **−33.66% [−34.10, −33.27]** | **−11.15% [−12.41, −9.90]** |

Each cell uses 24 complete same-input blocks across two physical cores. All four arms occupied each run position equally for each input and core. Intervals use 20,000 resamples of paired log time ratios within core and input. Measurements start when QEMU emits the guest's semihosted START and end at DONE. Each launch had to exit successfully and return the expected 16 words. The first result word for Libbench was `a3861909`, `3809326a` or `5903198f`, followed by 360,000 work units and 14 zeros. Kernbench returned `81443926`, `01a2234b` or `2d671205`, followed by 90,000 and 14 zeros. The input bank held the little-endian magic `52504254`, seed `00c0ffee`, `c2b2ae35` or `27d4eb2f`, and 12,000 or 30,000 frames respectively. ELF SHA-256 prefixes were `2fff7b48` and `65e4b18a`.

Every replay began with a private cache copy and passed the post-run cache proof. All replays appended zero TBs. For every core, input and cache treatment, a separate warm-up verified actual restores. The process-wide counts were 556–558 attempts on Libbench and 629 on Kernbench. The semihost protocol supplies no in-window restore counter. Six additional public `scopt validate --dynamic` raw/O4 comparisons passed across the two workloads and three held-out inputs.

### Which optimization saved the time?

| Change in guest time, separate 24-block study | Libbench, 95% interval | Kernbench, 95% interval |
|---|---:|---:|
| Native stage vs raw | −0.19% [−0.56, +0.21] | −0.77% [−3.87, +1.90] |
| Pipeline with both chaining passes removed vs native | +1.54% [−0.08, +3.84] | +1.96% [−1.88, +7.17] |
| **Full O4 vs pipeline with both chaining passes removed** | **−34.39% [−36.27, −32.48]** | **−11.20% [−14.04, −8.21]** |

The two pipelines used the same input, edge and helper profiles, and produced the same native-stage output snapshot in each workload. Libbench had zero native inlines, 35 return-chain edits and 55 static-chain edits. Kernbench had one native inline, 70 return-chain edits and 106 static-chain edits. Chaining lets translated code continue at a known or checked successor TB without repeating the general lookup on that transfer. The table measures the effect of enabling the passes in the pipeline, including a downstream interaction. Full O4 specialized 25 helper sites in each workload. Removing chaining left 26 sites in Libbench and 27 in Kernbench. The timing data do not isolate those individual sites. [Per-launch timing, cache hashes and restore counts](2026-12-15-freertos-ordinary-replay.csv)

### The cost of SC support with no file on Kernbench

With the same firmware and no cache file, the SC-enabled catalog executable took 2.76% longer [+1.62, +4.06] than plain in a second 24-block cohort. With the FastDyn plugin removed from both commands it still took 1.81% longer [+1.19, +2.38]. The plugin added 17.84% to plain and 18.94% to the enabled build on this workload. Two further comparisons with the plugin absent measured the bare SC-enabled executable at +2.26% [+1.75, +2.77] and +2.07% [+1.54, +2.56] versus plain. Those runs exercise neither file loading nor recording.

Callgrind counted host instructions on the vCPU thread with the plugin absent. Two shorter runs used the first held-out seed and returned the reference checksum at each length. Increasing work from 384 to 768 records added 77,697,377 instructions on plain QEMU and 78,748,366 on bare SC-enabled QEMU. Of the extra 1,050,989 instructions, 526,121 were exclusive to the translated-code indirect lookup helper, 151,700 to the general TB hash lookup, and 60,610 to deciding whether the dispatch loop needed cache hooks. Both binaries made about 92,600 extra indirect lookups over that work increment. Even when no file is supplied, the SC-capable lookup code has paths for profiling, sealed entries and restore fallback. Counts include compiler-generated code differences. They measure instructions, not cycles.

Two diagnostic executables isolated the timing effect. Each switch changes execution inside one fixed executable, with no plugin or cache file. The first selected a helper with the inactive profile checks removed. It saved 541,831 instructions over the short increment but changed guest time by only +0.04% [−0.34, +0.41] on the full inputs. The second linked a symbol-renamed copy of the production plain `cpu-exec.c` object into the enabled binary. It could select the complete plain indirect lookup (including its hash path), plain execution loop, or both. The switches were selected at startup, and instruction counts confirmed the paths taken.

| Same executable, 24 blocks | Guest elapsed change vs its usual SC-enabled paths |
|---|---:|
| Complete plain indirect lookup | −1.04% [−1.55, −0.58] |
| Plain dispatch loop | +0.14% [−0.19, +0.45] |
| Both plain paths | −0.68% [−1.23, −0.14] |
| Both plain paths, independent 24 blocks | −0.88% [−1.23, −0.55] |

Replacing both paths eliminated 871,064 vCPU instructions over the short increment. Even with its usual SC-enabled paths selected, the diagnostic took 0.97% less time [0.59, 1.33] than the bare production executable. Relinking and wrapping the entry point themselves change timing. The complete lookup accounts for a measurable part of the no-file regression on Kernbench. Neither the extra instruction counts nor this experiment establish the precise cause of the remaining binary-to-binary difference. The duplicate dispatch object was an experimental control. Production QEMU and FastDyn are unchanged by this study. [Per-thread instruction and call counts](2026-12-15-kernbench-no-file-instructions.csv)

### SCOPT's result check

The six original training runs contained distinct semihosted guest results in stdout. SCOPT's normalized guest transcript kept the CPU type and frontend exit messages and omitted START, DONE and the result word line. The full normalized output used by the dynamic audit already retained them. Separately, a report could flag an output mismatch while still counting its timing in the speedup. SCOPT now keeps the markers and all 128 hex digits in its guest transcript. Report comparisons exclude blocks where the compared runs or their measured reference disagree on guest output. Unpaired comparisons exclude the affected input. Raw measurements and mismatch details remain inspectable. Older campaign summaries still contain the guest transcript that was originally recorded.

A public four-run Libbench campaign placed the benchmark end after the result was emitted. Both pairs passed. As a negative control, swapping the two candidate input labels in a copy of the campaign produced two reported output mismatches and zero timing pairs for benchmark, wall and CPU time. The real throughput measurements above independently required the exact expected output on every single launch. [SCOPT report regression tests](../../scopt/tests/unit/test_wp13_report.py)

### Isolating the no-file lookup cost

With no file supplied, translated code still calls the indirect TB lookup helper. On Kernbench, changing the helper and its TB hash lookup to the ordinary implementation in the **same SC-enabled diagnostic executable** shortened the guest window by 1.90% [1.35, 2.46] with the plugin and by 1.89% [1.56, 2.22] without it. The comparable Libbench result with the plugin was +0.31% [−0.24, +0.85]. The production bare SC build took 3.56% longer [2.70, 4.49] than plain on Kernbench with the plugin, and 2.15% longer [1.87, 2.44] without it. Together with the instruction counts above, this identifies the cache-aware lookup as a cause on Kernbench. The size of the remaining cost depends on the build and workload.

We also measured the cost of two possible loader changes on actual replay. Every comparison below used 24 paired blocks, two physical cores and three held-out inputs. Each cached arm used a capture from its own executable. Every launch checked the exact firmware result and the post-run cache state. Warm-up launches also proved restores. Intervals are 95% bootstrap intervals resampled within core and input.

| Change in guest-window time | Libbench | Kernbench |
|---|---:|---:|
| Smaller lookup change, raw replay vs production bare raw replay | +1.11% [+0.41, +1.82] | −0.08% [−0.64, +0.60] |
| Shared lookup change, O4 vs separately relinked O4 control | +0.72% [+0.16, +1.25] | +1.95% [−0.01, +4.06] |
| Deployed production O4 vs plain uncached in the same O4 study | −34.10% [−34.45, −33.74] | −11.08% [−12.28, −9.73] |

The executable SHA-256 prefixes were `942edfc9` for the same-binary lookup switch, `ea8dacc5` for the smaller change, `b2687d10` for the shared-lookup catalog executable and `38a0ed49` for its relinked control. The separately relinked O4 control itself took 1.39% longer [+0.82, +2.04] than the deployed executable on Libbench. Cross-binary results include host code layout, cache capture and offline compilation effects. The same-binary no-file switch isolates lookup selection. Both proposed QEMU changes increased measured replay time on Libbench and stayed experimental. [Per-launch measurements](2026-12-15-loader-lookup-controls.csv)

### Two fixes outside QEMU

* **Cached launch identity.** A PATH-only QEMU name used to launch successfully while the manifest marked the executable missing. SCOPT could also hash a namesake in its own working directory. A real capture produced 556 TBs and then failed preparation for this reason. FastDyn now records and launches the resolved executable on cached runs. SCOPT reads older oracles using the capture's executable mapping and recorded device/inode, or the recorded search path when available. The original capture and the new one produced byte-identical runtime identities. An ambiguous legacy name without supporting evidence failed explicitly.
* **Elder model reads.** Elder used to depend on two SCOPT symbols even when linked standalone, and ordinary reads tested a global SCOPT flag. Six standalone tests failed at link time. The default callback now dispatches directly to the model. FastDyn installs the optional callback when SCOPT binds a replacement. Model optimization stays in SCOPT. In the public MMIO integration test, 1,000,011 reads used the installed replacements in the echo case. Activating a late observer sent all 1,000,011 reads back through the model and preserved the observer counts. Both device-model build configurations linked. All 368 FastDyn unit tests passed. The SCOPT suite passed 2,585 tests with 698 skips.

In a standalone two-device Elder test, Callgrind counted 795,682 instructions in the old read path and 625,529 in the revised path across a harness with 10,000 repeated reads. A separate 16-block run on one physical core alternated the same two device addresses for eight million reads per arm and verified the sum. The revised path used 5.16% less elapsed time [3.76, 6.62]. This measures the Elder callback on those device models. The FreeRTOS configurations below have no Elder devices.

### Replay after the fixes

The rebuilt plugin (SHA-256 prefix `bc0c1cc8`) was present in all four arms. Plain treb-wip used executable `12a624fa`. The no-file, raw and O4 arms shared the deployed SC-enabled executable `a199408c`. Each workload used a new capture and a new offline O4 artifact. All six public dynamic validations passed and each of the twelve raw/O4 runs returned its input's independently expected 128-digit result. All three raw training inputs were separate from the three held-out timing inputs.

| Guest elapsed change, 24 paired blocks | Libbench | Kernbench |
|---|---:|---:|
| SC-enabled, no file vs plain uncached | −0.35% [−0.94, +0.29] | +2.28% [+1.53, +3.05] |
| Raw replay vs plain uncached | +2.16% [+1.55, +2.79] | +2.11% [+1.53, +2.68] |
| O4 vs its raw input | −34.50% [−34.72, −34.25] | −12.87% [−13.44, −12.28] |
| O4 vs plain uncached | −33.08% [−33.47, −32.68] | −11.04% [−11.84, −10.29] |

All 192 timed launches returned the expected result. Each cached arm used a fresh cache copy and appended zero TBs. Separate warm-ups recorded 556–558 restore attempts on Libbench and 629 on Kernbench. Positive percentages mean longer guest time. The raw-cache regressions have a different comparison baseline from the no-file lookup experiment. These particular measurements use ordinary replay. [Per-launch timings and cache hashes, study `final`](2026-12-15-loader-lookup-controls.csv)

### Why ordinary raw replay lost time on Libbench

The first input in a capture influences where QEMU places the host code for each TB. Replay reuses those addresses. In the original three-input Libbench cache, 12 of 570 TBs had zero entries in a separate exact profile of those three training inputs. Capturing the same three inputs in either cyclically rotated order yielded 558 TBs, a subset of the original 570. Each training input returned the same result word in all three orders. The shared TBs had identical guest hashes, instruction counts, host code lengths and jump-reset offsets. In the second capture order 287 of those 558 TBs had different host code offsets. This is an input- and run-dependent layout, so the record count alone cannot predict throughput.

An SCOPT-only control isolated placement. Starting from the original 570-TB cache, the existing `activation-layout` linker put the shared TBs at the second capture's offsets and the 12 remaining TBs at the end. The linker moved 299 TBs, retained every record, and had zero rollbacks. Replay of this artifact took **1.70% less guest time [1.03, 2.30]** than replay of its original raw input. Against the second capture it took +0.36% [−0.19, +0.96]. Against the same SC-enabled executable with no file it took +0.43% [−0.22, +1.13], versus +2.17% [+1.75, +2.59] for the original raw cache. This identifies native TB placement, including its effects on host addresses and native branch encodings, as a cause of the Libbench regression. The experiment does not distinguish host instruction-cache effects from branch prediction.

Three other controls used independent process launches and the same deployed SC-enabled QEMU and FastDyn plugin.

| Guest-window comparison, 24 paired blocks per workload | Libbench | Kernbench |
|---|---:|---:|
| Cold record vs no-cache-file execution | +0.76% [+0.23, +1.31] | +0.73% [−0.04, +1.37] |
| Restore a cache recorded on that exact input vs cold record | −0.29% [−0.90, +0.28] | −0.25% [−0.72, +0.18] |
| Restore the original three-training-input cache vs that exact-input cache | +1.98% [+1.47, +2.46] | −0.08% [−0.87, +0.88] |
| SCOPT-certified callback omission vs the identical raw cache without hints | −0.18% [−0.60, +0.31] | +0.24% [−1.10, +1.69] |

The exact-input captures serve only as experimental controls. The SCOPT layout, hints and O4 artifacts used training inputs only. An untimed debugger read QEMU's existing process-wide counters at the actual semihosted START and DONE writes. Libbench restored 539, 541 and 541 TBs inside the three guest windows. Kernbench restored 610 in each. The cold recorder generated the same counts inside those windows. With hints, Libbench ran just one restore callback inside each window and Kernbench ran zero. The number of TBs restored was identical with and without hints. Callback replay had no detectable elapsed-time effect at this precision. The marker probes ran separately from all timing trials.

SCOPT's `restore-hints package` previously rejected these frozen FastDyn launches as unsupported. Its offline proof now accepts an explicit QEMU path, disabled display and serial, and matching clock/IRQ settings in the capture configuration and manifest. The packaging step still checks the QEMU and plugin digests and re-imports the original capture. It certified 569/570 Libbench TBs and 629/629 Kernbench TBs. The runtime retained its per-TB veto. Public dynamic validation passed on all six held-out cases.

### Applying the existing SCOPT layout pass

Starting from the original generic capture and its exact training profile, `b2-layout` partitions TBs by hotness, clusters hot TBs using measured edges and reorders the other TBs. QEMU produced the same raw input for this comparison and for O4. B2 published all 570 Libbench TBs and 629 Kernbench TBs with zero linker rollbacks. To reproduce the offline step with a prepared snapshot and merged profile:

```sh
scopt optimize "$snapshot" --pipeline b2-layout --profile "$profile" --store "$store"
```

The table below compares ordinary replay to plain uncached treb-wip with the rebuilt FastDyn plugin in every arm. Each cell uses 24 timed, same-input blocks across two physical cores. Positive values mean longer guest time. The three held-out inputs differ from the three training inputs. Each timed launch had to return its exact 128-digit result. Separate warm-ups confirmed actual restores and every cached trial appended zero TBs.

| Change in guest elapsed time | Libbench, 95% interval | Kernbench, 95% interval |
|---|---:|---:|
| Raw replay vs plain uncached | +3.12% [+2.23, +3.99] | +3.67% [+0.35, +7.29] |
| SCOPT B2 layout vs its raw input | −4.36% [−4.89, −3.82] | −4.94% [−7.66, −2.32] |
| SCOPT B2 layout vs plain uncached | −1.37% [−2.32, −0.36] | −1.45% [−4.27, +1.40] |
| SCOPT O4 vs plain uncached | −32.95% [−33.44, −32.46] | −10.30% [−13.03, −7.25] |

The capture-order experiment also rebuilt and validated O4 independently on the second training order. Its time relative to the original O4 was inconclusive on both workloads. A layout improvement measured on raw input does not establish that the same change helps after chaining and specialization.

| Measured identity (SHA-256 prefix) | Libbench | Kernbench |
|---|---|---|
| Raw cache file | `3654a352a4a6221b` | `2d78afece5c34446` |
| B2 artifact | `9935bf6bdfe93c3d` | `17fe1a567f4dc4f2` |
| O4 artifact | `9ae22dad54ff2683` | `4a41dbcdd49084fa` |
| Placement-control artifact | `84721be919fadc72` | `8a3e2cbc245a2233` |

An independent 24-block Kernbench rerun on two other cores measured B2 vs raw at −1.31% [−3.44, +1.54], B2 vs plain uncached at −0.23% [−2.92, +3.23] and O4 vs plain at −9.97% [−12.58, −6.53]. The no-file lookup cost discussed above remains a separate regression.

The CSV includes all timed blocks and the three preceding restore probes per core. The `bench` series used cold recording and same-input controls. The `order` series varied capture order and callback hints. The `placement` series relocated the original inventory. The `net` and `repeat` series compare the deployable outputs to plain uncached. In the exploratory `train` and `holdout` series, `profiled` moved only zero-visit TBs to the end while preserving the other TBs’ relative order. That narrower change alone gave no conclusive reduction on held-out Libbench. All intervals use 20,000 paired bootstrap resamples within CPU and input. [Per-launch measurements](2026-12-15-raw-layout-controls.csv)

### A sealed instruction deadline was adding work to ordinary jump-cache refills

The sealed loader may return a one-instruction TB when the guest PC also has a longer TB and the remaining instruction budget is too small for it. The previous dispatcher checked whether a cache was configured on every successful jump-cache refill. That check helped prevent the short TB from occupying the ordinary slot. It also ran in the SC-enabled executable with no cache file.

The new dispatcher sends the one-shot budget request directly to the existing TB table lookup and skips jump-cache publication for that execution. The ordinary refill can return to QEMU's usual null check. This changes two executable lines in QEMU. The SC-disabled build produced byte-identical machine code for the entire affected compilation unit. FastDyn runtime code is unchanged. The sealed index and its per-context selection are unchanged. [QEMU change](https://github.com/boardrunner2049/qemu/commit/7c36bd8a9af2c693347136d9dbf1dfc2eac4b19c)

On Kernbench, increasing work from 384 to 768 records added 92,603 indirect lookups on the previous bare executable. The cache-configured test executed 10,667 times in those additional lookups. The host instruction that compared the TB flags after that test never executed in either no-file run. The previous helper executed 8,020,593 additional host instructions, the revised helper 7,792,636 and the SC-disabled helper 7,493,944. These are exclusive Callgrind counts on the vCPU with the plugin absent. The 227,957-instruction reduction includes changes in compiler-generated code around the refill. The two instructions implementing the cache-configured test alone cannot account for it.

| Guest elapsed time, new catalog build vs previous catalog build | Libbench | Kernbench |
|---|---:|---:|
| SC enabled, no file | +0.14% [−0.90, +0.99] | −1.97% [−2.84, −1.13] |
| Ordinary raw replay | −3.06% [−4.22, −1.77] | −0.03% [−1.29, +1.50] |
| Ordinary SCOPT O4 replay | −0.10% [−0.80, +0.59] | +0.92% [−0.17, +2.18] |
| Ordinary SCOPT O4 replay, independent repeat | −0.30% [−0.82, +0.26] | −0.48% [−0.97, −0.06] |
| **New O4 vs plain uncached treb-wip**, repeat | **−33.27% [−33.58, −32.97]** | **−11.24% [−12.33, −9.62]** |

Each row used 24 balanced timed blocks per workload on two cores, three held-out inputs and the same rebuilt FastDyn plugin. The raw and O4 caches were independently recorded or built for each executable. Each Libbench capture had 570 TBs and each Kernbench capture had 629. Capture layout can affect this comparison. SCOPT specialized 25 sites offline in each O4 artifact. All timed guest outputs matched the expected result for that input and every replay appended zero TBs. The CSV includes restore probes in blocks −2 through 0. The Kernbench repeat was restarted after a concurrent build made its plain-control executable briefly unavailable. The paired comparisons use the complete restarted runs. [Per-launch measurements](2026-12-15-sealed-deadline-refill.csv)

**Compute still has a no-file regression.** On the 168 MHz, 240-IRQ board with host address randomization and full MMIO logging, the new catalog build took **1.18% longer [+0.64, +1.67]** in the guest window and **1.31% more process CPU [+0.77, +1.81]** than plain uncached treb-wip. Against the previous catalog build, guest time changed by −0.28% [−0.72, +0.13] and process CPU by −0.52% [−0.99, −0.09]. These 24 blocks recorded all 16 expected words, trace sizes, IRQs and SysTicks. The experiments establish a refill cost on Kernbench. They leave part of the Compute difference unexplained.

The sealed fixture verified the seven-instruction and one-instruction forms at a shared PC, repeated lookups in both orders, host-PC recovery, flush and invalidation. A separate debugger run set a two-instruction budget before the first lookup in a SysTick guest. The real execution loop selected one deadline singleton and produced the uncached result `00822502`. Five additional timer-shift comparisons matched their uncached results.

### Qualifying sealed O4 produced from a generic capture

The FreeRTOS stage benchmark required a capture-time helper flag and region activations even for O4 that SCOPT had compiled into public TBs. It also requested a fixed 32 MiB TCG buffer. A fresh public O4 capture used a 2 GiB buffer. QEMU rejected its first benchmark replay with `code_size`. The benchmark now reads the buffer geometry from the cache and uses it for the corresponding control. It checks the compiler's specialization receipt separately from the capture mode. For a public cache without an extension ID, it verifies the published manifest and checks public TB restores. Historical captures can retain their recorded helper mode.

A fresh sealed Libbench capture contained 13,378 public TBs. SCOPT specialized 371 sites offline with capture-time specialization disabled. All three final inputs returned their expected words in sealed execution, activated the expected extension 82 times each and appended zero TBs. The same three inputs exercised the public-only admission path on the generic sealed capture with 521, 533 and 533 restore attempts and zero appends. A historical six-stage warm cache also provided a negative control. The archived runtime rejected its signature in both the previous and revised benchmark, and both excluded that replay.

### Recovering guest state from a cache with private regions

When QEMU has to restart a guest instruction, it uses the host code address to find the TB and then reads its guest-state recovery data. For an SC7 cache with safe regions, the second step walked the entire private member directory for each public TB. A trusted cache could walk every region after a membership miss. Costs therefore grew with the number of unrelated private regions, even when the firmware executed only public TBs.

The SC loader now uses its existing address-sorted member index for recovery. Its format validator checks that regions are disjoint and that descriptor order follows code order within each region. The loader rejects a descriptor outside the private interval in constant time. An address inside the interval takes a binary search. Safe member recovery uses the stable descriptor address across invalidation. The trusted loader preserves its recovery error for an entry or an activated shadow. Sealed dispatch still selects the TB by guest PC and execution context through its flat map. The production change is confined to the QEMU cache loader. [Loader and regression test](https://github.com/boardrunner2049/qemu/commit/5e55532b1bb4dbc22f206e5c240d13d25a697be9)

| 30,000 descriptor queries, 1,024 two-member regions | Previous thread CPU | Indexed thread CPU |
|---|---:|---:|
| Public TB, safe directory | 32.03 ms | 0.059 ms |
| Last directory member, safe | 32.06 ms | 0.287 ms |
| First directory member, safe | 0.074 ms | 0.440 ms |
| Public TB, trusted shared descriptors | 21.56 ms | 0.070 ms |
| Public TB, trusted individual descriptors | 20.50 ms | 0.070 ms |

These are batched timings on the catalog executables. The original scan cost less for an immediate hit. All queries checked the returned pointer. The sealed fixture exercised two regions in reverse physical order, normal and one-instruction lookups, both lookup orders and a flush. Separate debugger checks covered addresses between descriptors and trusted recovery failures before and after activation.

End-to-end Compute used the real firmware with one or 1,024 safe regions built from two unexecuted exception handlers. Both cache sizes preserved each executable’s public code and the same 1,067 public records. Warm probes restored 1,056 TBs on input 1 and reported zero private activations. With 1,024 regions the new executable changed guest time by −3.17% [−9.34, +3.54] versus the previous loader. With one region the change was −0.17% [−3.24, +3.15]. The whole-firmware gain is inconclusive. Every admitted run matched all 16 expected words and appended zero TBs. During collection on core 1, an occasional additional TB caused a record-count check to fail. Incomplete blocks were excluded and rerun in full.

### The remaining no-file and raw replay costs

A no-file Compute trace on input 1 executed 16.306 billion host instructions on the vCPU between the guest start and end markers, compared with 16.226 billion in the SC-disabled executable. In the SC-enabled catalog build, 18,394,602 indirect TB lookups accounted for 56.47 million additional exclusive host instructions versus plain. The TB hash lookup accounted for another 8.76 million. The test that selects the cache-aware execution loop ran 146,059 times and added 3.21 million. The generic record hook was called 510 times with no file open. The SC7 directory was absent throughout.

On the same input, the SC-enabled bare executable also did more comparisons while finding TBs by host address. That difference reversed on input 3. Across native launches of the identical executable, the lookup depth at a frequent guest address varied from four to ten. Lookup counts and tree shape do not directly measure native CPU time.

Saving the execution-loop decision at startup changed guest time by −0.01% [−0.98, +0.94] on a fixed diagnostic binary and increased whole-process CPU by 0.58% [+0.10, +1.04]. That experiment stayed out of the production code. In 24 paired blocks, the deployed SC7 loader changed no-file Compute guest time by −0.03% [−0.96, +1.01] versus its predecessor. Versus plain uncached treb-wip, guest time changed by +0.20% [−2.15, +2.17] and whole-process CPU by **+0.77% [+0.35, +1.20]**. The instruction counts locate extra dispatch work. They do not establish that a single check accounts for the residual CPU time.

| Guest time after the loader change | Libbench | Kernbench |
|---|---:|---:|
| Fresh raw capture vs previous executable’s raw capture | +3.29% [+2.34, +4.18] | −1.68% [−3.56, −0.05] |
| Fresh raw vs same executable with no file | +1.10% [+0.54, +1.66] | −0.82% [−3.07, +1.18] |
| SCOPT O4 vs previous executable’s O4 | −0.42% [−0.93, +0.13] | −0.31% [−2.02, +1.74] |
| **SCOPT O4 vs plain uncached treb-wip** | **−33.30% [−33.67, −32.93]** | **−13.53% [−15.92, −11.12]** |

The raw Libbench regression repeated at +2.96% [+2.17, +3.72] in an independent cohort. Its capture contained 558 TBs. The previous capture contained those 558 and 12 additional TBs. All common TBs had the same native size. SCOPT relocated 286 of the 558 to match their offsets in the old capture, keeping the executable, guest instructions, public TB inventory and helper implementation fixed. This reduced time by **3.12% [0.63, 5.82]** versus the new raw capture. In the reverse experiment SCOPT moved 298 TBs in the old capture, retaining the 12 extra records at the tail. The change was +2.65% [−3.33, +8.76]. The forward control identifies placement as a contributor. The cross-executable raw comparisons also include recapture and relinking. The raw and ordinary O4 measurements in this table exercised public TBs. Both new O4 artifacts specialized 25 sites offline and published without a downgrade.

SCOPT’s existing `b2-layout` pipeline also took the new raw capture and its own training profile without access to the old addresses. It placed all 558 TBs with zero linker rollbacks. On held-out inputs the result took 1.46% less time than its raw input [0.10, 2.79], changed time by +0.16% [−0.57, +0.90] versus the old raw capture, and took 1.78% less time than the new no-file executable [0.58, 2.95]. An initial run on one core encountered a fixed-address mapping failure before guest startup. The reported cohort uses the completed rerun. Replays checked the guest result and required zero appends.

A separate no-file Compute cohort included the archived uncached main executable on the same default board. Plain treb-wip versus main changed guest time by +0.25% [−4.35, +5.59] and process CPU by +0.27% [−4.15, +5.36]. The SC-enabled catalog executable versus main changed guest time by +1.53% [−3.18, +6.40]. These intervals are too wide to establish parity with main to within one percent.

Each end-to-end comparison uses 24 paired blocks on two cores or core pairs and three held-out inputs. The 95% intervals use 20,000 paired bootstrap resamples within core and input. The no-file Compute runs use ordinary host address randomization. The FreeRTOS comparisons and the Compute directory-size experiment use fixed host addresses. [Per-launch measurements](2026-12-15-sc7-recovery-and-placement.csv)

### Fixed-address replay could fail before the firmware started

On the previous loader, one of 5,600 pinned Libbench startup trials failed under ordinary scheduling. The system-call trace showed QEMU allocating a 1,052,672-byte monitor coroutine stack at `0x7fffefeff000` while the RCU worker’s first glibc allocation temporarily occupied the usual stack location. The loader then requested its recorded 2 GiB arena at `0x7fff70000000`. Linux returned `EEXIST` because that arena now overlapped the stack. On a successful launch the stack landed above the arena. This failure preceded the first guest instruction.

Linux SC builds already support an explicit `QEMU_SC_STABLE_PLUGIN_LAYOUT=1` setting. QEMU now waits for the worker before allocating monitor stacks. A daemon child also waits for its replacement worker after the fork. The recorded addresses and generic TB code stay the same. In the SC-disabled build the affected object’s disassembly differed only in a source-line immediate used by an existing cold assertion. FastDyn preserves the explicitly enabled setting when compiling a cached launch, so both `run.sh` and SCOPT’s ordinary replay binding can recover it from the bundle. [QEMU startup change](https://github.com/boardrunner2049/qemu/commit/ecf7f1703871836ef246a77658852395d3ab836f)

| Startup check at the recorded address | Successful starts |
|---|---:|
| Previous executable, stable setting, ordinary scheduling | 5,599 / 5,600 |
| Updated executable, stable setting, ordinary scheduling | 5,600 / 5,600 |
| Previous executable, stable setting, forced worker delay | 0 / 50 |
| Updated executable, setting unset, same forced delay | 0 / 50 |
| Updated executable, stable setting, same forced delay | 50 / 50 |
| Updated executable, stable setting, daemon fork and QMP handshake | 8 / 8 |

The delay used Linux strace with `-f -e trace=mmap,munmap -e inject=munmap:delay_enter=30ms:when=2`. A separate end-to-end check started compiled launches with the capture shell’s SC variables removed. All three raw and three O4 runs with the saved setting restored 556–558 TBs, matched the full guest result and appended zero records. All six runs compiled without the setting hit the forced collision. A no-file bundle compiled with the setting in the parent environment omitted it. The arena address remains a replay requirement. Raising the stack limit from the capture host’s 8 MiB to 64 MiB created a persistent conflict on this host in eight of eight attempts, including with synchronization enabled.

An alternative capture policy that moved the arena to 1 TiB avoided that conflict but changed throughput. Two captures made by the same diagnostic executable contained the same 558 Libbench records in order, with every native TB body byte-identical. At the lower address guest time increased 3.86% [+0.27, +8.03]. In an independent repeat it changed by −1.31% [−4.94, +2.34]. Only the startup-order fix shipped.

### Throughput after the startup change

Positive percentages mean more time. Each FreeRTOS row uses 24 paired blocks across two cores and three held-out inputs. The 95% intervals resample paired blocks within core and input. Warm runs checked the full firmware result and required zero appends. Restore probes are separate from timed runs.

| Guest time | Libbench | Kernbench |
|---|---:|---:|
| Updated raw vs same executable with no file | +0.42% [−7.12, +8.58] | **+1.18% [+0.12, +2.36]** |
| Updated SCOPT O4 vs its raw input | **−33.91% [−36.05, −31.35]** | **−13.37% [−18.20, −8.47]** |
| Updated O4 vs previous executable’s O4 | +3.92% [−2.17, +11.91] | +3.84% [−3.45, +12.11] |
| Updated raw vs previous executable’s raw, O4 comparison cohort | +1.24% [−5.89, +8.92] | +4.94% [+0.80, +10.66] |
| Updated raw vs previous executable’s raw, no-file comparison cohort | −3.22% [−10.61, +4.08] | −0.35% [−3.32, +1.55] |

The cross-executable raw comparisons involve a relink and fresh captures. Their different results leave the Kernbench cross-version effect unresolved. In a separate same-executable comparison using the same cache, enabling the startup setting changed raw guest time by −0.59% [−5.92, +5.32] on Libbench and −1.26% [−4.89, +2.59] on Kernbench. For O4 those values were −8.19% [−14.70, −2.16] and +1.26% [−4.44, +7.97].

| No-file Compute, updated SC-enabled executable | Guest elapsed | Whole-process CPU |
|---|---:|---:|
| vs SC-disabled treb-wip, setting unset | −0.02% [−0.70, +0.65] | **+1.31% [+0.75, +1.88]** |
| vs archived uncached main, setting unset | −1.42% [−4.79, +0.92] | −0.82% [−4.15, +1.42] |
| vs SC-disabled treb-wip, setting enabled | +0.04% [−1.86, +1.87] | −1.08% [−2.43, +0.16] |
| vs archived uncached main, setting enabled | +1.10% [−0.98, +3.47] | +0.38% [−0.28, +1.00] |

The two Compute cohorts used independent launch blocks. The setting-unset comparison still shows a CPU cost against SC-disabled treb-wip. In a release build, indirect dispatch materializes a caller address used by the hit handler only in a debug build. Omitting it in a diagnostic reduced exclusive host instructions in the lookup helper by 19.60 million over approximately 18.39 million calls on Compute input 1. Six sampled cache hits saved 0.16–0.33 ns per call. In a full-workload same-executable switch test, omitting the argument changed guest time by +1.41% [−1.19, +4.36] and process CPU by +1.20% [−1.30, +4.05]. That experiment did not establish an end-to-end fix and the dispatch code was left alone.

The data file includes probe rows with nonpositive block numbers. In `earlyraw`, `direct` denotes the updated no-file executable, `base` its predecessor, and `direct-raw` and `raw` their respective warm captures. In the no-file cohorts `plain` is the SC-disabled build, `main` is archived main, and `new` and `old` are the corresponding SC-enabled builds. In `switch`, the two `saved` arms omit the debug argument. [Per-launch measurements](2026-12-15-sc-startup-placement.csv)

### SCOPT training from a capture shell

On the published Kernbench snapshot, `scopt optimize -O4 --pgo-launch …` failed when the shell still had `QEMU_SC_CAPTURE` pointing at an existing capture. The helper training process inherited the path and tried to create that file again. In a separate reproduction, `scopt profile run` inherited `QEMU_SCOPT_SEALED_THUMB_IT=1` and exited before recording a single dispatch. These failures happened before SCOPT could finish training.

The helper collector now removes capture and sealed-coverage producer settings from both the shell and the compiled launch. The training call selects its own trust setting. SCOPT’s general launcher passes inherited sealed-coverage settings through to an explicit capture and removes them from replay. The explicit stable-layout setting still reaches QEMU. This change is confined to SCOPT.

* Repeating the failed O4 command with the original capture setting still in the shell published without a downgrade. Its cache and the clean reference had the same complete logical SHA-256, `16fc9192109c572e750fc8f0b38d3c9ec0913d4210a82a82bb060b35aba9c452`. All three held-out firmware outputs matched, with 629 restore attempts per input and zero appends. The pre-existing capture file remained untouched.
* Repeating the failed edge collection on training input 1 produced a clean profile with 34,598,542 dispatches, consistent edge flow and zero appends. The source snapshot’s 640 watched files passed the isolation check.
* A separate explicit cold capture with a sealed range still wrote its coverage trace. The trace contained the requested halfword at `0x113fc` and its one-instruction TB. QEMU produced a 589-record cache.

The host-inline fixture also pointed to an older QEMU submodule and tried to reimport capture files that compiler-only artifacts no longer ship. With the current runtime, the original reimport recovered metadata for zero of the three TBs. The fixture now uses the recorded runtime gitlink and the existing offline auditor to obtain the derived captures in their binding order. Qualification using the existing SC-enabled QEMU and FastDyn plugin recovered all three bindings, reproduced the snapshot ID, and passed both held-out comparisons with zero appends on either arm.

### How much no-file CPU time occurs at startup?

In 128 paired, randomly ordered no-file starts on two cores, the firmware was loaded and paused before its first instruction. Each launch completed a QMP handshake, reported `prelaunch` and exited cleanly. The SC-enabled catalog build changed total process CPU relative to the SC-disabled build by **−0.71% [−1.43, +0.02]**. Median CPU time was 15.98 ms enabled and 15.95 ms disabled. This check includes process teardown. It does not measure guest throughput.

A separate probe sampled process and vCPU clocks at Compute’s actual start and end callbacks. All 96 measured runs matched the 16-word guest oracle, across four binaries, three held-out inputs and two core pairs with normal address randomization. The paired differences below compare the catalog build to the SC-disabled executable. Positive values mean additional process CPU. Intervals use 20,000 paired bootstrap resamples within core pair and input.

| Portion of the no-file run | Mean paired CPU difference, ms | 95% interval, ms |
|---|---:|---:|
| Before the first firmware marker | +1.01 | −0.43 to +2.42 |
| Between the two firmware markers, all threads | +65.92 | −57.16 to +193.64 |
| Between the markers, vCPU thread only | +62.37 | −50.36 to +179.63 |
| After the end marker, through process exit | +0.26 | −1.14 to +1.63 |

The between-marker intervals are too wide to resolve the earlier 1.31% no-file CPU difference. The SC-enabled executable does have about 30 MiB of static virtual storage for exact edge profiling. Reading the Linux page residency for every full page within the five large tables found **0 of 7,163 pages resident** in eight prelaunch samples and at both firmware markers on all three held-out inputs. This rules out paging in those tables as the cause in these runs. The remaining no-file CPU regression stays open. [Per-launch CPU and page measurements](2026-12-15-nofile-startup-and-window.csv)

### Does raw Kernbench pay a fixed replay penalty?

All six arms used the same executable, firmware, plugin and three held-out inputs. A paused QEMU probe confirmed that an ordinary no-file launch selected multi-threaded TCG with about 1 GiB usable code space. A cache launch selected single-threaded TCG and about 2 GiB. The matched no-file control explicitly selected the cache's thread mode and buffer size. All launches used one emulated CPU and fixed host addresses. The 36 paired timed blocks ran on two physical cores. All results matched the firmware oracle, and every replay appended zero TBs. Each separate restore probe recorded 629 attempts.

| Kernbench comparison | Guest elapsed change (95% interval) | Process CPU change (95% interval) |
|---|---:|---:|
| No file, single vs default thread mode | −0.07% [−0.85, +0.77] | −0.28% [−0.89, +0.41] |
| No file, 2 GiB vs 1 GiB, single thread | +0.07% [−0.82, +0.91] | +0.22% [−0.59, +0.96] |
| Raw cache from three training inputs vs matched no-file | +0.57% [−0.08, +1.35] | +0.30% [−0.24, +0.98] |
| Raw cache recorded on the exact test input vs training cache | −0.15% [−0.59, +0.30] | −0.13% [−0.52, +0.27] |
| SCOPT O4 vs default no-file | **−12.24% [−12.66, −11.80]** | **−12.07% [−12.44, −11.71]** |

Every raw cache had the same 629 guest PC/context keys, guest hashes, native code sizes and arena base. Recording the three test inputs individually changed the offsets of 205, 143 and 154 TBs respectively. This diagnostic found little timing benefit from recording the exact input. The raw-cache interval still permits the earlier +1.18% guest-time observation.

SCOPT's existing `b2-layout` pass used the training profile to relocate 629 TBs with zero rollbacks. Across 96 more paired blocks on four physical cores, placement alone reduced guest time **4.95% [2.80, 7.21]** against raw replay. The two independent core pairs measured reductions of 6.16% and 3.73%. Full O4 reduced guest time a further **10.12% [8.26, 12.07]** against B2. These experiments distinguish the raw cache's capture order from the placement SCOPT can choose offline. The CSV includes launch order, oracle-qualified timings, restore probes (blocks ≤0) and append counts. Intervals throughout these comparisons use 20,000 bootstrap resamples of paired blocks within core and input. [Replay measurements](2026-12-15-scopt-controlled-replay.csv)

### Uncached Compute with verified host addresses

The measurement shell had inherited Linux's `ADDR_NO_RANDOMIZE` personality flag. Omitting a `setarch -R` wrapper alone could therefore leave a no-file launch at fixed addresses. This cohort explicitly set or cleared the flag and checked the executable's base through the child's process mappings. Each address policy used 36 timed blocks across two core pairs and three held-out inputs on the default board. All 108 timed randomized launches had distinct executable bases. All 108 fixed launches had the same base. Each process produced the expected 16 guest words.

| Uncached Compute comparison | Guest elapsed change (95% interval) | Process CPU change (95% interval) |
|---|---:|---:|
| SC-enabled catalog vs SC-disabled treb-wip, randomized | +0.53% [−1.22, +2.31] | **+0.99% [+0.02, +1.87]** |
| SC-enabled catalog vs archived main, randomized | +1.37% [−0.23, +3.08] | **+0.87% [+0.27, +1.50]** |
| SC-disabled treb-wip vs archived main, randomized | +0.83% [−1.11, +2.98] | −0.12% [−0.93, +0.79] |
| SC-enabled catalog vs SC-disabled treb-wip, fixed | +1.67% [−1.63, +4.46] | −0.74% [−3.22, +0.73] |

A separate vCPU sampler recorded the host instruction pointer between the firmware markers at approximately one sample per millisecond of thread CPU. Under verified randomization, the Cortex-M interrupt controller's `nvic_recompute_state` averaged 57.39 samples per run for the SC-disabled build. The catalog build added **7.47 samples [+4.44, +10.44]** there. The fixed-address repeat added 7.94 [+4.56, +11.39]. Both builds run the same interrupt-priority scan. Earlier same-code placement experiments showed that its position in the host executable affects its speed. In the randomized run, the combined indirect TB and hash lookups added 2.86 samples [−2.00, +7.94], and the FastDyn plugin added 0.08 [−0.83, +1.00]. These local measurements explain part of the CPU difference. The whole-process result uses launches with the sampler absent. [No-file timings, mapped addresses and vCPU samples](2026-12-15-compute-verified-addresses.csv)

### Offline cache audit cost

SCOPT's structural audit restarted the sorted list of covered ranges at each allocated extent in a sparse file. It also issued a separate read for each small gap between TBs. The audit now walks both sets of intervals forward and buffers nearby reads. When a cache carries an extension, `scopt sc dump` also reuses its parsed public records to compute the complete snapshot ID.

| Real cache | Public TBs | Gap check, thread CPU change | Full `sc dump --check --no-records --json`, thread CPU change |
|---|---:|---:|---:|
| Kernbench raw | 629 | −38.98% [−40.16, −38.11] | −2.87% [−6.91, +1.52] |
| Kernbench O4 | 629 | | −34.27% [−35.61, −32.93] |
| Compute O4 | 17,175 | −47.83% [−48.42, −47.22] | −5.32% [−5.80, −4.80] |
| Flight capture | 53,649 | −32.69% [−33.00, −32.38] | −3.74% [−4.42, −3.05] |

On the flight capture, the public reader plus structural audit issued 107,308 read/seek system calls before and 54,523 after. Both implementations produced byte-identical command output on all four files. The gap checks also returned identical ordered findings on 1,200 generated layouts with covered ranges, holes and stray bytes. The intervals compare paired runs in the same interpreter on two physical cores, 24 pairs for each gap check and 16 for each full command. These are offline inspection costs. [Paired audit timings](2026-12-15-scopt-offline-cache-audit.csv)

### Does O4 recover the Compute cost on the default board?

QEMU recorded 1,101 generic TBs across the three training inputs on the 168 MHz, 240-IRQ board. SCOPT collected three complete edge profiles with zero appends and published O4 without a downgrade. The compiler chained 148 static exits and 104 returns and specialized 27 helper sites. The raw and O4 artifacts each contained 1,101 public records. The catalog, SC-disabled and archived main executables used in this comparison had SHA-256 prefixes `13df7205`, `aaa0fda2` and `539f9e17` respectively. The archived main executable contains an older SC loader and ran with no cache file. All arms used the same plugin, firmware and held-out oracle.

| Compute comparison | Guest elapsed change (95% interval) | Process CPU change (95% interval) |
|---|---:|---:|
| Raw vs SC-enabled no-file | +0.02% [−3.57, +4.05] | −0.10% [−3.46, +3.67] |
| O4 vs raw | −12.16% [−14.76, −9.43] | −11.53% [−14.14, −8.82] |
| O4 vs SC-enabled no-file | −12.15% [−15.46, −8.57] | −11.61% [−14.73, −8.27] |
| O4 vs SC-disabled treb-wip | −13.74% [−17.38, −9.89] | −13.38% [−17.02, −9.53] |
| O4 vs archived main | −11.97% [−14.62, −9.01] | −11.10% [−13.73, −8.14] |
| SC-disabled treb-wip vs archived main | +2.05% [−2.39, +6.60] | +2.63% [−1.76, +7.17] |

Each input was timed in ordinary cache mode with fixed host addresses, using a fresh disposable cache for every replay. All 60 paired five-arm blocks returned the expected 16 words. Several relatively long runs on one core pair also took many more guest timer interrupts. The first cohort measured +5.72% [+1.34, +11.40] for SC-disabled treb-wip process CPU against archived main. The independent repeat gave −0.37% [−7.65, +6.97]. The CSV retains all blocks. The randomized-address, no-file measurements above are the direct comparison for a normal uncached launch.

Every raw and O4 replay appended eight TBs. A separate capture identified the same eight guest entry addresses on each of the three inputs in both artifacts. Seven are in the firmware's `SHR` handler (0x401c through 0x4050). The eighth, 0x3cfa, parses uppercase hexadecimal digits. The input generator intentionally omits both cases from training. The 24 restore probes recorded 1,091–1,095 attempts. [Input generator](../firmware/compute/gen_inputs.py), [firmware source](../firmware/compute/main_compute.c)

As a diagnostic, replaying copies already populated by the same held-out input appended zero TBs. Across 24 more paired blocks, filling these entries changed guest time by −0.41% [−3.23, +2.49] for raw and −0.39% [−4.25, +3.33] for O4. The eight translations explain the cache growth. Their timing effect was below the precision of this comparison. The training-only artifacts were used for all figures in the table. [Per-launch timings and restore counts](2026-12-15-scopt-controlled-replay.csv)

### Flat replay after SCOPT changes native block order

SCOPT's `b2-layout` moved 629 Kernbench TBs while preserving the file record order used for duplicate guest keys. Native addresses decreased between 52 adjacent records. QEMU's flat loader searched that record array as though native addresses always increased. In an offline check of one host instruction address per TB, the old search selected the wrong file slot for 384 of 629 TBs. The same check selected the correct slot for every TB in capture order.

The loader now creates a native-address index when it opens a reordered flat cache. For this cache the index occupies 2,516 bytes. Newly recorded TBs follow the loaded arena and retain their ordinary append order. The repair applies to recovering a TB from a host PC and to invalidating a descriptor. Guest PC/context dispatch still uses its existing index. SCOPT continues to choose the native layout.

On the repaired loader, direct queries at guest exit identified all 629 owners in each of the raw and B2 flat caches. Three held-out inputs using raw and B2 in both ordinary and flat mode produced the expected firmware checksums. Each run had 629 restore attempts and zero appended TBs. An additional fixture covers the first and last byte of every body, descriptor and end gaps, a newly appended TB, and invalidating a restored TB. [Loader and regression test](https://github.com/boardrunner2049/qemu/commit/8133975c1dfd6395d097f5b89cbf4c8f6c0506dc)

| Kernbench, ordinary replay | Guest elapsed change (95% interval) | Process CPU change (95% interval) |
|---|---:|---:|
| O4 vs raw on the repaired loader | −13.52% [−16.75, −10.31] | −11.96% [−14.46, −9.45] |
| O4 on repaired vs previous loader | −1.13% [−5.05, +2.98] | +0.26% [−3.46, +3.93] |
| Raw on repaired vs previous loader | +2.25% [−1.42, +5.79] | +0.71% [−2.38, +3.69] |

Each executable used its own recorded raw cache and its own SCOPT O4 output. The comparison used 24 paired blocks across two cores and three inputs. The catalog executables had SHA-256 prefixes `13df7205` (previous) and `a9aa88a6` (repair). The 95% intervals use 20,000 paired bootstrap resamples within core and input. [Per-launch results](2026-12-15-flat-host-order.csv)

In a separate 24-block comparison on the repaired loader, enabling flat mode changed guest time by −4.65% [−15.05, +5.51] on raw and +0.78% [−5.74, +8.46] after B2 placement. All 120 launches including the restore probes matched the checksum and appended zero TBs. The intervals allow both gains and losses from selecting flat mode.

### Does moving the cache loader in the binary help uncached Compute?

A diagnostic SCOPT link moved the three SC-only runtime objects to the end of the emulator objects. With no cache open, the vCPU spent 5.00 fewer samples per run in the Cortex-M interrupt controller [1.69, 8.47 fewer]. Total process CPU changed by +3.35% [−3.50, +10.68] and by +5.25% [−2.88, +14.02] in a second cohort. This layout change was left out of the delivered build. Each cohort used 36 balanced blocks across two pairs of physical cores, three held-out inputs, explicit ASLR and an oracle on all 16 result words.

For the delivered flat-loader correction, a separate no-file comparison gave +1.74% [−2.77, +6.61] process CPU against the previous catalog and +3.62% [−1.80, +9.19] against the archived SC-disabled executable. These intervals still allow the +0.99% CPU cost detected in the earlier verified-address comparison. The CSV labels one additional repeat that overlapped a full emulator build. It is excluded from these estimates. [Per-launch results and interrupt-controller samples](2026-12-15-flat-host-order.csv)

### Controlling the generated ARM decoder during timing comparisons

Rebuilding the same SC-disabled source changed the native `.text` size by 640 bytes. The largest function-size changes were in the ARM decoders. QEMU's decoder generator traverses a set of fields whose dependencies have already been satisfied. Python's hash seed can change the order of independent field assignments in the emitted C. Generating `a32.decode` with seeds 1, 2 and 3 produced three different SHA-256 prefixes (`b609540e`, `4161ab6f`, `2f28b8b9`). All 12 generated decoder headers differed between a pair of unseeded build directories. Regenerating them with the same seed produced 12 byte-for-byte matches across SC-enabled and SC-disabled builds, and an independent generation reproduced each file. SCOPT's host-inline fixture now sets the seed for fresh builds.

In the SC-disabled executable, switching just those generated inputs and relinking shifted `nvic_recompute_state` by 480 bytes while leaving its size at 1,153 bytes. Thus a rebuild can change the placement of code that runs without a cache file. The timing experiment below measures how much those particular binaries differed on the default Compute board.

| No-file Compute, randomized executable addresses | Guest elapsed change (95% interval) | Process CPU change (95% interval) |
|---|---:|---:|
| Pinned SC-enabled with catalog vs pinned SC-disabled | −0.43% [−5.24, +4.59] | +2.00% [−2.60, +7.08] |
| Pinned SC-enabled without catalog vs pinned SC-disabled | +0.57% [−3.77, +5.14] | +0.91% [−2.83, +4.88] |
| Pinned SC-enabled with catalog vs same build without catalog | −0.99% [−4.75, +3.13] | +1.08% [−3.18, +5.50] |
| Unseeded SC-disabled vs pinned SC-disabled | +2.56% [−3.83, +9.70] | +2.30% [−2.77, +7.83] |

There were 48 paired four-arm blocks across two pairs of physical cores and three held-out inputs. The former +0.99% no-file process CPU finding remains within the measurement interval. The firmware oracle matched in all 192 timed launches. Executable SHA-256 prefixes were `c85cb144` (SC-disabled), `b68f1e40` (bare SC-enabled), `b949f3df` (catalog) and `45d1b245` (unseeded SC-disabled). The seeded bare executable also passed the host-inline fixture’s capture, warm replay, profile, identity reimport and both held-out dynamic validations. The seeded catalog passed the reordered flat-cache and sealed deadline regressions. [Per-launch results](2026-12-15-flat-host-order.csv)

On Kernbench, the seed-pinned catalog executable also recorded 629 generic TBs. All three training profiles completed with zero appends. SCOPT published O4 with 25 helper-site edits and zero downgraded passes. With fixed host addresses, 24 paired blocks across two cores and three held-out inputs gave the following results. Each of the 120 timed and probe launches matched the 128-digit checksum, and every cache replay appended zero TBs. Each instrumented replay recorded 629 restore attempts.

| Kernbench using the pinned decoder build | Guest elapsed change (95% interval) | Process CPU change (95% interval) |
|---|---:|---:|
| O4 vs raw | −17.44% [−20.98, −13.30] | −13.26% [−15.56, −10.76] |
| O4 vs SC-disabled, no file | −18.34% [−21.21, −15.45] | −16.96% [−20.15, −13.86] |
| Raw vs SC-disabled, no file | −1.10% [−6.41, +4.18] | −4.26% [−8.76, −0.08] |
| SC-enabled catalog, no file vs SC-disabled, no file | +0.61% [−5.12, +7.43] | −0.62% [−6.38, +6.02] |

For the no-file comparison against `main`, the benchmark rebuilt the QEMU revision in FastDyn's `main` gitlink (`2a1911da`) with the same GCC 13.3.0, decoder seed, plugin support and target selection. This `main` already contains an earlier SC loader. All three binaries had the same dynamic library dependencies. All 12 generated decoders in `main` matched the other two builds after removing C comments that embed the build-relative source path. The 1,153 machine-code bytes for `nvic_recompute_state` in the relocatable object had the same SHA-256 prefix `97f21cf715cf5df0` in all three. The linker placed the function at within-page offsets `0x860` on `main`, `0x990` on SC-disabled `treb-wip`, and `0xf80` on SC-enabled `treb-wip`.

In 36 further paired blocks, a vCPU sampler took approximately one sample per millisecond between the Compute firmware markers. The SC-disabled build averaged 56.64 samples in `nvic_recompute_state` and 173.25 in the combined indirect TB and hash lookups. The SC-enabled catalog added **4.33 interrupt-controller samples [+1.36, +7.36]** and **6.75 lookup samples [+1.22, +12.42]** relative to SC-disabled. Its total change was +13.44 samples [−1.06, +31.11]. SC-disabled versus `main` saved 14.61 interrupt-controller samples [11.19, 18.25 fewer]. The samples locate two contributors to the SC-enabled cost. Guest timer interrupt counts also varied across arms, so they do not identify a per-interrupt penalty. [Measurements including sample counts](2026-12-15-flat-host-order.csv)

| No-file Compute, fresh pinned builds | Guest elapsed change (95% interval) | Process CPU change (95% interval) |
|---|---:|---:|
| SC-disabled `treb-wip` vs `main` | +0.33% [−2.46, +3.30] | −0.11% [−2.48, +2.45] |
| SC-enabled catalog vs SC-disabled `treb-wip` | +1.61% [−1.18, +4.47] | +0.87% [−1.67, +3.40] |
| SC-enabled catalog vs `main` | +1.95% [−0.82, +4.88] | +0.76% [−1.79, +3.43] |

These timings used 144 balanced three-arm blocks across four physical cores, with a single-core affinity per launch. Each core exercised all six run orders twice per held-out input. All 432 timed launches produced the expected 16 words and had distinct executable bases. The sampler was absent. The `main` executable had SHA-256 prefix `854e58a4`. This comparison finds no measurable whole-process penalty for ordinary SC-disabled users. The earlier roughly 1% SC-enabled CPU increase remains compatible with these results. [Per-launch measurements](2026-12-15-flat-host-order.csv)

### Where the SCOPT loader check spent its CPU time

The 17,175-record Compute artifact contains 70 native regions, 8,521 member blocks and 10,003 internal edges. SCOPT's directory validator checked each edge's source, target and displacement. Later, when checking residual exits, it searched that same edge table once for each member. This performed **85,235,563 source-member comparisons**. SCOPT now records each validated displacement field under its source member and uses that index for the residual checks. This changes the offline load and audit commands. QEMU's loader and FastDyn's runtime were unchanged in this experiment.

SCOPT also used to sort all public records before looking up their native offsets, compare each private variant with all public and preceding private extents, and read a variant body again after verifying its hash. Valid offsets now go straight into the lookup table. A variant appended beyond the public and previous private extents is already disjoint. For other layouts the validator retains the original overlap diagnosis and file-slot precedence. When a caller needs the bodies it receives the bytes the validator checked. Two independent checks compared the exact diagnostic on 1,200 generated layouts and the independent parser's verdict on a checked v7 fixture. [SCOPT semantic-validation change](https://github.com/boardrunner2049/FastDyn/commit/dcff44a01b929b070f0b199f4db064d9270733c3)

On Compute, checking and retaining the semantic payload used 19.21% less thread CPU [17.89, 20.63]. The structural-only payload check used 40.16% less [39.85, 40.46]. These figures use pre-read public records. A first whole-command comparison with only the semantic change measured **+0.60% [+0.19, +1.02]** for trusted Compute load. Profiling that full command located the repeated edge search. Whole-command timings below include both fixes.

| Complete SCOPT command, after both fixes | Compute thread CPU change (95% interval) | Kernbench thread CPU change (95% interval) |
|---|---:|---:|
| `load --trusted --json` | −88.15% [−88.35, −87.90] | −1.86% [−4.24, +0.90] |
| `load --json` with checksum checks | −78.03% [−78.19, −77.87] | +0.85% [−4.56, +6.90] |
| `sc dump --check --no-records --json` | −74.10% [−74.96, −73.16] | −3.22% [−6.75, −0.19] |

The Compute trusted-load median fell from 2.06 s to 0.26 s. Kernbench had 629 public TBs and no firmware-region directory, so the edge index was unused. Each command ran in-process with all imports available to all arms, in 24 paired blocks across two physical cores. Every old and new JSON output was byte-identical. The payload-only comparisons used 36 paired blocks. Intervals use 20,000 bootstrap resamples within core and, for runtime tests, input. [SCOPT region-index fix](https://github.com/boardrunner2049/FastDyn/commit/2dbaf32a6c61b3158cb89a725941142d5a9c3229) · [Per-run measurements](2026-12-16-scopt-validator-and-host-alignment.csv)

The published Kernbench O4 cache passed the dynamic audit on three held-out pairs with zero appended TBs in either arm. Rebuilding the placement candidate preserved its candidate ID, output snapshot ID and the SHA-256 of the executable cache file (`3e40eda54af2` prefix). The archive IDs differed because the ledger records timestamps and the sidecar records pass durations.

### Testing interrupt-controller placement in the SCOPT link

Two diagnostic builds requested 64-byte and 4,096-byte alignment of QEMU's existing interrupt-controller object at SCOPT's final link. Both preserved the generic implementation. The 16-byte control reproduced the deployed seeded catalog executable byte for byte. The candidate builds placed `nvic_recompute_state` at within-page offsets `0xfe0` and `0xc60`, respectively, versus `0xf80` for the control.

| Diagnostic vs released link | Uncached Compute process CPU | O4 Kernbench process CPU |
|---|---:|---:|
| 64-byte object alignment | +3.33% [+0.13, +7.10] | +0.78% [−0.02, +1.63] |
| 4,096-byte object alignment | +3.73% [+0.81, +7.17] | +2.38% [+0.81, +4.69] |

Compute used 72 paired three-arm blocks on four cores with randomized executable addresses and a 16-word oracle. In 36 separate sampled blocks, the two layouts added 10.67 [+7.36, +13.67] and 19.28 [+13.31, +25.08] vCPU samples per run in the interrupt-controller scan. Kernbench used 36 paired three-arm blocks on two cores at fixed addresses. Each executable had its own generic capture and SCOPT O4 artifact with 25 helper-site edits. Every replay matched the 128-digit checksum and appended zero TBs. Both alignment changes stayed out of the release. [Per-launch data](2026-12-16-scopt-validator-and-host-alignment.csv)

To isolate placement, two more catalog links used the same 4 KiB of padding. One placed it after the interrupt-controller object. The other moved 2,576 bytes of padding before that object, placing the scan at the SC-disabled within-page offset of `0x990`. All 30,130 other text symbols kept their addresses and sizes across the two padded executables. Only the object's 32 text symbols moved. Both executables preserved the original IBT and shadow-stack ELF properties. Each run used a normal randomized executable base. In 72 paired blocks, the matched position changed whole-process CPU by −0.37% [−3.61, +2.83] against the padding-after control. In 36 separately sampled blocks it **added 5.58 interrupt-controller samples [+1.86, +9.44]**. Matching this one offset did not reproduce the SC-disabled build's local advantage. This diagnostic also stayed out of the release. [Position-controlled comparisons](2026-12-16-scopt-validator-and-host-alignment.csv)

The pinned QEMU loader also has a separate source-record scan when opening a cache with a v7 firmware-region directory. Counting the first matching public record in file order on the archived Compute artifact gives 1,169,364 comparisons for 70 region headers and 83,186,768 for 8,521 members. These are source-derived counts. An attempted timed replay of the archived artifact stopped at the runtime-signature check, so there is no startup-time estimate for that scan. On the current seeded catalog executable, a debugger breakpoint at `sc7_load_ext` recorded zero calls in all three no-file Compute cases. Each produced all 16 expected words. The region loader therefore contributes zero calls to those no-file measurements. [Pinned QEMU loader](https://github.com/boardrunner2049/qemu/blob/8133975c1dfd6395d097f5b89cbf4c8f6c0506dc/tcg/supercache.c#L1417-L1425)

### Repeated reads in SCOPT replay proofs

On the composed Compute cache, preparing the replay proof decoded the semantic payload three times and the firmware directory twice. Verifying the proof after replay decoded the directory twice again. SCOPT now validates each payload once before launch and once after exit. The snapshot identity uses the descriptor, native code and recovery-data digests from that validation. Previously, SCOPT reopened the file to reread those private bytes, including after releasing the importer's shared lock. A test changes a private descriptor between validation and identity computation. The original snapshot retains its ID and a fresh audit refuses the modified file.

| SCOPT operation on Compute | Baseline median CPU | Revised median CPU | Paired thread CPU change (95% interval) |
|---|---:|---:|---:|
| Prepare the replay proof | 1,429 ms | 592 ms | −57.47% [−58.81, −55.11] |
| Verify the replay proof | 1,192 ms | 593 ms | −50.77% [−51.42, −50.24] |
| Compute the canonical snapshot ID | 622 ms | 588 ms | −5.62% [−6.41, −4.81] |

These measurements use 18 paired blocks per operation on two cores. Both implementations returned identical state, proof checks and identity on the same file. The file was held fixed to measure host proof costs. Kernbench's 629-record artifact has no firmware regions; its pre- and post-run proof times showed no measurable change in the first comparison. SCOPT also reread the entire public table to compute an ID while building profile units and collecting report metrics. Reusing the decoded records cut those operations by 29.77% [28.98, 30.53] and 26.16% [25.61, 26.71] respectively, in 16 paired blocks each. The full unit lists and report metrics agreed. [Proof change](https://github.com/boardrunner2049/FastDyn/commit/e3e28fb1dee4a49d3ac0d53aefccf1f287dc37bf) · [Snapshot identity change](https://github.com/boardrunner2049/FastDyn/commit/530b3e4b34bfa6a5cb530a5f38443eba3753cfb7) · [Profile and report change](https://github.com/boardrunner2049/FastDyn/commit/2fbad62abae7a5d16d0c44d2b9d7cc8178fd3f0d)

SCOPT's training-frozen selection check also rejected a passing proof whenever its subtype was composed v7. Selection now recognizes that subtype and requires all four semantic and firmware-specific checks. Removing any one of the four from a passing composed proof makes the trial ineligible. This fixes which trials can be scored. [Frozen proof change](https://github.com/boardrunner2049/FastDyn/commit/319fbf26d4716868c9f2e3c997f5988a49a20b20)

### Isolating the placement of SC profiling data

At the final SCOPT host link, two experimental executables moved the zero-initialized data for profiling alone (29,425,696 bytes), or for profiling and capture together (31,830,496 bytes), to the end of writable memory. The generic implementation and all 30,160 sized text symbols kept their addresses and sizes. PC-relative references to the moved data changed. The writable load segment grew by 24 bytes of padding in each experiment. The control link reproduced the released binary byte for byte.

In 72 randomized-address Compute blocks across four cores, moving profiling data changed no-file process CPU by −1.27% [−3.49, +0.64]. Moving both groups changed it by −0.73% [−3.45, +2.09]. An independent 72-block comparison on four other cores gave −1.03% [−3.84, +1.52] for profiling data alone. Against plain SC-disabled QEMU, the released SC-enabled executable used +1.68% [−1.02, +4.72] and the experimental link used +0.63% [−2.30, +3.71]. Across 36 separately sampled blocks, moving profiling data changed lookup samples by −0.94 [−10.42, +8.25] and NVIC priority scan samples by 0.00 [−4.50, +4.89]. Neither experimental layout shipped.

| Fixed-address workload, no file | Released SC-enabled vs SC-disabled, process CPU | Move profiling data vs released SC-enabled, process CPU |
|---|---:|---:|
| Libbench | +0.73% [+0.22, +1.24] | −0.22% [−0.72, +0.25] |
| Kernbench | −0.49% [−2.33, +0.91] | +0.32% [−0.57, +1.29] |

Each row uses 36 balanced blocks on two cores and three held-out inputs. On Libbench, moving the profiling data still left the candidate 0.51% slower [+0.07, +0.97] than the ordinary binary. Kernbench O4 replay changed by −0.03% [−2.53, +2.21] for the profiling layout and −0.11% [−2.43, +1.82] for both groups. Each candidate used a fresh generic capture, its own executable-derived environment layout and a published O4 cache with 25 specialized helper sites and zero downgrades. The 126 timed and probe launches returned the expected checksum and appended zero TBs. All 18 instrumented runs recorded restores. [Per-launch and per-operation measurements](2026-12-16-scopt-proof-and-data-placement.csv)

On the 25 MHz, 32-IRQ board, a four-arm repeat paired both executables in fixed and randomized address modes on the same two cores. Across 48 blocks the released SC-enabled binary used **1.24% more process CPU [+0.91, +1.57]** and took 1.20% longer between guest markers [+0.86, +1.55] under randomization. The paired mean difference was 9.66 ms of process CPU. With a fixed base the CPU estimate was +0.22% [−1.73, +1.52]. The interaction was +1.02% [−0.35, +3.08]. The regression reproduces under ordinary randomization; this test does not isolate an address-mode effect. The 96 timed randomized launches had 96 distinct executable bases, and the 96 fixed launches shared one base.

The QEMU revision pinned by FastDyn `main` rejects the 32-IRQ machine property before guest startup. For a compatible comparison, 24 four-arm blocks used the board defaults of all binaries and randomized executable bases. Ordinary SC-disabled `treb-wip` used **0.93% less process CPU than `main` [0.23, 1.65 less]**. The SC-enabled binary used 0.98% less [0.34, 1.59 less]. SC-enabled versus SC-disabled changed by −0.05% [−0.79, +0.73]. All timings used three held-out inputs with exact guest result checks. The default-board comparison against `main` and the 25 MHz comparison between the two current builds answer different questions.

An eight-arm randomized-address test crossed clock frequency (25 or 168 MHz), external IRQ count (32 or 240) and build (SC-enabled or SC-disabled) within each of 48 blocks. All 400 launches, including warm-ups, matched the firmware checksum. Moving from 25 MHz and 32 IRQs to 168 MHz and 240 IRQs increased whole-process CPU by **6.95% [+3.21, +11.37] on ordinary QEMU** and **6.08% [+3.79, +9.19] on SC-enabled QEMU**, with no cache in either arm. Median guest SysTicks rose from 761 to 5,382 on ordinary QEMU and from 778 to 5,383 on SC-enabled QEMU. Averaging over the other factor, changing the clock changed the enabled-to-ordinary CPU ratio by −0.18% [−1.76, +1.63], and changing the IRQ count changed it by −0.65% [−3.59, +2.38]. This establishes a board-dependent cost shared by both builds. The intervals leave the cause of the smaller difference between the builds open.

### Does Libbench O4 recover the no-file cost?

On the released catalog executable (`b949f3df`), QEMU recorded 558 generic TBs. SCOPT profiled three training inputs and published O4 with 25 specialized helper-call sites and zero downgraded passes. A four-arm comparison on three held-out inputs used the 25 MHz, 32-IRQ board, fixed host addresses and the same explicit single-thread TCG setting and 2 GiB translation arena for every arm. Only the two replay arms opened a cache.

| Libbench comparison | Guest-window elapsed change (95% interval) | QEMU process CPU change (95% interval) |
|---|---:|---:|
| SC-enabled with no file vs ordinary SC-disabled | +0.84% [−2.06, +3.83] | +0.84% [−2.09, +3.82] |
| Raw cache vs same executable with no file | −0.55% [−4.16, +3.06] | −0.45% [−4.01, +3.10] |
| SCOPT O4 vs its raw input | **−31.97% [−33.59, −30.22]** | **−31.53% [−33.12, −29.82]** |
| SCOPT O4 vs ordinary SC-disabled QEMU with no file | **−31.78% [−34.26, −28.90]** | **−31.27% [−33.75, −28.42]** |

Each of 24 paired blocks measured all four arms. All 120 timed and probe launches returned the expected checksum. All 60 replays appended zero TBs; the instrumented runs recorded 556 or 558 restores depending on input. An independent V10 dynamic audit also passed on three held-out Libbench pairs with zero appends, as did the published Kernbench O4 artifact. CPU timings exclude the offline proof and optimization. The timing intervals throughout this study use 20,000 bootstrap resamples of paired log ratios within core and input; sample counts use paired differences. Block zero or lower denotes warm-ups and probes in the underlying measurements. [Raw observations](2026-12-16-scopt-proof-and-data-placement.csv)

### Where Libbench spends time on indirect lookup

With no cache file, a 1 ms vCPU timer sampled the interval between the guest's START and DONE markers. On the released SC-enabled executable the lookup helper and hash lookup functions accounted for 6,366 of 18,806 samples (33.9%). Generated code accounted for 9,651 (51.3%). On ordinary QEMU the corresponding counts were 6,262 and 9,675 of 18,549. Across 24 paired blocks the SC-enabled executable used 10.71 more vCPU samples per run [5.04, 16.29]. The lookup difference alone was 4.33 [−2.75, 10.96]. Profiling both binaries identifies where Libbench runs but leaves the source of the small between-build difference open.

A separate diagnostic removed the inactive profiling test at the jump-cache hit in the released executable, preserving code addresses and instruction footprint. A second diagnostic removed both hit and miss tests. Across 48 four-arm blocks with randomized addresses, removing the hit test changed process CPU by +1.47% [−0.60, +3.84] relative to the unmodified executable. Removing both changed it by +0.46% [−2.55, +4.03]. The released SC-enabled versus ordinary comparison in these same blocks was −0.73% [−3.50, +1.65]. This cohort did not reproduce the earlier +1.24% with enough precision to isolate the cost of either check. All 208 diagnostic launches returned the expected firmware checksum.

### What SCOPT can remove on Cortex-M3

SCOPT accepted Cortex-M3 captures at runtime binding, but its offline native proof admitted only Cortex-M4. On the released Libbench capture that mismatch left all 124 candidate lookups generic with the optional `--lookup-state-reuse` pass. Using a common model list for binding and proof admitted 28 sites on M3. Of these, 19 reuse the full non-PC key and 9 still read Thumb state on the transfer. The other 96 candidates lack the required proof. A further 82 changed or private TBs were excluded before candidate selection. Both artifacts used the same raw cache and SC-enabled QEMU executable. SCOPT specialized the same 25 helper-call sites in each.

The 28 source TBs accounted for 1,820,801 of 63,415,312 steady-phase lookup-hit edges (2.87%) in the three-input **raw training profile**. The two busiest sources alone issued 28,461,356 of those hits (44.88%). The first returns from `printchar` after popping a saved register. The second loads three values before calling `printchar`. Both have guest-memory slow paths. A callback on such a path can change CPU state before the lookup, so this proof keeps them generic. Counts come from outgoing edges. They describe the raw input profile and do not measure dynamic calls in the optimized cache.

On the 25 MHz, 32-IRQ board, 96 paired held-out blocks compared the prior O4 cache against O4 with the 28 new bindings, using the released QEMU at fixed addresses with single-thread TCG and the same 2 GiB arena. The candidate changed process CPU by **−0.91% [−1.98, +0.11]** and guest-window time by **−0.81% [−1.91, +0.23]**. These intervals include zero. A separate four-arm, 24-block run found the candidate used 26.15% less CPU than ordinary uncached QEMU [18.69, 32.54 less]. The extra bindings account for only the incremental comparison against prior O4. The pass remains opt-in.

All 336 launches in the two replay comparisons matched the held-out checksum. All 306 cache replays appended zero TBs. A separate V10 audit passed all three candidate/baseline pairs with zero appends. Native lookup fixtures executed both fixed-key and live-Thumb bindings on M3 and M4, with 56 validated records on each. M3 chain fixtures also exercised BL, unconditional branch and page fallthrough across SysTick deadlines, MPU faults and debugger stepping. [Per-run measurements](2026-12-16-libbench-indirect-lookup.csv)

### Three profiling instructions execute on ordinary Libbench lookup hits

Libbench makes frequent indirect transfers even when QEMU opens no cache file. In the released SC-enabled x86-64 executable (`b949f3df`), `helper_lookup_tb_ptr` reads the caller's return address before it knows whether SC profiling is active. On successful lookup it tests the profiling flag and conditionally branches. With profiling off, the value read from the stack goes unused. This work comes from supporting profile collection. Looking for a file on disk is outside this path.

Callgrind counted instructions on the vCPU with the normal FastDyn plugin. Two lengths, 128 and 256 frames, used the first held-out seed. Each produced the same 16 output words as ordinary native QEMU at that length. Under the normal timer, the additional 128 frames made 338,362 indirect lookups in both builds. The helper accounted for 1,018,994 of the 1,052,231 extra vCPU instructions (96.8%). Interrupt counts can vary with elapsed time in this mode.

A second comparison used instruction counting to hold guest SysTicks fixed at 151 and 302 for the two lengths. The additional work made 338,600 lookups in each build. The released helper executed 28,124,172 instructions over that increment versus 27,104,348 in ordinary QEMU. Each successful lookup loaded the return address, compared the profiling flag and took the profiling-disabled path. Removing them from a local diagnostic copy of that helper reduced its count by exactly 1,015,800, or three instructions per lookup. The hash lookup retained its existing SC behavior. In a separate source build, selecting an ordinary helper once at no-file setup brought the helper count to exactly 27,104,348. These are instructions, not measured cycles. [Instruction and execution counts](2026-12-16-libbench-profiling-instructions.csv)

Native no-file comparisons used randomized addresses, three held-out inputs and paired runs. The compact diagnostic removed five static instructions, including the miss-side test and branch, and relocated the remaining instructions inside the helper. The previous diagnostic replaced the tests with no-ops of equal length and retained the eager return-address load.

| No-file change and comparator | Paired blocks | Process CPU change (95% interval) |
|---|---:|---:|
| Libbench, compact diagnostic vs released | 96 | −1.76% [−3.36, −0.30] |
| Libbench, independent repeat on four other cores | 96 | −0.86% [−1.64, −0.09] |
| Compute, compact diagnostic vs released on the default board | 36 | +0.25% [−0.33, +0.97] |
| Libbench, source build with setup-time selection vs released | 96 | −2.79% [−5.75, +0.30] |
| Libbench, source build vs released on four other cores | 96 | −3.07% [−4.78, −1.70] |
| Kernbench, source build vs released | 96 | −0.05% [−1.64, +1.57] |
| Compute, source build vs released on the default board | 36 | −3.17% [−7.46, +0.66] |
| Libbench, ordinary vs instrumentable helper selected in the same diagnostic build | 96 | −2.82% [−5.86, +0.33] |

The source build changes compiled code placement as well as helper selection. These results attribute real extra work to the profiler and show a repeatable Libbench cost. They do not establish a fixed percentage for every workload.

### Why one fresh O4 cache gave a different answer

Two complete preparations ran on the same source-build executable (`15fbf094`) with the same Libbench firmware, training inputs and board. The first captured 570 TBs and the second captured 558. Eight extra TBs belonged to FreeRTOS `xTaskIncrementTick` and four to `xTaskResumeAll`. All 12 had exactly zero entries across the subsequent three-input profile, including boot. The 558 common raw TBs had the same native sizes. Of those, 280 had different native start offsets. After O4 specialized the same 25 helper sites in each cache, 305 common TBs had different start offsets. The second preparation matched the released O4 offsets and sizes for all 558 TBs. SCOPT retained every captured TB.

In 36 three-arm held-out blocks, the first candidate O4 cache used **2.07% more CPU** than released O4 [+0.53, +4.07]. The second candidate cache changed CPU by **−0.12% [−0.69, +0.39]** against released O4. Comparing the two candidate caches on the **same executable**, the second used **2.14% less CPU [0.67, 4.05 less]**. All cache replays in these blocks appended zero TBs. Both candidates independently passed V10 on all three inputs with their own raw snapshots. Clock-dependent capture contents and the resulting native layout can move held-out timings even though a no-file helper is never selected during cache replay. The two captures also had independently collected profiles, so the timing difference alone does not isolate layout.

The timing CSV labels the compact diagnostic cohorts `look`, `repeat` and `compute`. The source-build no-file comparisons are `source`, `cleanrepeat` and `ccpu`, with `select` denoting the same-binary control. `warm` and `wrepeat` compare the first preparation with released replay. In `capture`, `candidate-o4` and `second-o4` are the 570- and 558-TB preparations on the same executable. A nonpositive block denotes a probe or warm-up. [Run order, timings and restore counts](2026-12-16-libbench-profiling-timing.csv)

### Helper specialization after SCOPT moves a TB

Two offline placement experiments kept the 570-TB capture, training profile and QEMU executable fixed. Both moved the 12 unobserved TBs to the end. The first kept capture order for the remaining TBs. The second assigned all 558 common TBs the start offsets of the independently captured 558-TB O4 cache. Before the fix, SCOPT skipped helper specialization for every relocated TB. The two layouts consequently specialized only 14 and 13 of the 25 eligible calls.

SCOPT now reproduces a whole-TB relocation, checks the final bytes and proves the same helper target from its arguments at both addresses. Both layouts recovered all 25 calls. Comparing each repaired artifact to its own predecessor, all 570 public TB records, their cache headers and their search data matched byte for byte. The only changed words in public TB code were the 11 and 12 additional helper target pointers. Each repaired artifact passed dynamic audit against its raw capture on all three held-out inputs. Neither arm appended a TB.

| Placement | Paired blocks | Process CPU change after specialization repair, same layout (95% interval) |
|---|---:|---:|
| Capture order for common TBs | 24 | +1.62% [−0.32, +4.66] |
| Common TBs at the reference offsets | 48 | +1.31% [−0.39, +4.07] |

Both timing intervals include zero. The fix restores the optimization across relocation. These measurements leave its throughput effect unresolved. The two placement strategies were diagnostic. The shipped change keeps placement policy in SCOPT and introduces no default reordering.

In the timing data, `placement` compares the original two captures with the first experimental layout before repair. `packedbench` and `referencebench` label the before/after experiments. Within each, `reference-o4` is the layout before the repair and `fixed-o4` is the same layout after it. All 360 launches across those two studies matched the expected output and appended zero TBs. `kern` covers the separate no-file Kernbench experiment. [Paired run data](2026-12-16-libbench-profiling-timing.csv)

### Does selecting the no-file helper once regress cache replay?

**Yes, in one repeatable Libbench case.** A candidate selected the ordinary indirect lookup once during SC profile initialization, before TCG translated any code. Cache-backed launches retained the profile-capable lookup. This removed all three identified profiling instructions from each ordinary hit. The same-path raw replay control still found **1.09% more process CPU** than the released executable. The runtime candidate remains experimental.

The production build script now defaults fresh QEMU builds to Python hash seed 0. In reconstructing the released executable, an unseeded rebuild changed the sizes of 22 ARM decoder functions. With the seed fixed, all 12 generated decoder files matched the archived release. Rebuilding the released source then reproduced the addresses, sizes and bytes of every allocated ELF section except the build ID. The no-file candidate and the released control used this same decoder seed. [Build script change](https://github.com/boardrunner2049/FastDyn/commit/623727a03a1ab599efc5d97007915cf08471f190)

| Comparison | Paired blocks | QEMU process CPU change (95% interval) |
|---|---:|---:|
| Libbench, candidate without a file vs released SC build without a file | 144 | −3.24% [−4.66, −1.95] |
| Libbench, same candidate without a file vs ordinary SC-disabled QEMU | 144 | −2.46% [−4.38, −0.77] |
| Default-board Compute, candidate without a file vs seeded FastDyn main | 96 | −0.85% [−1.83, +0.11] |
| Default-board Compute, candidate without a file vs SC-disabled treb-wip | 96 | +0.79% [+0.41, +1.19] |
| Libbench, candidate raw vs released raw | 96 | +0.98% [+0.14, +1.64] |
| Libbench, candidate O4 vs released O4 | 96 | +0.44% [+0.17, +0.71] |
| Libbench, candidate raw vs released raw, identical executable pathname and arguments | 108 | +1.09% [+0.23, +1.70] |
| Libbench, candidate O4 vs ordinary SC-disabled QEMU | 48 | −32.02% [−33.79, −29.95] |
| Libbench, candidate O4 vs its own raw capture | 48 | −32.16% [−34.04, −29.90] |

The no-file cohorts used randomized host addresses. The cache comparisons held host addresses fixed for native cache replay. Each baseline had its own capture and all 558 common TBs had identical start offsets and native sizes. For the same-path test, both binaries were trained and replayed through the same hardlink pathname on each core. Only captures matching the reference geometry entered timing. Three cores each supplied 36 paired blocks. The fourth produced no matching candidate capture in six attempts and contributed no timings. Simply renaming a previously trained executable failed the restore check because the loader binds the cache to its executable mappings. Those failed probes contributed no timings. Every timed cache replay in the table passed the firmware checksum and appended zero TBs.

Callgrind repeated the 128- and 256-frame comparison on the candidate, with 151 and 302 SysTicks. The extra 338,600 lookups executed 27,104,348 exclusive helper instructions, the same count as ordinary QEMU. A debugger confirmed that a generated no-file call reached the unprofiled helper. A warm test counted 261 profiled lookup hits on the small native fixture. All three Libbench training runs passed with zero appends, O4 specialized 25 helper sites, and the held-out dynamic audit passed three of three pairs. The runtime still rejected a profiling request without a cache file.

Moving startup selection from the loader to SC profile initialization restored the original addresses of the cache-backed lookup helper, hash lookup and CPU execution loop. In 96 paired blocks with equal raw TB geometry it saved 0.93% CPU [0.29, 1.36 less] against the candidate that selected the helper in the loader. A further diagnostic placed the 477-byte no-file helper in a separate ELF output section. In 144 same-path raw blocks this diagnostic changed CPU by +0.48% [−1.35, +2.28] against released raw. In a separate 144-block no-file comparison it saved 0.44% [0.10, 0.78 less]. The section experiment did not establish that raw replay recovered its previous throughput. Neither placement change is part of the published QEMU pin.

The run data identifies the profile-initialization candidate as `random-clean`, `seed-clean` or `candidate` depending on the cohort. `random-catalog`, `seed-catalog` and `prior` identify the released SC build. The `main` arm uses the seeded build of FastDyn main's QEMU pin `2a1911da`. In `original-loader-site`, `candidate-raw` uses profile initialization, `matched-raw` uses loader initialization and `pc-raw` is an additional diagnostic that omits the release-only caller-PC load. Nonpositive blocks are probes or warm-ups. [Run order, per-launch timings and append checks](2026-12-16-no-file-startup-selection.csv)

### What changed inside the 558 raw TBs?

In the normal-clock Libbench comparison above, the released executable and the no-file candidate captured byte-identical public TB records and recovery data. All code bytes matched in 135 TBs. Across the other 423 TBs, exactly 676 aligned eight-byte words changed. The capture metadata identified every word as a constant-pool slot in both builds. Each slot held the address of the same named host helper in its corresponding executable. Of these, 631 pointed to QEMU MMU load/store helpers, including 329 unsigned word loads and 215 word stores. The other 45 pointed to eight other helpers. No lookup helper pointer changed. These are static sites. Many point to slow paths, so their frequency in the cache does not establish how often they execute.

To test whether raw replay performs more work, each executable captured a fresh 856-TB cache under Callgrind with fixed instruction-count timing. The checked 128- and 256-frame replays had 720 and 856 restore attempts respectively, zero appends, 151 and 302 SysTicks and matched the native firmware outputs. Subtracting the shorter replay from the longer one gave exactly **28,124,172 instructions inside the generic lookup helper** in both builds. Each increment made 338,600 generic lookup calls, 154 slow word loads, 148 slow word stores and zero calls to the other four MMU helpers whose addresses differed. The vCPU totals were 150,055,335 released and 150,052,438 candidate. Matching dispatch work in this controlled replay rules out extra lookup instructions as the explanation *in this trace*. It does not measure native cycles on the original normal-clock workload. [Exclusive instructions by function](2026-12-16-raw-replay-instructions.csv)

In a separate cache and branch simulation of the same two warm lengths, the candidate had 43,481 fewer simulated L1 instruction misses, 831 more conditional mispredictions and 100 fewer indirect mispredictions over the increment. The simulated instruction count differed by 66 out of 150 million. These are model events. The physical cause of the candidate's +1.09% native CPU time on raw replay remains open. [All simulated vCPU event deltas by build](2026-12-16-raw-replay-simulation.csv)

### Lookup-state reuse after SCOPT moves a TB

SCOPT's optional lookup-state pass previously skipped every public TB that the offline linker moved. Moving a TB can change PC-relative instructions. SCOPT now reproduces the relocation, verifies the final record and body, and independently proves the helper target and its sole pool-slot reader at both addresses. It also checks for incoming references to the interior of either placement. The cache keeps the generic lookup wherever these checks fail.

With the same 570-TB Libbench input, executable, profile and experimental placement that moved twelve unobserved TBs to the tail, the pass specialized **29 lookup sites, up from 15**. All public records and recovery bytes matched. Exactly fourteen eight-byte helper pointers differed in the public code. Each artifact passed the dynamic audit against its original raw snapshot on all three held-out inputs. In 72 balanced paired blocks on four cores, the change in process CPU was **−0.17% [−0.47, +0.11]** and the change between guest markers was −0.20% [−0.58, +0.13]. All 168 timed and probe launches matched the expected output and appended zero TBs. The experiment establishes recovery of the fourteen missed sites. It does not establish a throughput gain or change the default placement or pass selection. [Paired run order, times and restores](2026-12-16-relocated-lookup-timing.csv)

### Released Libbench cost with and without a cache file

A fresh 48-block four-way comparison used the released QEMU build, three held-out inputs, fixed host addresses and the same 25 MHz, 32-IRQ board. The ordinary control was built from the same treb-wip QEMU pin with SC disabled. Recompiling the 558-TB raw input with default O4 reproduced the timed artifact's canonical snapshot ID (`653d4785`) and its 25 specialized helper calls.

| Compared runs | Change in process CPU time (95% interval) |
|---|---:|
| SC-enabled, no file vs ordinary uncached | +0.63% [+0.06, +1.20] |
| Raw cache vs ordinary uncached | −2.09% [−2.46, −1.72] |
| Default O4 cache vs ordinary uncached | −33.38% [−33.68, −33.08] |
| Default O4 cache vs its own raw input | −31.96% [−32.19, −31.73] |

All 240 timed and probe launches returned all 16 expected words. All 120 cached launches appended zero TBs. The no-file cost remains measurable on this fixture. The same SC-enabled executable already used less CPU with the raw cache, and offline optimization reduced it further. These comparisons include startup and load time. [Per-launch timings and restore probes](2026-12-16-release-libbench-timing.csv)

FastDyn main's Cortex-M board lacks the IRQ-count and clock properties used for that Libbench comparison. A separate no-file comparison ran FreeRTOS Compute on the common default board (168 MHz, 240 external IRQs), with randomized host addresses, the same executable pathname and the same plugin. Across 72 balanced three-way blocks on four cores, released SC-enabled treb-wip used **0.58% more process CPU than main [+0.23, +0.93]**. SC-disabled treb-wip used **0.39% less than main [0.04, 0.74 less]**. Within treb-wip, SC-enabled used **0.98% more than SC-disabled [+0.66, +1.30]**. All 228 timed and warm-up launches matched the 16 expected result words. Block zero is warm-up. [Per-launch CPU, guest times, addresses and SysTicks](2026-12-16-release-main-compute.csv)

### Binding ordinary dispatch when no cache file is open

The loader now selects the no-file indirect lookup before TCG initializes. A file-backed run keeps the original lookup, including the ability to train on a restored cache. The runtime still rejects a request to profile without a file. TB chaining, helper specialization and placement stay in the offline compiler. [QEMU change](https://github.com/boardrunner2049/qemu/commit/3ecddb2a96e3fb234706c2c1476bc7e5785e8837)

In the fixed-instruction-count Libbench trace, 338,600 additional no-file lookups executed **27,104,348 instructions** in the selected helper, matching SC-disabled QEMU. The previous release executed 28,124,172. No raw or O4 cache was needed to remove the inactive profiling check. A debugger stopped at the selected helper during guest execution. A separate cache-backed run recorded 261 profiling hits. The new SC-enabled and ordinary binaries also passed the 1 ms, 100 µs and no-timer SysTick checks, including record/replay between binaries. [Dispatch regression fixture](../../scopt/tests/qemu/lookup_profile_mode.py)

Keeping the extra code in a separate executable section preserved the start and size of all 29,632 distinct named functions compared in the released SC build's main text section. All 558 public TB records, native code bytes and recovery bytes matched the released Libbench raw cache. Default O4 also reproduced all 558 public records and bodies, including 25 specialized calls. Both the source-built candidate and the production link passed the three-input dynamic audit with zero appends. In the SC-disabled build, all 29,365 named functions compared kept their addresses and sizes. The 19 differing text bytes changed source-line arguments to assertions and lock instrumentation. The lookup and hash functions were byte-identical.

| Paired workload and comparison | Blocks | Change in QEMU process CPU (95% interval) |
|---|---:|---:|
| Default-board Compute, new no-file vs previous SC build | 48 | −0.76% [−1.27, −0.27] |
| Default-board Compute, new no-file vs ordinary treb-wip | 48 | **+0.71% [+0.35, +1.06]** |
| Default-board Compute, new no-file vs ordinary main | 48 | +0.23% [−0.13, +0.60] |
| Libbench, new raw vs released raw, identical executable pathname | 144 | +0.26% [−1.13, +1.69] |
| Same-path raw repeat, fresh balanced order | 144 | −0.62% [−1.59, +0.15] |
| Libbench, new O4 vs released O4 | 96 | −0.08% [−0.53, +0.41] |

The same-path tests captured each executable at the pathname subsequently used for replay. The four cores each supplied an independently matched pair of raw images. The previous candidate's +1.09% raw regression did not repeat consistently. No interval establishes exact timing equality. Compute used the common board defaults and randomized host addresses. Warm Libbench used the 25 MHz, 32-IRQ fixture and fixed addresses.

The final production build ran 48 further four-way Libbench blocks. Relative to ordinary uncached treb-wip, process CPU changed by **−1.10% [−1.57, −0.62]** with no file, **−1.60% [−2.41, −0.61]** with the raw file, and **−33.57% [−33.87, −33.28]** with default O4. O4 used **32.49% less CPU [31.94, 33.19 less]** than its own raw input. All 240 timed and probe launches returned the expected 16 words. All 120 cached launches appended zero TBs. These measurements include startup and loading. [Per-launch timings, addresses, restore probes and append checks](2026-12-16-no-file-binding.csv)

The Compute difference against ordinary treb-wip remains open. In the shorter deterministic Libbench trace, the new executable still spent 25,393 more instructions inside the hash lookup than plain QEMU, 6,644 inside the check for cache execution hooks and 5,032 inside the record function. The latter returns early with no file open. These are function instruction counts on Libbench, not an attribution of Compute CPU time. An experimental copy of the no-file hash path removed both loader checks on indirect misses. Against the layout-preserving no-file helper with the ordinary cache-aware hash path, this changed CPU by +0.29% [−0.38, +1.00] on Libbench, +1.20% [−1.86, +4.46] on Kernbench and −0.36% [−2.30, +1.64] on Compute. The shipped fix keeps one hash implementation.

In the run data, `nofile-compute` and `nofile-libbench` used randomized addresses. `candidate` and `random-clean` identify the new no-file selection. `seed-catalog` and `random-catalog` identify the previous release. `samepath-raw`, `samepath-repeat` and `warm` compare cached runs. `built` uses the standard production linker outputs. In the three `hash-` studies, `hash` selects the additional experimental hash implementation and `wrapper` selects the no-file helper alone. Nonpositive blocks are probes or warm-ups.

### Where the remaining no-file Compute cost occurs

On the released QEMU pin `3ecddb2a`, enabling SC at build time and launching with no cache file cost **0.63% more process CPU [+0.12, +1.14]** than the SC-disabled build on the standard 14-pass Compute inputs. That is 7.68 ms [1.37, 13.79] on a 1.20 s run. Both arms used the same default Cortex-M board, plugin, executable pathname and randomized host addresses. A second 96-block cohort measured **+0.83% [+0.25, +1.58]**. These figures compare two builds of the same treb-wip revision.

In a separately instrumented 48-block cohort, process startup through the firmware's start marker changed by +0.09 ms [−0.46, +0.63]. Between firmware markers, process CPU increased by **15.35 ms [+2.55, +33.43]**, of which 14.60 ms [+2.32, +32.11] was on the vCPU thread. Each of the three original held-out inputs runs 14 passes. Changing only the pass count and header checksum gave +0.59% [−1.52, +2.69] at one pass and +0.39% [−0.91, +1.41] at 28 passes. All 624 timed, probed and warm-up launches in the scaling experiment matched 16 output words from main. The pass-length sweep did not establish a constant cost per pass.

**What executed.** With single-thread TCG and a fixed instruction-count clock, one and two passes of the first input produced exactly 508 and 989 SysTicks, respectively, in both executables. The following counts subtract the one-pass run from the two-pass run on the vCPU. Callgrind counted function bodies exclusively.

| Work for the additional pass | Ordinary QEMU | SC-enabled, no file |
|---|---:|---:|
| Indirect TB helper calls | 1,321,205 | 1,321,205 |
| Instructions in that helper | 106,058,033 | 106,058,033 |
| TB hash lookups | 58,924 | 58,924 |
| Instructions inside the TB hash lookup | 5,067,464 | 5,716,612 |
| Cache execution-hook checks | 0 | 11,096 |
| Instructions inside those checks | 0 | 244,112 |
| CPU-state recovery lookups in the loader (host TB and search data combined) | 0 | 10,134 |
| Instructions inside those recovery lookups | 0 | 131,742 |
| Instructions on the vCPU, all functions | 1,218,112,967 | 1,219,374,902 |

The cache-aware hash function tests the sealed and file-backed paths even when it ultimately returns an ordinary TB. The execution-loop check reads several flags on each re-entry. Recovery calls enter the loader and return empty. Combined, the three rows of extra instructions account for 1,025,002 of the 1,261,935 additional instructions. The central indirect helper already matches ordinary QEMU. The 14-pass native tests with this fixed timer measured +0.32% [−0.43, +0.84] and +0.42% [−0.27, +0.99], each in 96 blocks. The counted run changes timer delivery and TCG threading, so the instruction totals cannot be converted into a percentage of the normal-clock slowdown.

**Where native CPU samples landed.** At approximately one sample per millisecond of vCPU time between the firmware markers, the normal-clock build with SC enabled added **4.04 samples [1.60, 6.44]** in the generic Cortex-M interrupt-priority scan and **0.46 [0.29, 0.62]** in named SC routines. The combined hash lookup group changed by +0.04 [−1.44, +1.46]. With a fixed interrupt schedule the priority scan changed by +1.17 [−1.08, +3.38] and the indirect TB helper by +4.65 [+0.96, +8.46]. Each sampling cohort used 48 paired blocks across four cores. The fixed-timer simulator also counted 39,873 additional indirect branch mispredictions over the extra pass. The host denied access to hardware branch-miss counters, so this simulated result cannot establish a native branch-prediction penalty.

**Changes tested.** The normal-clock benchmark included three source changes and a same-address diagnostic.

| Diagnostic vs its unmodified build | Process CPU change (95% interval) |
|---|---:|
| Skip the recorder at the call site when no file is configured, Compute | +0.73% [−0.48, +2.19] |
| Same source edit, SC-disabled cold fixture with 16,384 distinct TBs | **+0.87% [+0.62, +1.12]** |
| Short-circuit the loader's execution-hook query when no file is configured, Compute | −0.21% [−0.97, +0.38] |
| Cache the fixed execution-hook flags during loader setup, Compute | **+1.31% [+0.48, +2.14]** |
| Same-address diagnostic returning after the prepare-mode read, no-file Compute only | −0.28% [−1.06, +0.35] |

The recorder guard eliminated 37 recorder instructions per new no-file TB. In the ordinary build the recorder was already an empty stub. Removing its atomic argument read changed the generated translator enough to **add five instructions per new TB** inside `tb_gen_code` on the cold fixture. The two cold traces generated 133 and 1,031 TBs respectively. Fresh Libbench captures for the recorder candidate passed the three-input dynamic audit. Raw replay changed by −0.20% [−0.51, +0.13] and O4 by −0.09% [−0.40, +0.22] in 96 blocks. Neither loader-hook alternative recovered the normal-clock Compute gap. These three source changes remained experimental.

Block zero and negative blocks in the data are warm-ups or restore probes. Time intervals resample whole paired blocks within core and input. In the cold fixture, the case column is the number of distinct guest blocks in the test body. The `compute-sim` entries are simulated events for the two-pass run minus the one-pass run. [Per-launch timings, checks and native samples](2026-12-16-compute-dispatch-timings.csv) · [Function counts and simulated events](2026-12-16-compute-dispatch-counts.csv)

### Why a freshly recorded raw Compute cache can lose throughput

The current QEMU pin recorded 1,100 TBs from the three original training inputs. SCOPT's default O4 spliced two host helper calls, chained 148 static exits and 104 returns, and specialized 27 helper-call sites. All optimizations ran offline. The O4 artifact passed a three-input dynamic audit against the raw capture. Both arms added eight TBs on each held-out input.

| Default-board Compute on the current pin | Change in process CPU, 60 paired blocks (95% interval) |
|---|---:|
| SC enabled, no file vs ordinary treb-wip | +1.20% [+0.44, +2.25] |
| Raw vs ordinary treb-wip | **+2.39% [+1.32, +3.71]** |
| Raw vs same SC executable with no file | +1.17% [+0.45, +2.06] |
| O4 vs ordinary treb-wip | **−11.43% [−11.78, −11.08]** |
| O4 vs its own raw capture | −13.49% [−14.54, −12.62] |
| O4 vs uncached FastDyn main | −13.09% [−14.27, −12.11] |

The five arms shared the same firmware, plugin, 168 MHz clock, 240 external IRQs, explicit single-thread TCG, arena size and fixed host addresses. Each cached launch started from a fresh deployment copy. All 360 launches matched the 16-word oracle. In a separate 72-block test, the offline host-inlining stage alone saved 2.17% process CPU [0.56, 4.02 less] versus raw. The rest of O4 saved another 11.96% [11.06, 12.79 less] versus that intermediate. The full-pipeline interaction was smaller. A custom pipeline removed host inlining, retained the other passes and specialized 29 calls. Full O4 versus that alternative changed CPU by −0.27% [−1.73, +0.96] in 96 blocks.

**The raw penalty includes shutdown.** In 72 paired blocks, an external observer read QEMU's process CPU clock at QMP prelaunch and at the two firmware markers. Raw reached the firmware start marker **4.26 ms earlier [3.87, 4.65 earlier]** than the same executable with no file. Inside the window it used 12.34 ms less CPU [29.08 less, 2.70 more]. After the final marker it used **16.03 ms more CPU [12.74, 19.35]**. This cohort's whole-process difference was +0.04% [−1.20, +1.20]. The raw slowdown in the five-arm test did not repeat at the same magnitude.

The eight missing translations dirty the file. On a dirty exit QEMU calls `fdatasync` to persist new code and records. A debugger timed this exit handler on otherwise identical raw copies. With eight appends, median process CPU inside the handler was 5.59 ms, or 5.58 ms if the deployment copy had already been synced before launching QEMU. With no appends it was 0.03 or 0.02 ms, respectively. These debugger measurements include time on other QEMU threads and use 12 timed launches per condition. On native runs, pre-syncing the raw deployment changed whole-process CPU by +0.05% [−0.42, +0.54]. This rules out attributing the measured shutdown cost solely to dirty pages left by the benchmark's copy operation.

In a separate 72-block diagnostic, pre-populating the raw copy with the same held-out input reduced post-marker CPU by **13.57 ms [10.55, 16.72 less]**. Whole-process CPU changed by −0.63% [−1.41, +0.33]. One additional exploratory run encountered another appended TB and stopped at a test assertion before its timing was saved. Timing resumed at that position with the actual append count recorded. Pre-populated copies are a diagnostic for cache growth, separate from the training-only result below.

### Covering the missing Compute paths during capture

A single 59-byte input frame exercises the two missing firmware paths with `SET R0 0xAF;SHR R0 1`. It uses seed 104 and runs once. Generate it from the repository root and pass the resulting file as the fourth `--inputs` argument to the existing `scopt prepare` command. Profile with the same three original training inputs so the coverage frame adds no weight to the optimization profile. The original generator still produces identical bytes for all nine corpus inputs and their three manifests.

```sh
python3 tools/trebuchet/firmware/compute/gen_inputs.py --capture-coverage-input compute-coverage.bin
```

Replaying this frame on a copy of the **original 1,100-record raw cache** appended exactly the eight missing TBs. The input's 16 output words matched uncached main. Every original record, native code byte and recovery byte matched before and after. In 72 paired blocks with a fresh, synced copy per launch, the expanded raw cache saved **12.43 ms [10.52, 14.31 less] after the final firmware marker** and **0.78% [0.32, 1.20 less] whole-process CPU** relative to the original raw cache. Its process CPU was 1.21% lower [0.37, 2.20 less] than the same executable with no file. All 84 expanded-cache launches, including probes, appended zero TBs. All 84 original-cache launches appended eight. This comparison isolates the eight records from code-placement changes during a new capture.

The end-to-end check ran `scopt prepare` from scratch. It recorded 1,101 TBs across the three training inputs and 1,109 after the coverage frame. SCOPT again spliced two host calls, chained 148 static exits and 104 returns, and specialized 27 helper sites. The public raw and O4 images passed a differential audit on the three held-out inputs with zero appends. A further three inputs generated from the final workload mix with fresh seeds 501–503 produced the same 16 words as uncached main. The original raw and O4 images added eight TBs on each new input. Both expanded images added zero. The coverage fix is in the benchmark input generator. The experiment used the published QEMU and FastDyn runtimes throughout.

In 60 five-arm blocks with fresh deployments, the fully regenerated, expanded O4 image used **11.97% less CPU than ordinary treb-wip [10.96, 12.93 less]** and 13.07% less than its expanded raw input [11.96, 14.18 less]. The regenerated raw image used **1.27% more CPU than ordinary treb-wip [+0.70, +1.93]**. Relative to the earlier raw capture, its change was +0.22% [−0.65, +1.32]. All 144 expanded-image launches appended zero TBs. Of the 144 original-image launches, 143 appended eight and one appended nine. Eliminating these misses removed an exit cost. It did not guarantee that every new raw capture was faster than ordinary translation.

**SCOPT isolated a second cost in the regenerated raw image.** The original cache plus the eight coverage records had 1,108 TBs. The regenerated image shared all 1,108, with identical native sizes, but 605 had different native offsets. It also had one additional TB. A direct comparison of the two completed images in 72 blocks gave +0.63% [−0.07, +1.57] CPU for the regenerated capture. Both appended zero.

To test placement on one input, SCOPT's existing `activation-layout` pass took the regenerated raw image, placed each shared TB at its reference offset and moved the extra TB to the end. Independent inspection verified all 1,108 shared placements and the dynamic audit passed three of three pairs. In 72 paired blocks the SCOPT placement used **0.66% less CPU [0.10, 1.44 less]** than its own input. In that cohort the unmodified raw image used +0.88% [+0.29, +1.70] versus ordinary treb-wip. After SCOPT changed placement, the difference was **+0.21% [−0.06, +0.47]**. All 168 cached runs appended zero TBs. This establishes a placement contribution on this image. It uses a measured reference layout and does not establish a general layout-selection rule.

In the [run data](2026-12-16-compute-dispatch-timings.csv), `activecompute` compares the original release arms, `compute-stage` measures the offline inlining intermediate, and `inlinecost` measures the full pipeline with and without that pass. `rawphase`, `appendphase` and `durable` use QMP prelaunch and line-buffered firmware markers. `syncdone` measures only the exit handler under GDB. Its process and guest totals include debugger overhead and were excluded from the throughput comparisons. `exactphase` preserves the original raw prefix, `coveragebench` compares fresh captures, and `freshinputs` records the three new oracle checks. `rawgeometry` compares the completed raw images and `layoutbench` measures the offline relocation. All cold and warm capture experiments here used appendable replay. Sealed replay requires complete PC/context coverage.

### The release plugin, raw capture and offline helper specialization

On default-board Compute, the current SCOPT O4 image used **13.67% less process CPU than ordinary uncached treb-wip** with the release plugin. The no-file SC executable used 0.88% more in that same experiment, with an interval spanning zero. A separate no-file comparison resolved a 1.37% penalty. The O4 result includes process startup, cache loading and shutdown.

| Release plugin, default 168 MHz board and 240 external IRQs | Process CPU change (paired 95% interval) |
|---|---:|
| Ordinary uncached treb-wip vs ordinary uncached main | −0.07% [−0.94, +1.38] |
| SC-enabled treb-wip, no file vs ordinary treb-wip | +0.88% [−0.62, +1.86] |
| Raw vs ordinary treb-wip | +0.72% [−0.89, +2.33] |
| Raw vs the same executable with no file | −0.15% [−1.11, +1.31] |
| O4 vs ordinary treb-wip | **−13.67% [−14.95, −12.86]** |
| O4 vs its own raw capture | **−14.29% [−15.44, −13.54]** |
| O4 vs ordinary main | **−13.74% [−14.02, −13.44]** |

These five arms shared the unmodified guest, release plugin, single-thread TCG, arena size and fixed addresses. Each of the 60 positive blocks compared all five arms on the same input and core. All 360 launches matched the 16-word oracle. All 144 cached launches appended zero TBs. The three-pair dynamic audit also passed with zero appends. These measurements used appendable replay. They do not quantify sealed-mode throughput.

**Device logging explains a separate cost shared by both builds.** The default device-enabled FastDyn plugin formats and queues an MMIO or IRQ record at each logged event. A writer thread batches the bytes into `io.log` and drains the queue on exit. One 14-pass diagnostic run produced 317,606 lines and 18,024,705 bytes. The existing release build compiles this logging out. Both measured plugins enabled device models and compiled their sources at effective `-O0`. Their generated feature headers differed only in `DEV_LOGGER`. The release plugin omitted the logger source file.

| No-file Compute, randomized host addresses, 96 four-way blocks per experiment | Process CPU change (paired 95% interval) |
|---|---:|
| Default plugin vs release plugin, SC-enabled QEMU | +3.91% [+2.91, +4.60] |
| Default plugin vs release plugin, ordinary QEMU | +4.77% [+4.47, +5.07] |
| SC-enabled vs ordinary QEMU, same default plugin | +0.54% [+0.26, +0.85] |
| SC-enabled vs ordinary QEMU, same release plugin | +1.37% [+0.66, +2.39] |
| Default plugin attached vs detached, SC-enabled QEMU | +5.29% [+4.96, +5.62] |
| Default plugin attached vs detached, ordinary QEMU | +5.48% [+4.40, +6.25] |

The first experiment retained the original firmware and benchmark virtuals. The attach/detach experiment replaced the six reporting stubs with branches to semihosting output routines so the same guest could report all 16 words with either setting. Both experiments returned the expected output on all 400 launches each. Both builds pay for that logging. The SC-enabled versus ordinary rows hold the plugin constant and isolate the remaining build difference.

**The ordinary FreeRTOS benchmark driver had been suppressing an offline pass.** It copied the generic capture's `helper_spec.enabled=false` into an explicit `scopt optimize --no-helper-spec`. This affected the driver's direct optimization path. An invocation of SCOPT O4 using its own defaults already specialized helpers. The corrected driver lets SCOPT choose from the catalog when compiling O4. The stage verifier reads the capture mode separately and verifies the additional linker pass recorded in the receipt. Its Compute preparation prepends the coverage frame to the first training input and records one cold cache. Helper profiling gets the original first input. Edge profiling gets the three original inputs. The coverage frame has zero profile weight.

On the 168 MHz board, enabling specialization changed the target bytes in 27 TBs. All 1,109 public TB records and their recovery data were byte-identical across the two O4 images. Only 81 public native-code bytes differed. Both images passed three-pair dynamic audits against the raw input. The first 96 paired blocks measured **−1.67% [−3.53, +0.09]** in process CPU for specialization. A fresh 144-block repeat measured **−1.05% [−1.27, −0.84]**. All 528 launches across these two comparisons matched the expected words and appended zero TBs.

The corrected driver also ran with the fixture's 25 MHz clock and 32 IRQs. A first-input-only capture produced 1,091 TBs. The combined cold input produced 1,099 in a single recording. The importer bound all 1,099. Default O4 recorded `captured_enabled=false`, `enabled=true` and 28 specialized call sites. On three held-out inputs the stage verifier restored the cache, matched all 16 words and observed 226 link activations and one armed link per run.

In 48 four-way blocks on that 25 MHz fixture, O4 used **11.72% less process CPU [9.80, 12.82 less]** than ordinary treb-wip. Raw used **0.66% more [+0.35, +1.01]** and the same SC build with no file used **0.58% more [+0.29, +0.87]**. Raw versus the SC build with no file measured +0.08% [−0.35, +0.51]. All 240 launches matched the held-out oracle and all 120 cache deployments appended zero TBs. Main lacks the board's configurable IRQ-count property, so its matched comparison appears only in the 168 MHz table. The experimental memory-call pass requires capture-time execution history supplied by its separate research runtime. The generic QEMU pin does not emit that history and SCOPT refused the optional pass. Default O4 completed with the generic pin.

**Two loader experiments remained inconclusive.** Passing the lookup key by pointer shortened the compiled hash lookup from 581 to 532 bytes. With the descriptor member as its pointer argument, the hash function executed 5,893,384 instructions over 58,924 fixed-clock lookups, up from 5,716,612. Passing the incoming state address instead gave 5,480,916. These changes concern four or fewer host instructions per lookup and gave no repeatable overall CPU improvement. Independently aligning the no-file helper to a cache line moved it by 32 bytes. An initial −0.83% [−1.70, −0.14] in Compute became −0.05% [−0.91, +0.83] over 144 fresh blocks. Separately trained Libbench caches with this alignment changed raw CPU by +0.02% [−0.22, +0.25] and O4 CPU by +0.06% [−0.18, +0.30]. The QEMU pin stayed at `3ecddb2a`.

The data identify separate cohorts by study name. `regular` and `fixed` compare the catalog link to a bare build. `pointer`, `line` and `confirm` are no-file diagnostics. `warm` is the Libbench alignment check. `plugin` and `release` are the two plugin comparisons. `production`, `spec` and `specrepeat` use the release plugin on Compute. `coldfixture` uses the single cold capture and 25 MHz board. Positive blocks enter the paired estimates. Intervals resample complete blocks within core and input. [Individual launches and restore probes](2026-12-16-compute-plugin-and-loader.csv) · [Release plugin build](../../../docs/Building.md#release-build) · [Ordinary FreeRTOS capture and optimization driver](../experiments/o4_fixed_point/ordinary.py)
