# Packet throughput after O4-r7

On the FreeRTOS Packet firmware, offline reuse of one address translation improved useful throughput **1.28%** over full scopt O4-r7 on the reference runtime (paired 95% interval **0.84–1.54%**). The comparison includes the normal helper inliner, TB chaining and WHOPR on both sides. This is an incremental scopt result on the same guest ELF. The [six-workload pipeline comparison](2026-12-05-six-stages.md) uses a different baseline.

## Why the helper fixed point gained so little

One exact call-site profile counted 30,212,107 calls in the captured training replay. The default inliner embedded two shift sites accounting for 45,854 calls (0.15%). Both replacements executed during a diagnostic replay, one in a public TB and one in a private region. Turning off host-helper inlining while preserving the rest of O4 changed throughput +0.01% [−0.36%, +0.33%]. The compiler converged in two rounds.

The admission receipts assign 29,030,054 calls to unsupported root lowering, 1,124,427 to unsupported recovery, and only 11,772 to sites outside the hot-site selection. The largest original helper, `helper_lookup_tb_ptr`, accounted for 26,013,767 calls (86.10%) **before** downstream TB chaining. That counter measures calls in the captured input to scopt. It cannot rank CPU time in the final linked cache. Further fixed-point rounds on the same unchanged representations discover no new bodies.

We also sampled the executing vCPU's instruction pointer between the guest markers in six ordinary warm-cache runs and six full O4-r7 runs on the reference runtime. A separate debugger process interrupted execution at randomized intervals and read the original marker thread's PC. All result words matched. The samples exclude startup and are outside the timing experiments. The lookup helper itself held **1,059/5,257 samples (20.1%)** in the ordinary warm cache and **202/3,190 (6.3%)** after O4. In the latter, **1,758 (55.1%)** landed in generated code, including **766 (24.0% of all samples)** in the guest CRC routine. The QEMU interrupt controller's `nvic_recompute_state` held another 340 samples (10.7%). It scans the board's configured interrupt vectors. These are instruction-pointer shares. Neither number counts eliminated lookups or includes time in a symbol's callees.

Resolving immutable helper jump tables increased coverage to eleven sites and 1,494,812 training calls. Seven BASEPRI writes, a PSP write and a PSP read became eligible. The nine new switch sites all executed inside the measured guest window. The emitted bodies totaled 4,090 bytes across the eleven sites, against 220 bytes across the two baseline sites. BASEPRI writes still invoked a second helper, `helper_rebuild_hflags_m32_newel`. In twelve sampled calls across five return PCs this rebuild executed 200 host instructions each time. Both CPU flag words retained their entry values in those samples. Other CPU states and MMIO can change the required values.

| Change to the reference O4 configuration | Paired Packet throughput | What the comparison establishes |
|---|---:|---|
| Resolve helper switches with the synthetic return sequence | −3.34% [−3.46%, −3.01%] | Constant folding removed 42 branches across the emitted bodies. The hot helper paths still performed frame setup, returns and shared state work. |
| Use a native CALL for the same switch bodies | −0.61% [−0.87%, −0.29%] | Restoring a matched CALL/RET improved throughput **2.60%** against the synthetic return. The residual difference from r7 includes code placement and remaining helper work. |
| Prove the private return and jump directly to its continuation | −0.44% [−1.10%, +0.51%] | The PSP read passed the stack-word proof. Stores on the write paths could alias the return word. The retained coverage was too small to establish a Packet gain. |
| Remove proven-dead scratch-register clears | −0.05% [−0.63%, +0.28%] vs the switch configuration | The following shared hflags call kept most register values conservatively live. The compiler removed 40 emitted bytes across all sites. |
| Thread private conditional branches | +0.15% [−0.26%, +0.69%] | The branch bypasses an intermediate jump. Every address translation and data load still executes. The duplicate baseline differed by −0.34% in this screen. |
| Elide flag rebuilds only at statically admitted public sites, diagnostic | −0.02% [−0.52%, +0.37%] | Fourteen sites qualified. The hot callers have earlier guest memory accesses whose slow paths can affect machine state. |

These screens used one separate 28,560-packet input. A deliberately unrestricted diagnostic that skipped the rebuild across public and private callers improved throughput **1.41%** [1.11%, 1.95%] on that input. It estimates the opportunity for that placement and input. It cannot preserve all legal CPU states and was excluded from the compiler.

## What improved throughput

The CRC loop branches after a signed halfword read. Both successors then read the same address as an unsigned halfword. Full O4 had already inlined the guest blocks. The host code still performed a second TLB lookup despite the known address, access mode and uninterrupted path. The opt-in compiler pass uses the first successful translation's addend for the second load. Both guest memory operations still execute. If the first access takes the slow path, the continuation performs the complete second lookup. All proof and selection happen offline.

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

In the first 12 four-arm blocks, read forwarding improved the point estimate **0.84% [−0.32%, +1.29%]** over O4-r7 and **1.14% [+0.35%, +1.52%]** over the control with the original lookup restored at identical layout. The duplicate r7 measured −0.45% [−1.38%, +0.64%]. Several final-2 runs on different arms took 1.32–2.03 seconds against the usual 1.12–1.16. The first run retained all samples. Its host monitor recorded bursts of activity on the sibling CPU, without enough information to assign those bursts to individual trials.

On separate, catalog-enabled FirmBOLT Kernbench and Libbench captures, the pass found zero qualifying pairs in both compiler rounds. Both caches were byte-for-byte identical to their respective r7 builds (SHA-256 prefixes `6013db224276` and `873a2a8f9f70`). There is no changed runtime code to time on either capture.

An independent confirmation used 24 balanced blocks, three inputs, four arms, and a prespecified whole-block estimator. All 288 guest outputs matched. Read forwarding improved full O4-r7 throughput **1.27% [1.01%, 1.64%]**, and **1.48% [1.13%, 1.96%]** relative to the same-layout control. The duplicate r7 measured **+0.09% [−0.20%, +0.48%]**. Per-input changes were +1.46%, +0.99%, and +1.66%. The baseline and candidate median sums were 3,458.31 ms and 3,408.96 ms. Per-process sibling-CPU activity peaked at 45% and correlated with elapsed time in this repeat. All samples contribute to both independent estimates.

This confirmation and the identical-cache controls qualified read forwarding for the moving O4 preset. `scopt optimize -O4` now selects **O4-r8**. On the catalog-enabled Packet capture that exact command automatically selected the linked helper catalog and reproduced the measured read-forwarding cache byte-for-byte (`6d5cf9f31138affb9160b22d4f9abe8f43b7bf669a976379027a326b51aee55d`). The helper switch, return, scratch-clear and branch-threading options remain individually selectable experiments.
