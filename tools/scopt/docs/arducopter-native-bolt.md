# Native BOLT passes on ArduCopter WHOPR

**Keep the one-block idle-loop rewrite as the production selection for this mission.** No speed-oriented addition cleared the independent WHOPR selection. The highest confirmation point estimate was **ReorderFunctions** at **1.0004× (0.9935–1.0074)** over WHOPR on the 100-simulated-second window. Its launch-to-landing ratio was **0.9979× (0.9842–1.0118)**.

The inventory covers all **53** distinct classes registered by the LLVM BOLT 20.1.8 ELF pass manager. Fourteen classes produced a distinct runtime experiment and were timed, including instrumentation and retpolines. Nine other classes produced byte-identical caches. The remaining 30 required a different input or host architecture, supplied diagnostics, or ran as part of linking. The native generator reproduced the published WHOPR baseline and all 29 candidate outputs byte for byte. [Pinned upstream registry](https://github.com/llvm/llvm-project/blob/87f0227cb601/bolt/lib/Rewrite/BinaryPassManager.cpp#L350-L549)

## Baseline and timing

This was the Courbet STM32F427 ArduCopter 4.6.2 rehost. Each trial ran the Cortex-M4 firmware with single-threaded TCG, the FMI 3 plant, the 1 ms IRQ 66 timer, instruction-counted time at shift 5, MAVProxy and the full AUTO mission. The acceptance checks required successful upload, arming, synchronized plant ticks, at least 10 m altitude, mission item 5, confirmed landing and a clean exit.

WHOPR started with the previous winning 32,001-TB cache, which rewrites the busy `__idle_thread` entry. The new profile matched that exact snapshot. Four partitions selected direct hot-loop call roots with at least 100,000 calls. The port retains IRQ polling, instruction counts, guest recovery and FastDyn callbacks. Unsupported dynamic edges return through QEMU. The original price policy rejected every region after those side exits were represented. We turned off its price gate to measure an active WHOPR reference. This is an experimental policy choice. Packaged sealed O4 requires a different timing contract.

The four original port pairs measured **0.9665× (0.8964–1.0420)** for WHOPR over one-block on the fixed window and **0.9604× (0.8651–1.0663)** to landing. Median launch-to-landing times were **37.65 s** for one-block and **38.28 s** for WHOPR. The confirmation blocks also included one-block. In the earlier campaign, the cache-disabled FastDyn QEMU median was 50.02 s and one-block was 37.23 s. The native-pass ratios here use contemporaneous WHOPR flights. [Mission setup and prior comparisons](arducopter-mission.md)

The WHOPR image had 12 regions and 55 members. An independent diagnostic completed the flight, reached 15 m and landed. QEMU recorded 12 safe activations, 104,449 successful region-entry lookups, zero dependency refusals and zero trusted activations. The runtime counter measures successful lookup returns. Two separate flights sampled the vCPU instruction pointer during flight and found instructions executing in private members.

All **148** timed launches passed the mission checks. We ran one flight at a time with CPU affinity 6–9, ASLR disabled and a fresh sparse copy of the selected cache, its matching FastDyn manifest, and fresh RAM. Timings exclude staging. Each randomized block contains one launch of each compared arm and its own WHOPR reference. All speed arms run without profiling or QEMU statistics. Three within-block profiler comparisons use the same WHOPR cache with and without dispatch instrumentation. The screen used four blocks per group. The eight new confirmation blocks tested the two highest fixed-window screen ratios and the largest regression among speed candidates, plus WHOPR and one-block.

The primary metric is host wall time for simulation seconds 40–140, interpolated between FMI telemetry samples. Launch-to-landing includes startup and ground-station coordination. Ratios above 1.0 favor the candidate. Each result is the geometric mean of within-block reference time divided by candidate time. Parentheses give two-sided 95% Student-t intervals on the paired log ratios. The intervals describe repeatability on this mission and host. Candidate selection also required a positive lower bound, a one-sided paired sign-flip test with Holm correction across the three confirmations, and no launch-to-landing point regression. Deployment additionally required a positive fixed-window lower bound against one-block.

## Independent confirmation

| Candidate | Fixed window vs WHOPR | Launch to landing vs WHOPR | Fixed window vs one-block | Adjusted one-sided p |
|---|---:|---:|---:|---:|
| `ReorderFunctions` | 1.0004× (0.9935–1.0074) | 0.9979× (0.9842–1.0118) | 1.0003× (0.9923–1.0083) | 1.0000 |
| `AlignerPass` | 1.0003× (0.9861–1.0147) | 1.0000× (0.9917–1.0084) | 1.0002× (0.9878–1.0127) | 1.0000 |
| `FrameOptimizerPass` | 0.9868× (0.9558–1.0188) | 0.9935× (0.9766–1.0107) | 0.9867× (0.9610–1.0131) | 1.0000 |

One-block relative to WHOPR in these eight blocks was **1.0001× (0.9890–1.0113)** on the fixed window and **1.0056× (0.9947–1.0166)** to landing.

For simulation seconds 60–120, the confirmation point estimates over WHOPR were FrameOptimizerPass 0.9940×, ReorderFunctions 1.0059×, AlignerPass 1.0054×.

## Runtime experiments

| Native arm | Paired blocks | Fixed-window speedup vs WHOPR | Launch-to-landing speedup vs WHOPR |
|---|---:|---:|---:|
| `AlignerPass` | 4 | 0.9065× (0.6644–1.2366) | 0.9502× (0.8049–1.1217) |
| `FrameOptimizerPass` | 4 | 1.0228× (0.9322–1.1221) | 1.0312× (0.9579–1.1102) |
| `WholeCacheIndirectCallPromotion` | 4 | 0.9284× (0.7027–1.2264) | 0.9437× (0.7457–1.1944) |
| `Inliner` | 4 | 0.9595× (0.8252–1.1156) | 0.9811× (0.9459–1.0176) |
| `Instrumentation` | 3 | 0.2557× (0.2334–0.2800) | 0.2569× (0.2345–0.2815) |
| `RegReAssign` | 4 | 0.9474× (0.7937–1.1308) | 0.9794× (0.9155–1.0478) |
| `RemoveNops` | 4 | 1.0045× (0.9886–1.0207) | 0.9935× (0.9765–1.0108) |
| `ReorderBasicBlocks` | 4 | 0.9968× (0.9652–1.0293) | 0.9988× (0.9868–1.0110) |
| `ReorderData` | 4 | 1.0014× (0.9776–1.0257) | 1.0009× (0.9944–1.0074) |
| `ReorderFunctions` | 4 | 1.0056× (0.9863–1.0254) | 0.9939× (0.9733–1.0150) |
| `WholeCacheRetpolineInsertion` | 4 | 0.9321× (0.9087–0.9560) | 0.9787× (0.9597–0.9981) |
| `ShortenInstructions` | 4 | 1.0052× (0.9714–1.0400) | 1.0043× (0.9957–1.0130) |
| `ObservedSplitFunctions` | 4 | 0.9918× (0.9618–1.0227) | 1.0004× (0.9892–1.0117) |
| `TailDuplication` | 4 | 0.9509× (0.8064–1.1212) | 0.9449× (0.8291–1.0768) |
| `IndirectCallPromotion` | 4 | 0.9492× (0.8066–1.1170) | 0.9859× (0.9591–1.0134) |
| `RetpolineInsertion` | 4 | 0.9748× (0.9084–1.0461) | 0.9833× (0.9304–1.0391) |
| `WholeCacheReorderFunctions` | 4 | 0.9743× (0.9586–0.9902) | 0.9876× (0.9690–1.0066) |
| `ObservedPublicReorderFunctions` | 4 | 0.9530× (0.8578–1.0588) | 0.9945× (0.9618–1.0284) |

### Repeat of the shared slow interval

Four consecutive candidates in screen block 4 took 27.7–28.7 s over the fixed window. WHOPR took 23.0 s. Sampling Linux process CPU time at two-second intervals showed QEMU using 0.63–0.67 CPU seconds per wall second during those four flights, versus about 0.75 in adjacent flights. The extra off-CPU time is observable. The measurements do not distinguish host scheduling from emulator or I/O waits. We retained every original result and repeated all four candidates in two new randomized blocks with their own WHOPR control. All eight repeat ratios fell between 0.993× and 1.027× on the fixed window. None reproduced the roughly 17–20% slowdown from that interval.

| Native arm | Paired blocks | Fixed-window speedup vs WHOPR | Launch-to-landing speedup vs WHOPR |
|---|---:|---:|---:|
| `Inliner` | 2 | 1.0093× (0.8639–1.1791) | 0.9888× (0.8554–1.1431) |
| `RegReAssign` | 2 | 1.0038× (0.9074–1.1106) | 0.9961× (0.9926–0.9995) |
| `TailDuplication` | 2 | 1.0105× (0.9039–1.1296) | 0.9844× (0.9566–1.0131) |
| `IndirectCallPromotion` | 2 | 1.0100× (0.8141–1.2531) | 0.9925× (0.9492–1.0379) |

## What the measurements explain

- **Private code coverage.** Of 9,107 host vCPU instruction-pointer samples from two flights, 29 fell in private WHOPR members (0.32%), 3,651 in public TBs and 4,090 in QEMU functions. Of the public and private samples, 2,256 mapped to the guest idle thread (24.8% of all host samples). Its hot TB alone accounted for 3,802,948,071 of 4,085,055,764 matched profile entries (93.09%). Entry frequency and time spent executing that code give different denominators. Another 941 host samples landed inside `helper_lookup_tb_ptr` (10.33% of all samples). This measures self time over two 11-second in-flight windows. Effects on QEMU dispatch or code fetch can extend beyond the instruction directly changed.

- **Changed TBs and changed instructions.** The shortening pass touched 16,730 public TBs containing 97.7% of observed snapshot entries. Only 10 sampled public instruction pointers landed at changed instruction encodings. Register reassignment touched TBs containing 0.20% of entries. Literal reordering changed encodings at three sampled public PCs. The wrapper inliner changes target literals while preserving the call instruction, so instruction-byte sampling cannot measure its call frequency. The separate general host-inline splice trial reported `native_bridge_unavailable` for its pinned LLVM/BOLT 20.1.2 bridge. The timed native Inliner covers verified tail-only wrappers. Arbitrary helper-body inlining remains unmeasured.

- **Call promotion.** The 42 rel32-reachable calls already targeted FastDyn plugin functions directly. The other 134,783 were bound QEMU helper calls outside rel32 reach. The whole-cache trial made a direct call to a shared veneer, which then jumps indirectly to the same target. Independent readback resolved all 134,783 targets and original helper return PCs in both the promotion and retpoline caches. The region-only controls changed 158 calls. The four whole-cache promotion ratios were 0.715×, 1.019×, 1.030× and 0.990×. The slower first flight did not reproduce at that magnitude. The full-cache retpoline slowed every block, with ratios from 0.921× to 0.954×.

- **Layout weights.** Static splitting selected zero cold members. Estimated private flow from the measured profile selected 11 across the 12 regions and changed 14 positions. A separate full-cache layout used 45,334 observed non-self edges representing 273,380,433 transitions and kept the private plan fixed. Static whole-cache ordering moved all 32,001 public bodies. Weighting the public entry addresses by these observed non-self transitions, same-4-KiB-page placement was 53.17% for WHOPR, 42.69% for synthetic ordering and 68.48% for observed ordering. Median transfer distance was 768, 27,008 and 576 bytes, respectively. The synthetic weights degraded the intended locality measure. Training on the actual mission repaired that measure, while the fixed-window speed estimate for observed ordering was 0.9530× (0.8578–1.0588). This placement metric uses public entry addresses.

- **Frame forwarding.** This firmware really does spill. The 3,685 stores and 3,630 loads all used the host stack. Every load had an intervening branch after its defining store, and all defining registers were caller-clobbered. A straight-line implementation emitted identical bytes. The revised pass follows both TLB paths and proves that a callee-saved register already holds the value on every incoming path. It converted 42 reloads without moving recovery PCs. The changed public TBs carried 319,126 matched entries (0.0078%) and none of the sampled public PCs landed on a changed reload.

## All 53 pass dispositions

Runtime values below are independent screens relative to the published WHOPR image. An identity result is exact file equality. A dash means the class has no independent guest-runtime transformation on this target.

| BOLT pass | Fixed-window speedup | ArduCopter result or reason |
|---|---:|---|
| `EstimateEdgeCounts` | — | **Layout input.** The static graph resolves private TB-chaining first and weights residual back edges. The measured-order control used 45,334 observed non-self public edges. The layout rows time the consumers. |
| `DynoStatsSetPass` | — | **Accounting.** Initializes optimization statistics. No instruction or layout changes. |
| `AsmDumpPass` | — | **Diagnostic.** The x86 decoder inspected 2,731,612 instructions across 32,056 public and private bodies. Assembly output changes only the inspection artifact. |
| `FixRelaxations` | — | **Host architecture.** Upstream registers this pass on AArch64. QEMU emitted x86-64 host code. |
| `VeneerElimination` | — | **Host architecture.** Recognizes AArch64 linker veneers. The measured x86 helper veneers belong to the call-promotion experiment. |
| `FixRISCVCallsPass` | — | **Host architecture.** Requires RISC-V host call sequences. |
| `PrintProgramStats` | — | **Reporting.** The cache inventory recorded 32,001 public TBs, 55 private members and 25,894 bodies with literal pools. |
| `PrintProfileStats` | — | **Reporting.** The exact collection recorded 4,085,061,236 dispatches. The snapshot-matched public TBs account for 4,085,055,764 entries. |
| `PrintContinuityStats` | — | **Reporting.** Graph and profile continuity statistics have no executable effect. Runtime counters and sampled PCs confirmed private-region use. |
| `ValidateInternalCalls` | — | **Validation.** The audit resolved 134,783 indirect QEMU helper calls and 42 already-direct calls to 24 FastDyn plugin symbols. Source ELF hashes and live mapping bases bound the symbols. |
| `ValidateMemRefs` | — | **Validation.** The literal-pool pass checked its RIP-relative users and the values they read. The cache reader independently checked the emitted extents and checksums. |
| `Instrumentation` | 0.2557× (0.2334–0.2800) | Used QEMU’s exact dispatch profiler on the same WHOPR cache. The launch log reported TB-chaining disabled. This ratio includes the profiler’s execution-mode change. |
| `HugePage` | — | **Active in baseline.** Linux reported the huge-page hint and THP eligibility on the 2 GiB TCG arena. A live mapping snapshot showed 24,576 KiB of anonymous huge pages. |
| `ShortenInstructions` | 1.0052× (0.9714–1.0400) | Shortened 27,726 selected instructions within fixed anchors. The 16,730 changed public TBs contain 97.7% of matched entries, but just 10 sampled public instruction pointers fell on changed instructions. Physical suffix compaction preserved the reference bytes. |
| `RemoveNops` | 1.0045× (0.9886–1.0207) | Changed 4,063 instruction windows. Slot offsets and guest recovery PCs pin the extents, so padding absorbs the space. No sampled public instruction pointer landed on a changed instruction. Physical private compaction produced identical bytes. |
| `NormalizeCFG` | 1.0000× by identity | **Byte-identical.** No duplicate conditional successor could be collapsed while retaining runtime entries and patch slots. |
| `StripRepRet` | 1.0000× by identity | **Byte-identical.** The native TBs contained zero RET instructions. |
| `IdenticalCodeFolding` | 1.0000× by identity | **Byte-identical.** The public bodies had 4,949 extra relocation-masked matches and zero byte-identical extras. Different guest identities, patching and recovery remain observable. No private members shared the complete fold key. |
| `SpecializeMemcpy1` | — | **No eligible site.** Every host call was resolved. None targeted memcpy, including the size-one case. |
| `InlineMemcpy` | — | **No eligible site.** There was no host memcpy call to inline. Guest copy loops remain guest instructions. |
| `IndirectCallPromotion` | 0.9284× (0.7027–1.2264) | The full-cache version promoted 134,783 indirect calls through 560 bytes of shared veneers. Each still needs the veneer’s indirect jump to reach QEMU. The region-only control changed 158 calls. |
| `JTFootprintReduction` | — | **No eligible site.** All 15,223 indirect jumps were JMP RAX following the TB lookup helper. None indexed a native jump table. |
| `SimplifyRODataLoads` | 1.0000× by identity | **Byte-identical.** No MOV loaded a registered immutable literal. The pool users were helper calls. |
| `RegReAssign` | 0.9474× (0.7937–1.1308) | Renamed 413 live ranges in 334 public TBs. Those TBs accounted for 0.20% of matched entries. |
| `Inliner` | 0.9595× (0.8252–1.1156) | Inlined nine verified tail-only QEMU wrappers at 12,030 calls, including float32 arithmetic. The original call instruction and return PC remain intact. Changed public TBs carried 0.66% of matched entries. |
| `PLTCall` | — | **No eligible site.** Host calls already target bound QEMU helpers or plugin functions. The cache has no ELF PLT resolver. |
| `ThreeWayBranch` | — | **No eligible shape.** The decoder found no conditional branch with a consecutive conditional successor. |
| `ReorderBasicBlocks` | 0.9968× (0.9652–1.0293) | Reordered six private TB positions while keeping the entry fixed and rebuilding displacements. |
| `EliminateUnreachableBlocks` | 1.0000× by identity | **Byte-identical.** After WHOPR removed orphan continuations, the native reachability scan found no removable private suffix beyond the pinned guest search PCs, slow paths and literal uses. |
| `SplitFunctions` | 0.9918× (0.9618–1.0227) | Static estimates found zero cold members. Replacing those weights with estimated per-region flow from the measured profile found 11 members below 1% of the regional maximum and changed 14 positions. |
| `LoopInversionPass` | 1.0000× by identity | **Byte-identical.** The predecessor, successor and edge-weight checks selected zero two-block loop swaps in the private regions. |
| `TailDuplication` | 0.9509× (0.8064–1.1212) | Duplicated 1 private tail members, preserving their outgoing edges and guest identity. |
| `CMOVConversion` | — | **No eligible shape.** All 384 single-MOV conditional paths stored to memory. x86 CMOV requires a register destination. |
| `FixupBranches` | 1.0000× by identity | **Byte-identical.** No removable fallthrough jump survived the guest-boundary, QEMU slot and private-edge constraints. |
| `ReorderFunctions` | 1.0056× (0.9863–1.0254) | Changed the placement of all 12 private regions. The whole-cache and observed-public follow-ups appear below. |
| `DynoStatsPrintPass` | — | **Reporting.** Prints statistics after optimization. |
| `StokeInfo` | — | **Analysis export.** Exports instruction liveness and eligibility for an external optimizer. |
| `SimplifyConditionalTailCalls` | 1.0000× by identity | **Byte-identical.** The conditional-tail rewrite could not bypass an immutable terminal jump in the compiled members. Public QEMU entries and mutable slots retained their behavior. |
| `Peepholes` | 1.0000× by identity | **Byte-identical.** The anchored jump-folding and peephole arm emitted the same logical cache bytes. |
| `AlignerPass` | 0.9065× (0.6644–1.2366) | Aligned two hot private member entries with 72 bytes of padding, preserving the v7 contiguous layout. |
| `ReorderData` | 1.0014× (0.9776–1.0257) | Moved 32,988 literal slots and retargeted 98,592 users. Only three sampled public instructions changed encoding. |
| `ADRRelaxationPass` | — | **Host architecture.** Requires AArch64 ADR or ADRP instructions. |
| `LongJmpPass` | — | **Host architecture.** Upstream registers this range-extension pass on AArch64. The scopt x86 linker checked rel32 reachability. |
| `FinalizeFunctions` | — | **Link step.** scopt resolved public and private addresses and materialized TB edges in every output. |
| `FrameOptimizerPass` | 1.0228× (0.9322–1.1221) | All 3,630 stack reloads followed a branch. Their defining stores used caller-clobbered registers. The second implementation checked both TLB paths and found 42 sites with a live callee-saved alias. It changed 42 public TBs. |
| `AllocCombinerPass` | — | **No eligible site.** TCG uses a shared host frame. The decoder found 7,315 RSP-relative MOVs and 123 LOCK barriers, with no stack allocation/deallocation pair to merge. |
| `RetpolineInsertion` | 0.9321× (0.9087–0.9560) | The mitigation rewrote 134,783 calls and added 1,280 bytes of thunks. It retains the original return PC and inserts the speculation-trap sequence. The region-only control changed 158 calls. |
| `AssignSections` | — | **Format-specific link step.** The SuperCache writer places bodies, search metadata, pools and directories. There are no ELF output sections to assign. |
| `PatchEntries` | — | **Format-specific link step.** QEMU binds the original public entries and installs private entries via its v7 directory. There are no old ELF entries to patch. |
| `InstructionLowering` | — | **Link step.** TB transfers and helper calls are already encoded as x86-64 instructions. No BOLT machine pseudo-instructions reach this stage. |
| `CheckLargeFunctions` | — | **Size validation.** The native linker checked bounds and branch ranges. BOLT’s ELF non-relocation-mode function-size check has no additional runtime effect. |
| `LowerAnnotations` | — | **Format-specific link step.** scopt writes typed native entry and relocation records. The linked cache carries no LLVM MC annotations. |
| `CleanMCState` | — | **Compiler housekeeping.** Releases LLVM assembler state. The native study does not create MC symbols. |

## Reproduction

Reimport the one-block cache and collect a full-mission profile using the ArduCopter instructions. Set the QEMU-specific EnvLayout and helper effects paths. The study requires scopt’s optional `native-bolt-study` dependencies. The output directory must be empty.

```bash
scopt optimize "$HOT_SNAPSHOT" --pipeline arducopter-whopr --profile "$HOT_PROFILE" \
    --runtime-identity "$HOT_SNAPSHOT/runtime_identity.json" --prep "$PREP" \
    --elf "$FIRMWARE" --v7-exe "$VERIFIED_QEMU_SHA256" --store "$OUT/whopr" \
    --native-pass-study "$OUT/native-passes"
```

The WHOPR cache SHA-256 is `2021468a206a2b98d70bf9ea5e37c9fcd732a143943ca6a85f32cabb89c6291a`. The input snapshot is `7ece349d039815f05be5108a5a51ec03a1584b589354d51324eca7cf130ee208`, the training profile is `cd60067e8028ddfb2ad2f23cd2c5fc4d3f386c79d11e2714c26110840ebc80ec`, and the QEMU image is `7e40ae4dbadd67c7d8d83971feb5b8f45631fe72f44036a3af440d93dde25249`. Each output has a receipt with a logical file hash and edit counts.

The focused native-pass and WHOPR suites passed 139 tests. The full scopt unit suite returned 2,000 passes, 496 skips and 25 failures. All 25 failing test IDs also failed in a clean checkout of the pre-port revision in the same environment.
