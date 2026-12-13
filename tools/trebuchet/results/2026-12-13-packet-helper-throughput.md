# Packet and Kernbench throughput after O4-r7

Full scopt O4-r8 with the Cortex-M3 flag-rebuild helper improved useful throughput **1.77% on FreeRTOS Packet** (paired 95% interval **1.41–2.13%**) and **3.86% on Kernbench** (**3.70–3.95%**). Each baseline used the full 99-entry ordinary LLVM helper catalog, with O4-r7 on Packet and O4-r8 on Kernbench. Read forwarding found zero pairs on Kernbench. Both sides included the native helper inliner, TB chaining and WHOPR. Within each workload, the firmware and plugin stayed fixed and every timed run matched all 16 stock result words. The [six-workload pipeline comparison](2026-12-05-six-stages.md) uses stock FastDyn and stock QEMU baselines.

| Full-catalog Packet configuration | Throughput vs full O4-r7 | Paired 95% interval |
|---|---:|---:|
| O4-r8, ordinary catalog | +0.65% | +0.48% to +0.91% |
| O4-r7, add the model helper | +1.37% | +0.62% to +1.47% |
| O4-r8, add the model helper | **+1.77%** | **+1.41% to +2.13%** |
| Duplicate O4-r7 control | −0.14% | −0.36% to +0.08% |

The 20 randomized balanced Packet blocks each covered five arms and three final inputs, for 300 timed runs. Median three-input time went from 3,399.63 ms to 3,338.21 ms. The combined change gained 1.94%, 1.91% and 1.85% on the individual inputs. At fixed O4-r8, adding the model helper gained **1.14% [0.74%, 1.43%]**. At fixed model catalog, enabling read forwarding gained **0.64% [0.26%, 0.81%]**. The interaction's interval included parity. Every arm activated the optimized cache and had 64 region entries for each input. Throughput estimates use the median of the within-block baseline-to-candidate time ratios for a fixed amount of guest work. Confidence intervals resample complete blocks. [Three-input time sums per arm and block](2026-12-13-scopt-throughput-blocks.csv)

## Why the helper fixed point gained so little

One exact call-site profile counted 30,212,107 calls in the captured training replay. The default inliner embedded two shift sites accounting for 45,854 calls (0.15%). Both replacements executed during a diagnostic replay, one in a public TB and one in a private region. Turning off host-helper inlining while preserving the rest of O4 changed throughput +0.01% [−0.36%, +0.33%]. The compiler converged in two rounds.

The admission receipts assign 29,030,054 calls to unsupported root lowering, 1,124,427 to unsupported recovery, and only 11,772 to sites outside the hot-site selection. The largest original helper, `helper_lookup_tb_ptr`, accounted for 26,013,767 calls (86.10%) **before** downstream TB chaining. That counter measures calls in the captured input to scopt. It cannot rank CPU time in the final linked cache. Further fixed-point rounds on the same unchanged representations discover no new bodies.

We also sampled the executing vCPU's instruction pointer between the guest markers in six ordinary warm-cache runs and six full O4-r7 runs on the reference runtime. A separate debugger process interrupted execution at randomized intervals and read the original marker thread's PC. All result words matched. The samples exclude startup and are outside the timing experiments. The lookup helper itself held **1,059/5,257 samples (20.1%)** in the ordinary warm cache and **202/3,190 (6.3%)** after O4. In the latter, **1,758 (55.1%)** landed in generated code, including **766 (24.0% of all samples)** in the guest CRC routine. The QEMU interrupt controller's `nvic_recompute_state` held another 340 samples (10.7%). It scans the board's configured interrupt vectors. These are instruction-pointer shares. Neither number counts eliminated lookups or includes time in a symbol's callees.

Resolving immutable helper jump tables increased coverage to eleven sites and 1,494,812 training calls. Seven BASEPRI writes, a PSP write and a PSP read became eligible. The nine new switch sites all executed inside the measured guest window. The emitted bodies totaled 4,090 bytes across the eleven sites, against 220 bytes across the two baseline sites. BASEPRI writes still invoked a second helper, `helper_rebuild_hflags_m32_newel`. In twelve sampled calls across five return PCs this rebuild executed 200 host instructions each time. Both CPU flag words retained their entry values in those samples. Other CPU states and MMIO can change the required values.

