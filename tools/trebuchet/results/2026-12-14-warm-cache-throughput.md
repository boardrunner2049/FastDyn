# scopt O4 versus ordinary warm FastDyn

**Default scopt O4 beats genuine ordinary warm FastDyn on all six measured FreeRTOS configurations using the repaired QEMU.** Compute had lost 0.89% on the earlier runtime. Fixing its host-PC recovery scan turned that loss into a 10.12% gain with the default private regions enabled. Each pair used the same QEMU, guest ELF and final input. [QEMU change](https://github.com/boardrunner2049/qemu/commit/0a4e56b6e216357ba1e800a03f719aabd9b4ae04)

On the five-waypoint ArduCopter mission, default O4 measured **−0.80% [−5.52%, +4.15%]** against ordinary warm across six paired flights per arm. The aggregate throughput difference is unresolved. [Mission results and readiness sensitivity](#default-o4-versus-ordinary-warm-on-the-arducopter-mission)

A separate six-block ArduCopter comparison with all 24 flights ready before AUTO measured default O4 at **+0.70% [−0.60%, +2.02%]** versus ordinary warm. The helper-wrapper folding configuration gained **0.86% [0.09%, 1.64%]** versus ordinary warm. Its incremental gain over default O4 was **0.16% [−1.55%, +1.90%]**. [Four configurations and per-task results](2026-12-14-arducopter-lookup-reduction.md#paired-task-throughput-on-the-release-qemu)

| Firmware configuration | Default O4 throughput gain | Paired 95% interval | Blocks |
|---|---:|---:|---:|
| Compute with FastDyn plugin | 10.12% | 8.61% to 12.53% | 8 |
| Fwbench | 8.04% | 6.91% to 8.18% | 8 |
| Algobench | 16.95% | 15.25% to 25.50% | 8 |
| Packet | 22.18% | 20.54% to 22.99% | 10 |
| Kernbench | 23.61% | 22.68% to 24.21% | 10 |
| Libbench | 45.42% | 44.56% to 46.36% | 10 |

All 54 balanced blocks favored O4 on QEMU `4d77c0ed2464`. These 324 timed executions used three final inputs per workload and measured the time between guest work markers with counters disabled. Separate qualification checked actual cache restoration and O4 activation. Fwbench and Algobench report four result words per input. Each of the other four configurations reports 16. Every timed run matched its complete stock-QEMU output oracle. The measurements cover those inputs and firmware configurations. [Block sums](2026-12-14-warm-cache-blocks.csv)

## Earlier runtime and compiler controls

| Workload | Candidate | Reference | Throughput gain | Paired 95% interval | Blocks |
|---|---|---|---:|---:|---:|
| Compute with FastDyn plugin, earlier runtime | Default O4 | Ordinary warm | −0.89% | −1.50% to −0.55% | 8 |
| Compute with FastDyn plugin, earlier runtime | O4 with public TBs | Ordinary warm | **12.14%** | **11.97% to 13.10%** | 10 |
| Fwbench, earlier runtime | Default O4 | Ordinary warm | 6.33% | 5.60% to 6.98% | 8 |
| Algobench, earlier runtime | Default O4 | Ordinary warm | 16.31% | 15.90% to 16.71% | 8 |
| Packet | O4 | Ordinary warm | 23.83% | 23.46% to 24.16% | 10 |
| Kernbench | O4 | Ordinary warm | 23.14% | 22.30% to 24.00% | 12 |
| Libbench | O4 | Ordinary warm | 49.22% | 48.61% to 50.41% | 12 |
| Libbench | O4 | Ordinary warm with immutable firmware | 50.09% | 48.04% to 50.88% | 12 |
| Packet | O4 | Unedited sealed input to scopt | 18.72% | 18.32% to 19.08% | 12 |
| Libbench | O4 | Unedited sealed input to scopt | 39.94% | 38.85% to 40.86% | 12 |
| Libbench | Unedited sealed input to scopt | Ordinary warm with immutable firmware | 6.91% | 6.56% to 7.86% | 12 |
| Libbench | O4 with private regions enabled | Same O4 cache using public TBs | −6.33% | −6.93% to −3.38% | 12 |

Each block runs the same three final inputs on every arm in balanced order. The denominator is the time between the guest's START and DONE markers. Each timed run reproduced its complete stock-QEMU result. Compute returns 16 words. Fwbench and Algobench each return four. Those two workloads ran on both the earlier QEMU (`87f6fc688ca2`) and the repaired QEMU (`4d77c0ed2464`). Diagnostics on the repaired runtime activated 15 trusted regions per Fwbench input and two per Algobench input. The table reports the median ratio of the three-input block times with a percentile interval from resampling whole blocks. [Block sums](2026-12-14-warm-cache-blocks.csv)

## Fixing host-PC recovery in the runtime

On the earlier runtime we sampled the vCPU only between Compute’s guest markers, on one screening input repeated four times per arm. With private entry enabled, 511 of 4,797 samples landed in `tcg_supercache_host_lookup`. Disabling private entry on the same file left 484 of 4,707 samples in the function. With a physically public cache the count was 0 of 4,131. The old trusted lookup checked up to all 1,965 member ranges to decide whether a host PC was inside a private body. This cost was paid even when executing only public TBs.

All three cache modes actually translated the same eight guest PCs on that input. The trusted composite suppresses recording newly translated TBs, so counting appended records alone hid this. Before guest entry we also advanced the public cache’s scratch JIT allocator to the composite’s next free address and confirmed the eight host code addresses now matched. Across eight balanced blocks and three screening inputs, relocating those TBs changed public throughput by **+0.06% [−0.37%, +0.24%]**. The relocated public cache still beat the routing-disabled composite by **12.62% [12.13%, 13.27%]**.

The loader now computes the minimum and exclusive end of all validated private member code. A host PC outside that interval immediately returns from the private lookup. Inside, the runtime checks the original member boundaries and applies the original recovery rules. The new code matched independent interval lookup in 67,200 checks, including reordered region IDs, prefixes and gaps. Direct probes of the rebuilt QEMU returned NULL for public addresses and prefix bytes, and produced identical fatal recovery diagnostics and region IDs at the first and last private body boundaries in both modes.

| Compute comparison on rebuilt QEMU | Inputs | Throughput gain | Paired 95% interval |
|---|---|---:|---:|
| Default O4 vs ordinary warm | Final | **10.12%** | **8.61% to 12.53%** |
| Default O4 vs original linear scan, identical file | Screening | **11.95%** | **11.39% to 12.47%** |
| Private entry bypassed, bounded vs original scan, identical file | Screening | **11.97%** | **11.79% to 12.10%** |
| Private entry bypassed vs enabled, bounded lookup, identical file | Screening | 2.82% | 0.21% to 3.10% |
| Physically public O4 vs composed O4, bounded lookup | Final | 2.74% | 2.11% to 2.97% |

The measured QEMU build accepted `QEMU_SC_V7_EXPERIMENT=linear-host-recovery` at guest launch. It widened the interval at setup so the same QEMU and cache perform the full scan. Each experiment used eight balanced blocks and all three inputs in its named split. Timings had statistics disabled. Separate qualification runs verified actual restores and optimized execution, and each timed run returned all 16 oracle words. The default-versus-ordinary comparison had 48 timed executions and all eight blocks favored O4. The compile command remained `scopt optimize -O4`. The rebuilt catalog-equipped QEMU was `4d77c0ed2464`, the ordinary cache was `b95508b0150d`, and the composed O4 cache was `b3da891d17dd`.

Private entry still has a measurable cost. On one screening input the bounded runtime recorded 818,204 trusted TB-chain probes inside the markers with private routing enabled and 1,404 with it bypassed. It also refused 408,622 incoming chains to trusted destinations across the complete routed run. Bypassing routing alone reproduced a gain close to the remaining public-only advantage. [Block sums](2026-12-14-warm-cache-blocks.csv)

On the rebuilt FirmBOLT Kernbench and Libbench guests we also toggled only `linear-host-recovery` on the identical compiled files, checked the complete outputs and trusted activation, and timed eight balanced blocks each. Bounded recovery changed Kernbench throughput by **+0.33% [−0.01%, +0.54%]** and Libbench by **−0.01% [−0.51%, +0.27%]**. Both intervals include parity. The scan control isolates a large effect on Compute. It does not explain the difference between Libbench’s ordinary-warm comparison on two different QEMU builds.

## Diagnosing the earlier Compute regression

Compute ran a plugin-instrumented firmware with SHA-256 prefix `0ece0a4941a3`. The two compiler receipts contain the same three helper inlines, six return specializations, 104 return-chain edits, and 148 static-chain edits. Their native-stage output snapshot is identical. The default compiler also emitted 33 private firmware regions. The comparison build omitted just the final `firmware-inline` stage and physically emitted the optimized public TBs. The production command `scopt optimize -O4 --disable firmware-inline` reproduced the measured cache byte for byte (SHA-256 `838155a96f1fe0c69f5b0e124a9f73c9f3d65ccb0fc279e0ec41a72faaf3817a`). It added no hot-path test. On three separate screening inputs, the public build improved throughput **15.85% [14.93%, 16.54%]** over default O4. The direct 12.14% comparison used three independent final inputs. These are two different comparisons.

The 33 regions contained 1,965 private copies of 580 distinct source TBs. An additional experiment bypassed region entry on the **identical full O4 file**. Throughput increased **2.13% [1.58%, 2.74%]** on screening inputs. On one input, the runtime's trusted-TB-chain probes between the guest markers fell from 818,892 to 1,404 and private region entries fell from 1,010 to zero. Physically emitting the public-only cache gained more than this routing switch. All 1,091 public TB records, including 546,568 bytes of native instructions, were byte-identical across the emitted public and composite files. For every screening input the two public paths reported the same 253 public slots, 226 activations and one armed semantic link, and both installed zero direct BL links. The routing-disabled composite still loaded the private-region extension and made roughly 1,400 trusted-chain probes in the work window. The physically public build loaded no such extension and made zero of those probes. A direct eight-block comparison on the same three screening inputs put the physically public file **12.47% [12.12%, 12.84%]** ahead of the composite with routing disabled. The later host-PC recovery and placement experiments above isolate the main remaining expense.

We also tested a compiler correction that priced existing public lookup chains and recoverable private exits. The original model treated 32 of 33 chosen regions as unchainable even though the linker gave all 33 private descriptors and produced 284 armable exit slots. The revised model agreed with the linker on all 36 regions it chose. It nevertheless sent execution into private code far more often and lost **3.08% [2.54%, 3.79%]** against default O4 on the screening inputs. Correctly predicting which branches can chain does not predict how long the resulting code takes. We kept this model out of the production preset.

The Compute, Fwbench and Algobench runs exposed a separate startup failure on this catalog-equipped FastDyn binary. Cached native code included the absolute address of a plugin callback. Even with ASLR disabled, some fresh processes mapped the plugin elsewhere. For the earlier throughput comparisons on QEMU `87f6fc688ca2`, the runner paused QEMU before guest entry, checked the actual plugin mapping and started the guest only when it matched the capture. All measured processes ran the guest on the assigned CPU. The timing numbers characterize compatible deployments. They exclude failed placements and startup time. [Plugin mapping race and startup fix](2026-12-03-supercache-plugin-layout.md)

## Offline cache selection on Compute

The `scopt tune-warm --ordinary-replay replay.json` campaign used QEMU `f7eaac73274e`, which had stable plugin placement and the original linear host-PC recovery. It selected `scopt optimize -O4 --disable firmware-inline`. Throughput improved **12.23%** over ordinary warm, the geometric mean of the three independent confirmation medians. The **10.12%** default O4 result above used the later host-PC range repair and a separate campaign.

We also ran the selector on that earlier runtime with default O4 as its only candidate. Across 12 pairs per input, default O4 won 3, 3 and 5 pairs, with median throughput changes of **−0.49%, −0.39% and −0.19%**. The selector kept the genuine ordinary cache. Since both arms would have replayed the same file in the same mode, it recorded zero confirmation timing pairs. Three fresh deployments then reproduced all 16 expected words each, verified the original 1,091-record prefix and appended 9, 8 and 8 new records. Direct BL, helper specialization, trusted mode and immutable restore were off in these ordinary launches. This exercises a fallback to baseline throughput.

| Phase and candidate vs ordinary warm | Input 1 gain (wins, p) | Input 2 gain (wins, p) | Input 3 gain (wins, p) |
|---|---:|---:|---:|
| Training, default O4 | −0.12% (5, 0.8788) | −0.16% (5, 0.8788) | +0.02% (6, 0.7273) |
| Training, O4 with public TBs | +13.32% (11, 0.007576) | +13.00% (12, 0.001082) | +13.98% (12, 0.001082) |
| Confirmation, O4 with public TBs | **+12.04%** (12, 0.001082) | **+12.39%** (12, 0.001082) | **+12.26%** (12, 0.001082) |

For each input, the percentage is the 50th percentile of 12 paired ratios of ordinary to candidate marker time. Run order was balanced, with six pairs per order and one discarded warmup per arm. Reported p-values use the one-sided exact balanced-order test on pairwise wins. Training ranked candidates by their lowest per-input median. Confirmation required a median above one, a majority of wins and p ≤ 0.05 on each of three new inputs. The public artifact won all 36 confirmation pairs. The CSV sums the three confirmation inputs at each pair index for inspection. [Confirmation block sums](2026-12-14-warm-cache-blocks.csv)

All arms used the same Compute firmware (`0ece0a4941a3`), plugin (`d5a32613e99f`) and QEMU. Ordinary warm replayed its captured generic helpers with direct-BL, trusted and immutable modes disabled. Both O4 candidates replayed with direct-BL, specialized helpers, trusted and immutable modes enabled. All three used stable plugin placement and allowed JIT fallback. Each trial started from a fresh copy, preserved the complete original 1,091-record cache, reproduced the 16 stock result words and recorded positive restores inside the Compute markers. Restore counting was enabled in both timed arms. On the three confirmation inputs both arms appended respectively 9, 8 and 8 TB records. A fresh `scopt deploy --selection` revalidated the paired campaign. The deployed artifact then ran the first confirmation input with its measured settings, preserved the starting cache, appended nine records and reproduced all 16 words. [Ordinary-replay command and receipt format](../../scopt/docs/workflow.md#ordinary-caches-that-can-translate-missing-tbs)

An initial run on QEMU `87f6fc688ca2` passed both discarded warmups. Its ordinary control then exited on SIGSEGV before the first timed guest marker. The selector stopped with `warm_control_invalid`. That process did not record its plugin load address. This build had the callback-address placement race described above. For the completed campaign we rebuilt the same catalog with the startup fix and recaptured all three caches. [Plugin mapping investigation](2026-12-03-supercache-plugin-layout.md)

### Offline selection on the pinned runtime

On QEMU `4d77c0ed2464`, default O4 passed the ranking test on all three Compute inputs. O4 with public TBs had the highest minimum per-input gain, **13.40%**, and advanced to confirmation. This campaign reused the preceding selector’s six inputs. The three ranking inputs and three confirmation inputs were disjoint, and all six were separate from cache training.

| Phase and candidate vs ordinary warm | Input 1 | Input 2 | Input 3 |
|---|---:|---:|---:|
| Ranking, default O4 | +9.58% | +10.19% | +10.43% |
| Ranking, O4 with public TBs | +14.37% | +13.40% | +13.89% |
| Confirmation, O4 with public TBs | **+12.11%** | **+12.01%** | **+11.37%** |

The public artifact won all 12 pairs on each confirmation input (one-sided p = 0.001082 per input). The geometric mean of the three median throughput ratios gives an **11.83%** gain. All 234 ranking and confirmation launches preserved the starting 1,091 records, restored TBs inside the timed work and matched all 16 independent guest words. Both arms appended 9, 8 and 8 TBs on the respective confirmation inputs. [Confirmation block sums](2026-12-14-warm-cache-blocks.csv)

Ordinary warm used generic helpers with direct BL, trusted and immutable modes disabled, and checked guest bytes on every attempted restore. O4 replay enabled direct BL, helper specialization, trusted and immutable firmware modes. All arms used stable plugin placement and allowed JIT fallback. Three separate `scopt deploy --selection --check` deployments validated the selected public artifact (`6207fd3cb6ce`). Each `scopt rundir launch` reproduced the 16 words and append count for its confirmation input using those recorded modes. [Deployment workflow](../../scopt/docs/workflow.md#ordinary-caches-that-can-translate-missing-tbs)

## Where the gains came from

O4 uses LLVM-specialized helpers during translation on this QEMU. scopt then inlines eligible native call sites, applies inter-TB optimizations and links private firmware regions with WHOPR. A call site must execute during the timed work to affect throughput. In particular, the unedited sealed input already contains specialized helper calls. Comparing O4 with that input measures what the offline compiler adds.

On Libbench the native helper inliner made **zero** edits. The first compiler round emitted 35 return-chaining edits, 55 static TB-chaining edits and nine firmware regions. All nine regions activated on every diagnostic input. Ordinary warm, the sealed input, and O4 all performed zero new translations on those runs. The 39.94% gain over the sealed input therefore measures execution of the compiled cache after translation. It cannot be credited to new helper inlines or to avoiding translation.

Bypassing the nine private regions with `QEMU_SC_V7_EXPERIMENT=no-regions` kept the rest of the same compiled cache active. That public-TB path beat the unedited sealed source by **49.29% [48.88%, 50.06%]**. Routing through the private copies cost **6.33%** compared with that path. The loader created 878 private member descriptors and admitted 1,044 internal edges. One 493-member region accounted for 368 ms of the compiler's 409 ms predicted savings per training run. The experiment isolates the cost of routing through the private regions. The counters do not isolate a particular CPU instruction or cache miss.

On Packet the diagnostic O4 runs loaded 65 regions and recorded 64 region entries per input. Ordinary warm performed eight or nine new translations. O4 performed zero. Kernbench recorded 39 O4 region entries per input and both caches performed zero new translations. Comparing only the two O4 generations from the earlier helper experiment answers a different question. [Helper and read-forwarding ablations](2026-12-13-packet-helper-throughput.md)

## Scope and reproduction

The Packet guest SHA-256 begins `31d3ac5033c1`. This is the semihosting Packet fixture without a FastDyn plugin. Kernbench (`65e4b18ab1ed`) and Libbench (`2fff7b48a51c`) used FirmBOLT-generated guests and a FastDyn plugin, held fixed between arms, with a 25 MHz SysTick and 32 external interrupts. The earlier QEMU SHA-256 begins `87f6fc688ca2`. Packet and Libbench used the single `scopt optimize -O4` at FastDyn commit `b57a38be`. Kernbench used the previously qualified equivalent sealed configuration. All three O4 arms used four WHOPR partitions. [Packet preparation and replay](../experiments/packet_inlining/README.md)

The December 5 six-stage campaign used different guest and runtime configurations. Its Compute and ArduCopter point estimates favored ordinary warm. In a separate same-firmware ArduCopter comparison, ordinary warm beat scopt by 1.13% on completed callbacks per active host second. FreeRTOS results cannot establish performance on that mission. [Six-stage measurements and private-region ablation](2026-12-05-six-stages.md) · [Paired ArduCopter comparison](2026-11-30-arducopter-optimizer-fixes.md)

### ArduCopter host-PC recovery and helper inlining

Across six archived five-waypoint flights on QEMU `7477206939c2`, all 17 IRQ-safe regions activated (38 members). **Zero of 53,219 task-active vCPU instruction-pointer samples** landed in `tcg_supercache_host_lookup`, which contains the non-trusted safe-region member scan. The Compute runtime repair changed the separate trusted-region branch. On the newly captured immutable Courbet guest (`d40074bccdea`), the native inliner selected 24 executed sites. In the training profile those sites accounted for **1,383,336 of 398,580,391 dynamic helper calls (0.347%)**. This fraction measures call-site coverage. The default O4 compile of the 50,674-TB capture rejected the full candidate when `specialize-returns` exceeded its 600-second wall-time budget. The native stage had completed. Both the extended-deadline control and the corrected default build reused its verified output. The corrected cache completed its qualifying flight. The paired per-task results appear below. [Historical flight sampling](2026-12-01-scopt-runtime-bottlenecks.md) · [Additional context-sampling flights](2026-12-01-scopt-dispatch-opportunities.md)

### Why the Cortex-M4 return pass ran out of time

All 50,674 capture unit IDs matched the profile. There were 104,593,707 steady lookup hits between captured TBs. Of those, 52,072,252 came from TBs with one identifiable static lookup exit and 49,507,829 from TBs with one identifiable return lookup exit. The existing public continuation guard covers Cortex-M3. The Cortex-M4 translation key also depends on live floating-point context. At 32 static source TBs accounting for 854,353 lookup hits, the capture contained nonzero FP/MVE key bits. A training observation of matching source and target keys cannot prove the live key at dispatch.

The old pass discovered the architecture restriction only after constructing whole-snapshot return-edge and host-instruction analyses. On the native-spliced mission bundle, the early CPU check returns `unsupported_guest` at each of the four guarded pass entry points with zero return-edge requests. The change is offline and emits no added guest-path instructions. Other passes can still request the same analyses and perform unguarded TB-chaining. The 905 promoted direct-BL links in the warm capture count runtime link installations. They do not measure executions of either path.

On the unchanged native bodies, the public lookup-tail matcher recognized 4,969 static source TBs and 2,844 return source TBs with positive steady traffic. Those sources accounted for 62,144,242 hits. They reached the Cortex-M4 guard restriction. Whole-body native analysis pinned a further 2,610 static and 690 return source TBs accounting for 38,463,430 hits, commonly because it could not classify a write to CPU state. These observations quantify opportunities; a runtime speedup would require a sound transformation and measurement. The helper inliner's hot-site selector also found the traffic. Its unsupported-root category covered 259,426,509 dynamic helper calls, including 225,968,485 to `helper_lookup_tb_ptr`. Another 124,566,884 calls went through wrappers that would retain a shared call after inlining.

One frequent lookup has a confirmed guest-layout cause. In `constrain_value_line<float>`, the 32-bit Thumb `VCMPE.F32` at guest PC `0x084573fe` straddles a 1 KiB translation page. Its successor at `0x08457402` reads the comparison flags with `VMRS`. This edge accounted for 1,070,509 steady lookup hits. On the same QEMU a small, result-checked Cortex-M4 guest reproduced the two-page TB and the same 11 lookup-tail bytes. Moving those same instructions 14 bytes earlier put the comparison, flag read and conditional branch in one TB with two direct branch slots and zero lookup calls. Across the capture, 65 distinct single-instruction source TBs straddled a 1 KiB boundary and fell through to PC+4. They accounted for 1,763,187 steady hits. This exact compare/flag-read pair contributed 60.71% of that group. The other 64 sites have yet to be retranslated under a different layout. The existing `--chain-multi-bl` and `--chain-ram-bl` options emitted zero additional slots on this guest, so enabling them did not eliminate these transfers. This identifies a placement opportunity for FirmBOLT's emulation profile. The production firmware was held fixed throughout the timing study.

The more specialized memory-dependent public-chaining options also require capture-time execution-mode history, loader support and a reviewed runtime/board binding. The timed Courbet executable lacks the contract marker. Neither its cold capture nor its warm extension records the required history. The repository contains the optional QEMU patch for both producer and loader. It applied cleanly in a scratch index against the current QEMU pin, but this Courbet board/plugin binding still lacks review. The earlier Compute and Kernbench coverage results use the patched contract. [Memory-specialization implementation and qualification](../../scopt/docs/closed-memory-helpers.md)

With its deadline extended for diagnosis, the old `specialize-returns` took **653.927 s** to make zero edits. The corrected pass took **0.001984 s** with its normal 600 s deadline. Both runs replayed and checked the same previously completed native stage, byte-for-byte. The two compilers emitted **identical complete cache files** (SHA-256 `20bacbf5329336d4f025b95b6e384da38e9148ad3858310b9348b22d770b948e`) and identical edit digests for all eight stages. A third build ran the unmodified production `scopt optimize` CLI from commit `b063e2ca` on the original snapshot, with the default budgets and a fresh output store. It took 42 min 56 s from start to finish, rescanned all 50,674 TBs, passed manifest validation and produced the same complete cache bytes and all eight edit digests. The corrected cache contained 24 native helper inlines and 12 IRQ-safe regions from four WHOPR partitions. A qualification flight reached all five mission items and landed. Of 38 loaded member descriptors, 27 were prepared across 11 activated regions. The loader returned private entry descriptors on 91 of 40,274 source lookups. Those counters only observe the lookup path. One direct-BL conflict excluded 11 member copies and 11 internal links together. The 26 unique guest TBs in the eligible regions accounted for 5,902,925 of 1,073,124,475 steady training dispatches (0.55%). The flight did not record how often it subsequently executed private code.

The four-partition IRQ-safe WHOPR planner found 16,303 call sites. Of those, 58 failed capture requirements, 9,999 were outside observed loops, and 6,177 had fewer than 100,000 steady call-edge transfers. Of the 69 it selected, 12 could use existing direct slots and accounted for 2,324,771 steady call transfers. At the other 57 roots, the guest contained a direct `BL`, but the translated host exit still performed an indirect TB lookup. The planner lacked proof of the live Cortex-M4 destination context. Those roots accounted for 13,123,905 steady transfers. All 57 callers contained multiple guest instructions and none had an installed public jump slot to reuse. At 42 of them, a separate single-instruction TB starting at the final BL had a direct-call marker, but its evidence covers none of the preceding instructions. The existing multi-instruction pass could not prove the translation key at 52 roots, could not prove the outgoing PC/LR/I/O state at another three, and excluded two rewritten or private-source cases. No count or code-growth ceiling was binding. The optional private FP-context guard has a separate runtime/layout qualification and would introduce a runtime check.

Separately, an analysis fingerprint was inspecting the Python type of each scalar for dataclass fields. Bypassing that inspection for exact built-in scalar types reduced median hashing CPU time from 2.612 s to 2.179 s for 192 sampled mission TBs (16,157 host operations, six alternating pairs). Every per-TB fingerprint matched. This is compiler time; the per-task flight comparison measures runtime throughput.


### Default O4 versus ordinary warm on the ArduCopter mission

On the same FirmBOLT O4-emu firmware (`d40074bccdea`), QEMU (`5829863d744b`) and Courbet plant, **default IRQ-safe scopt O4 measured −0.80% [−5.52%, +4.15%]** against genuine ordinary warm. All 12 flights reached all five mission items and landed. The metric counts completed scheduler callbacks per active host second between AUTO and landing. Within each pair, both arms use the ordinary flight's callback counts as weights. The 82 tasks measured in every flight covered 99.9999% of ordinary callback time. The paired t interval uses the six block log ratios. [Per-task rates, counts and intervals](2026-12-14-arducopter-warm-cache-tasks.csv)

| Pair | O4 throughput change | Preflight GPS and estimator readiness |
|---|---:|---|
| 1 | −1.08% | Both ready |
| 2 | −9.45% | Ordinary ready, O4 timed out before recovering |
| 3 | +1.99% | Both ready |
| 4 | +0.62% | Both ready |
| 5 | +2.60% | Both ready |
| 6 | +1.05% | Both ready |

The second O4 flight proceeded after a 180-second preflight readiness timeout, then reached AUTO and landed. Its attitude-estimation task (`Copter::read_AHRS`) ran 4,553 times at 423.9 µs per call. The paired ordinary flight ran it 8,191 times at 341.6 µs per call. This task accounted for 9.66 percentage points of the pair's 10.44% extra fixed-work cost. Across the five pairs in which both flights reached readiness before AUTO, the O4 estimate was **+1.03% [−0.72%, +2.80%]**. This post-hoc sensitivity check keeps the original six-pair estimate visible. Neither estimate resolves the sign of the aggregate throughput change. Flight mode, the second largest task by baseline time, gained **1.12% [+0.19%, +2.06%]** across all six pairs.

A supplementary pair repeated the second block's cache modes and observer settings. Both pilots confirmed readiness, and O4 measured +0.63%. Across the six readiness-confirmed pairs, O4 measured **+0.96% [−0.37%, +2.31%]**. Keeping every original and supplementary pair gives **−0.60% [−4.45%, +3.41%]**.

The O4 cache enabled helper specialization, immutable restore and direct-call TB-chaining. Ordinary warm used generic helpers and the ordinary runtime modes. Across the timed flights, O4 installed 885–941 direct links per flight and performed zero guest-code hash checks. Ordinary warm installed zero links and performed 39,811–40,417 hash checks per flight. These whole-process counts include startup. Both used the same observer cadence and random seed within each pair. Minimum scheduler tick retention was 99.15%, and maximum vCPU run-queue wait was 0.54%. The benchmark now records the preflight GPS and estimator readiness result after the flight from its log. This preserves the timed path and distinguishes nominal and delayed initialization in future comparisons.

In six further paired flights, both arms replayed the exact same O4 cache with the same 12 regions loaded. The only change was `QEMU_SC_V7_EXPERIMENT=no-regions`. Both pilots confirmed GPS and estimator readiness in every pair. Disabling private routing changed fixed-mix throughput by **+0.20% [−0.83%, +1.24%]**. The qualification runs confirmed 91 successful private-entry lookups with routing enabled and zero with routing disabled. This control found no reproducible private-routing penalty large enough to explain the second primary pair's 9.45% loss.

A physical control compiled `-O4 --disable firmware-inline` on the same snapshot. It retained the 24 native helper inlines. All 50,674 public TB records, host-code bytes and search metadata matched the default cache, in identical order. It contained zero private regions. Against genuine ordinary warm, this public-only O4 cache measured **+0.37% [−0.39%, +1.13%]** across six pairs. All 12 flights confirmed readiness before AUTO, reached waypoint five and landed. Block changes were −0.35%, −0.45%, −0.03%, +0.89%, +1.11% and +1.04%. The public cache installed 875–916 direct links per flight and performed zero guest-code hash checks. A preliminary qualification using a relocated TOML had zero restores because the FastDyn frontend rejected the changed translation identity. That flight was excluded before timing. The successful qualification and all timed flights used the original frontend binding. [Public-cache per-task comparison](2026-12-14-arducopter-public-cache-tasks.csv)

### Where ArduCopter spends active callback time

A separate, readiness-confirmed flight per arm sampled randomized vCPU instruction pointers only inside scheduler callbacks between AUTO and landing. The lookup column including callees attributes samples in a QEMU callee to the lookup helper when the sampled stack establishes that call path. Private code including callees uses the same rule for a verified member of a WHOPR region.

| Replay | Active samples | In `helper_lookup_tb_ptr` | Lookup including callees | In private code | Private code including callees |
|---|---:|---:|---:|---:|---:|
| Ordinary warm | 8,095 | 34.38% | 40.73% | 0 | 0 |
| Default O4 | 8,110 | 33.87% | 40.26% | 21 | 63 |
| Default O4, private routing suppressed | 8,039 | 33.96% | 39.94% | 0 | 0 |
| Physically public O4 | 7,925 | 35.53% | 41.53% | 0 | 0 |

Lookup including callees occupied approximately **40%** of active samples on each arm. Nine private regions had direct execution witnesses on default O4. They and their callees accounted for **63 of 8,110 samples (0.78%)**. Neither disabling routing nor physically removing the private directory produced private-code samples. None of the four flights sampled `tcg_supercache_host_lookup`, the specific function repaired for Compute. These diagnostics locate active work. The paired flights provide the throughput estimates.