| Change to the reference O4 configuration | Paired Packet throughput | What the comparison establishes |
|---|---:|---|
| Resolve helper switches with the synthetic return sequence | −3.34% [−3.46%, −3.01%] | Constant folding removed 42 branches across the emitted bodies. The hot helper paths still performed frame setup, returns and shared state work. |
| Use a native CALL for the same switch bodies | −0.61% [−0.87%, −0.29%] | Restoring a matched CALL/RET improved throughput **2.60%** against the synthetic return. The residual difference from r7 includes code placement and remaining helper work. |
| Prove the private return and jump directly to its continuation | −0.44% [−1.09%, +0.51%] | The PSP read passed the stack-word proof. Stores on the write paths could alias the return word. The retained coverage was too small to establish a Packet gain. |
| Remove proven-dead scratch-register clears | −0.05% [−0.63%, +0.28%] vs the switch configuration | The following shared hflags call kept most register values conservatively live. The compiler removed 40 emitted bytes across all sites. |
| Thread private conditional branches | +0.15% [−0.26%, +0.69%] | The branch bypasses an intermediate jump. Every address translation and data load still executes. The duplicate baseline differed by −0.34% in this screen. |
| Elide flag rebuilds only at statically admitted public sites, diagnostic | −0.02% [−0.52%, +0.37%] | Fourteen sites qualified. The hot callers have earlier guest memory accesses whose slow paths can affect machine state. |

These screens used one separate 28,560-packet input. A deliberately unrestricted diagnostic that skipped the rebuild across public and private callers improved throughput **1.41%** [1.10%, 1.95%] on that input. It estimates the opportunity for that placement and input. It cannot preserve all legal CPU states and was excluded from the compiler.

## What improved throughput

The CRC loop branches after a signed halfword read. Both successors then read the same address as an unsigned halfword. Full O4 had already inlined the guest blocks. The host code still performed a second TLB lookup despite the known address, access mode and uninterrupted path. The compiler pass uses the first successful translation's addend for the second load. Both guest memory operations still execute. If the first access takes the slow path, the continuation performs the complete second lookup. All proof and selection happen offline.

Three private CRC contexts qualified, each with two successors. All six fast continuations executed during qualification. The next compiler round found zero additional pairs. Six hundred differential cases covered RAM hits, different values on successive MMIO reads, and refill. Guest registers, flags and original recovery addresses matched the baseline.

| Reference-runtime result | Paired throughput change | 95% interval |
|---|---:|---:|
| Final input 1, 30,254 packets | +1.29% | +1.09% to +1.99% |
| Final input 2, 30,352 packets | +1.09% | +0.02% to +1.24% |
| Final input 3, 30,310 packets | +1.32% | +0.84% to +1.72% |
| Three-input fixed mix vs full O4-r7 | **+1.28%** | **+0.84% to +1.54%** |
| Same candidate vs a control with identical layout and original second lookup | **+1.04%** | **+0.67% to +1.17%** |
| Duplicate O4-r7 vs baseline O4-r7 | +0.11% | −0.40% to +0.32% |

The three inputs took a median 3,453.04 ms per block on O4-r7 and 3,418.36 ms with read forwarding. The reported estimator uses within-block ratios. Each of 12 balanced, randomized blocks included all four arms and all three inputs, giving 144 warm executions. All 16 guest result words matched the stock-QEMU oracle. Timing covered the guest's START-to-DONE interval. Qualification and diagnostic counters ran separately.

The guest ELF SHA-256 was `31d3ac5033c12d116ac203ebd5c40beaaae51259b5241994575fc05e5eb4d614`. The reference FastDyn QEMU SHA-256 was `7e40ae4dbadd67c7d8d83971feb5b8f45631fe72f44036a3af440d93dde25249`. This executable supports sealed firmware regions and has no linked LLVM helper catalog. The two final cache hashes were `120babaed91dda2ff002eb179fa7cd0f261bc7b2006174791748729dfa97da15` and `222af17d951e2d65d102c80c77a69da979366bc3b969712fab132ee4135ff403`.

The preset is `O4-private-reads` and the underlying option is `firmware-inline.private_read_forwarding`. [Reproduce the experiment](../experiments/packet_inlining/README.md) · [Compiler configuration and proof boundaries](../../scopt/docs/O4.md#private-read-translation-reuse)

## With the LLVM helper catalog enabled

We repeated capture, exact profiling, WHOPR compilation and qualification on QEMU `3c8cbe3925ae582ba9cf88e64cab22ebb07be6db18ee94d9f82852c2fcb8e298`. Both arms enabled `--helper-spec`. This runtime contains 99 variants and selected 20 on one diagnostic training input. Four native inlines reached the timed window, two shift sites and two already-specialized PSP sites, accounting for 193,364 calls in the training replay. Both builds considered 8,378 private members. The read candidate again emitted six continuations, all six executed, and all 16 output words matched.

Disabling just the native helper-inlining stage on that same catalog-enabled capture gives a different answer from the older reference runtime. Full r7 with the four inlines processed the three final inputs **0.75% faster [+0.24%, +3.28%]** than r7 with host inlining disabled. The duplicate disabled control measured −0.08% [−0.78%, +1.23%]. All 108 warm executions across 12 balanced blocks matched. Both arms kept 65 firmware regions and the same counts of downstream scalar and TB-chaining edits. The four sites represented **0.68%** of the 28,569,429 originally measured helper calls.

In the first 12 four-arm blocks, read forwarding improved the point estimate **0.84% [−0.32%, +1.29%]** over O4-r7 and **1.14% [+0.35%, +1.52%]** over the control with the original lookup restored at identical layout. The duplicate r7 measured −0.45% [−1.38%, +0.64%]. Several final-2 runs on different arms took 1.32–2.03 seconds against the usual 1.12–1.16. The first run retained all samples. Its host monitor recorded bursts of activity on the sibling CPU, without enough information to assign those bursts to individual trials.

On separate, catalog-enabled FirmBOLT Kernbench and Libbench captures, the pass found zero qualifying pairs in both compiler rounds. Both caches were byte-for-byte identical to their respective r7 builds (SHA-256 prefixes `6013db224276` and `873a2a8f9f70`). There is no changed runtime code to time on either capture.

An independent confirmation used 24 balanced blocks, three inputs, four arms, and a prespecified whole-block estimator. All 288 guest outputs matched. Read forwarding improved full O4-r7 throughput **1.27% [1.01%, 1.64%]**, and **1.48% [1.13%, 1.96%]** relative to the same-layout control. The duplicate r7 measured **+0.09% [−0.20%, +0.48%]**. Per-input changes were +1.46%, +0.99%, and +1.66%. The baseline and candidate median sums were 3,458.31 ms and 3,408.96 ms. Per-process sibling-CPU activity peaked at 45% and correlated with elapsed time in this repeat. All samples contribute to both independent estimates.

This confirmation and the identical-cache controls qualified read forwarding for the moving O4 preset. `scopt optimize -O4` now selects **O4-r8**. On the catalog-enabled Packet capture that exact command automatically selected the linked helper catalog and reproduced the measured read-forwarding cache byte-for-byte (`6d5cf9f31138affb9160b22d4f9abe8f43b7bf669a976379027a326b51aee55d`). The helper switch, return, scratch-clear and branch-threading options remain individually selectable experiments.

## Specializing the flag rebuild

The full system-register path needs the effects of `helper_rebuild_hflags_m32_newel`. Its only argument is the CPU environment pointer. The previous scalar catalog required at least one constant argument and could never select this helper, however frequently it executed. The Cortex-M3 model supplies an invariant the scalar calling convention does not express. The new `--helper-model cortex-m3` catalog option folds the verified CPU feature mask through the configured LLVM helper definitions and optimizes the reachable calls at O3. The emitted helper still reads live CPU and interrupt-controller state. QEMU checks the CPU model, feature mask and field offset at realization, outside the guest work window.

The product helper reproduced 12 combinations of flag values on 160 perturbed CPU and interrupt-controller states. An enabled Cortex-M4 was rejected during realization. The same Cortex-M4 completed with specialization disabled. The final binary comparison retained all **99** ordinary catalog objects, with their hashes verified in both arms. The treatment added the Cortex-M3 rebuild as entry 100. Both QEMUs emitted 30 ordinary specialized sites in a qualification run. The model image also emitted 13 rebuild sites. Both completed all 16 stock result words.

The scalar control and model QEMUs had SHA-256 prefixes `0fa632e5` and `87f6fc68`. Each has its own capture, matched three-input profile, CPU layout, helper-effect metadata and independently compiled O4 cache. At 12 training sites, the control recorded 1,148,666 generic rebuilds and the treatment recorded 1,160,004 model rebuilds. These whole-replay counts include startup and reflect different interrupt histories. An independent timed-window probe saw the generic and model functions entered from the same guest PC, `0x3070`, in their respective full r7 linked caches.

Before linking the complete catalogs, a diagnostic changed only the helper implementation on the reference runtime. Across 16 balanced four-arm blocks, the model improved held-out throughput **1.01% [+0.12%, +1.85%]** vs the original and **0.95% [+0.21%, +1.69%]** vs the relocated original at the same address. All 64 measured runs produced 28,560 packets and the same stock words. A separate component benchmark on the sampled state reduced time per rebuild from 9.75 ns to 5.30 ns. Both measurements use different denominators from a complete, linked O4 deployment. [Catalog construction and model admission](../../scopt/docs/helper-specialization.md)

On the production 100-entry image we also held the executable, input profile, O4-r7 cache layout, branch instructions and return addresses fixed. The diagnostic changed only the target addresses in 201 verified call slots, 26 public and 175 private. During the work window both arms reached the same 48 sites. Across 12 complete paired blocks on all three final inputs, selecting the model helper improved throughput **0.81% [+0.70%, +1.19%]** over the generic helper. A byte-identical duplicate of the model cache gained **1.06% [+0.99%, +1.13%]** against the same generic control. There was no debugger in the timed runs.

A second, deliberately smaller catalog compiled the same scalar shift entry for both runtimes. With 20 balanced blocks, three final inputs and 300 verified guest windows, the model plus read forwarding gained **1.94% [+1.63%, +2.31%]** over that scalar O4-r7 control. The model alone gained +0.67% [+0.40%, +0.94%]. Read forwarding on the scalar-only image measured −0.23% [−0.46%, +0.13%], close to the duplicate scalar control's −0.23% [−0.45%, +0.04%]. All six read continuations executed on both images. Read forwarding on the model image gained +1.17% [+1.00%, +1.49%]. The incremental effect differed between the two built images. Their independent training profiles and native layouts both changed. The same-image and same-layout experiments above isolate the helper body and the redundant lookup respectively.

## Kernbench and Libbench

On existing full-catalog FirmBOLT captures, the current `scopt helper-sites --helper-model cortex-m3` inventory admitted the environment-only signature at 27 sites each on Kernbench and Libbench. Eleven executed on the respective first training inputs. Kernbench made 3,017,046 calls, including 1,230,017 in `vPortEnterCritical` and 1,155,000 in `vPortExitCritical`. Libbench made 1,670 calls, including 824 at each of two tick-handler sites. These are whole-training-replay counts. Libbench has no new model throughput measurement.

Fresh Kernbench runs used the same FirmBOLT ELF (SHA-256 prefix `65e4b18a`), FastDyn plugin, 25 MHz SysTick and 32 external interrupts. Both optimized caches recorded three native host edits, 40 firmware-region edits and zero forwarded reads. Both entered the generic or specialized helper during the guest work window from the same private `vPortEnterCritical` instruction at guest PC `0x112a8`. The two training replays recorded 3,017,066 and 3,017,038 rebuilds. Fourteen additional timer interrupts in the control explain the difference of 28 rebuilds.

In 12 balanced blocks, each of three final inputs completed 90,000 guest work units per run. All 108 runs matched the stock outputs. Adding the Cortex-M3 helper to full O4 improved useful throughput **3.86% [3.70%, 3.95%]**. The three input estimates were +3.92%, +3.74% and +3.84%. The duplicate ordinary control measured −0.09% [−0.22%, +0.29%]. The median summed time inside the guest markers fell from 3,044.58 ms to 2,933.26 ms. Both arms used O4-r8. Its read-forwarding pass found zero pairs here.

A second comparison kept the same executable, cache layout and call instructions. The only edits selected the helper target in 27 public and 75 private slots. All 108 runs again matched every result word. The model helper improved throughput **2.43% [2.34%, 2.56%]**. It won in all 12 blocks. The duplicate generic control measured +0.07% [−0.15%, +0.28%]. This isolates a gain from the helper body. The larger 3.86% deployment estimate also includes independent training and code placement. Their individual effects are unmeasured.

## Validation

The scopt unit suite finished with 2,590 passes, 494 skips and 24 failures in the LLVM test environment. Each of the same 24 failing tests also failed on the starting commit `dd2205ca` under the same configuration. The guest correctness and timed comparisons above use the actual linked QEMUs and sealed caches.
