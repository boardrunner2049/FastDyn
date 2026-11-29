# Native BOLT pass study on the scopt WHOPR baseline

**Keep packaged WHOPR as the speed default on this workload.** We accounted for all 53 registered pass classes and timed 16, including the profiling and retpoline controls. Six additional classes emitted byte-identical caches. The remaining 31 have a target, format, analysis or link-time disposition below. Each speed-oriented candidate’s 95% interval included 1.0×. The independent whole-cache layout repeat measured **1.0013×** (0.9915–1.0089). Register reassignment had the highest repeat estimate at **1.0054×** (0.9914–1.0150).

**Keep identical-code folding as a footprint candidate.** It removed 162 private TB copies and 63,888 bytes (1.75%) from the private regions, with a runtime ratio of **1.0011×** (0.9906–1.0138). Retpolines incurred a reproducible runtime cost at **0.9215×** (0.9135–0.9353) on repeat. Profiling measured **0.1724×** while disabling TB-chaining and private-region activation.

## Comparison

The reference was the packaged scopt O4-r3 pipeline, including priced WHOPR planning with four partitions, helper inlining and TB-chaining. Every speed candidate started from that reference independently. The study operated on native x86-64 instructions, bound literals and scopt’s private member graph. LLVM BOLT and intermediate ELF files were absent from the build and timing paths.

The inventory covers the 53 distinct pass classes registered by the pinned LLVM BOLT 20.1.8 ELF binary-function pass manager (build `87f0227cb601`). It registers identical-code folding and function splitting twice. The tables give one result per class. The block-layout arm orders TBs within a WHOPR region. Splitting partitions members inside that contiguous region. Unreachable-block elimination trims proven dead suffixes. General intra-TB block reordering and interior deletion would also need to remap guest recovery PCs and QEMU patch slots. [Upstream registry](https://github.com/llvm/llvm-project/blob/87f0227cb601/bolt/lib/Rewrite/BinaryPassManager.cpp#L350-L549)

We used the older FreeRTOS Cortex-M3 compute workload, the sealed Cortex-M board, the same FastDyn QEMU executable (`aacca05`), single-threaded TCG, a 32 MiB TB cache and fixed addresses. Three training inputs supplied the existing O4 build. Native layout used scopt’s synthetic edge weights. Three different inputs supplied the timings. Stock QEMU supplied the expected 16 output words for each input. Every reported speedup compares the candidate to WHOPR on the same board. The production FastDyn plugin was absent. [O4 workload and board details](bolt-weighted-replay.md)

The identity writer reproduced the published cache byte for byte, SHA-256 `31db65ac743c3470589b2d380116635f0f145edbe06f0a62b6f935c977392fbc`. The cache contained 13,772 public TBs, one v6 specialization, 8,378 private members and 9,691 private direct jumps across 65 regions. The decoder examined 881,091 main and slow-path instructions and 15,207 guard-stub instructions. Every helper call with a bound literal resolved to a symbol in the hash-matched QEMU executable.

## Measured passes

| BOLT pass | Speedup vs WHOPR | 95% interval | Blocks per input | Native result |
|---|---:|---:|---:|---|
| `ShortenInstructions` | 1.0007× | 0.9895–1.0103 | 20 | Changed 23,483 instructions in fixed-address windows. The initial 1.0134× fell to the value shown on repeat. |
| `RemoveNops` | 0.9971× | 0.9842–1.0124 | 20 | Selected 11,245 NOPs. Packing within guest and runtime anchors produced 8,000 changed windows. |
| `Inliner` | 0.9964× | 0.9867–1.0079 | 20 | O4 already inlined the higher-volume shift helper. Relaxing the threshold added one lower-volume site. |
| `ReorderBasicBlocks` | 0.9984× | 0.9897–1.0087 | 20 | Native Pettis–Hansen ordering moved 8,147 WHOPR member positions. The v7 ABI retained the explicit member jumps. This arm tests TBs as blocks within a region. |
| `SplitFunctions` | 0.9975× | 0.9835–1.0065 | 20 | Placed the 7,234 members below 1% of regional peak heat in the cold tail. 1,770 positions changed. The loader requires one contiguous region. |
| `ReorderFunctions` | 0.9991× | 0.9899–1.0100 | 20 | Reordered 65 private regions while preserving activation priority at shared roots. The whole-cache follow-up below also moves public TBs. |
| `AlignerPass` | 0.9934× | 0.9827–1.0037 | 20 | Aligned 574 hot member starts to 64 bytes with 19,152 bytes of extra padding. The baseline already aligns each private member to 16 bytes. |
| `IdenticalCodeFolding` | 1.0011× | 0.9906–1.0138 | 16 | No byte-identical original bodies. Masking recorded relocations found 804 repeated byte templates. Checking guest source, guards and resolved successors allowed 162 members to fold. |
| `RegReAssign` | 1.0054× | 0.9914–1.0150 | 20 | The first block-local liveness rule found no sites. Whole-TB liveness found 33 safe scratch-register ranges. Screening measured 1.0073×. |
| `ReorderData` | 1.0043× | 0.9924–1.0140 | 16 | An initial matcher missed the x86 PC-relative addend of −4. After correction, the pass moved 2,519 immutable literals and fixed 4,682 users. |
| `SimplifyConditionalTailCalls` | 0.9987× | 0.9935–1.0127 | 16 | A blanket ban on jumping through protected slots was too broad. The pass bypassed 1,691 immutable internal jumps while keeping the original directory fields valid. |
| `IndirectCallPromotion` | 1.0019× | 0.9908–1.0123 | 16 | Replaced 15,005 private six-byte indirect helper calls with direct calls to per-region veneers. Added 5,432 bytes and preserved every return PC. |
| `EliminateUnreachableBlocks` | 0.9955× | 0.9828–1.0124 | 16 | Reachability started at normal and trusted entries, recovery continuations, reset entries and directory slots. Removed 3,463 trailing bytes from 297 members. All were outside the decoded executable range. Region spans fell by 1,169 bytes. |
| `TailDuplication` | 0.9996× | 0.9887–1.0189 | 16 | A fixed-width terminal-copy trial found no eligible register-jump tail. Creating full, independently described replicas duplicated 63 shared small members, adding 17,456 bytes of region span. |
| `RetpolineInsertion` | 0.9215× | 0.9135–0.9353 | 20 | Mitigation control on the same 15,005 private helper calls as promotion. Added 12,416 veneer bytes. The screen measured 0.9345×. This covers bound helper calls only. |
| `Instrumentation` | 0.1724× | 0.1661–0.1746 | 5 | Diagnostic control with QEMU’s native profiler. Its own log reports TB-chaining off and v7 reports zero private activations. This ratio includes the execution-mode change. |

Three follow-ups tested how the choice of representation affected the result.

| Follow-up | Speedup vs WHOPR | 95% interval | Blocks per input | Native result |
|---|---:|---:|---:|---|
| CompactShortenInstructions | 0.9960× | 0.9881–1.0038 | 20 | Private suffix shortening with physical repacking. |
| CompactRemoveNops | 1.0028× | 0.9900–1.0150 | 20 | Physical removal of NOPs with bound literal and branch repair. |
| WholeCacheReorderFunctions | 1.0039× | 0.9961–1.0088 | 20 | Moved 13,771 public TC addresses and reordered the 65 private regions. |
| Whole-cache layout repeat | 1.0013× | 0.9915–1.0089 | 20 | Fresh randomized blocks. |

Each timing is WHOPR elapsed time divided by candidate elapsed time. A value above 1 means faster. The harness made a fresh cache copy for each launch, randomized case and arm order within a block, pinned the launches to one CPU, and timed the guest START–DONE interval. Warm-ups checked trusted v7 loading, v6 composition and private activation. All timed launches checked the output words. The estimate is the geometric mean of three per-input median paired ratios. The 95% intervals independently resample paired ratios within each input 16,000 times. They quantify host timing variation on these three inputs. The completed timing groups comprised 1,809 validated launches including warm-ups. The main speed trials used CPU 0. The whole-cache layout follow-up used CPU 5 and the profiling-overhead control used CPU 3, each paired with its own same-core WHOPR reference. The CPU configuration and number of workloads limit generalization.

As a sensitivity check, we took the mean paired log speedup across the three inputs in each block and sign-flipped whole blocks. Across the 17 speed-oriented candidate implementations, the smallest one-sided p-value was 0.157 before correction. None survived Holm correction at 0.05. This check used the first 16-block screen for the second group of passes and the 20-block comparisons for the other implementations.

## Why the results look this way

* A baseline PC sample placed 1,602 observations in private members, 575 in public TBs and 1,316 outside the linked cache. The synthetic top decile contained 1,988 of the 2,105 samples in movable bodies. Counting sampled instruction addresses gives a different picture. Of 2,177 cache samples, 1,908 fell in a body edited by fixed-address shortening, but zero landed at an instruction whose bytes differed there. Removing NOPs changed the instruction at four sampled PCs. Register reassignment changed zero, literal reordering two, and conditional-tail simplification zero. This is a finite sample of baseline instruction pointers. Branches can affect subsequent fetches, so these counts cannot bound the gain precisely.
* The second shortening implementation physically removed 10,626 bytes across 3,542 private TBs. The sum of region spans fell by only 99 bytes because the next private TB still starts on a 16-byte boundary. Physical NOP removal saved 334 bytes across 167 private TBs and six bytes of region span. Both implementations preserve QEMU’s entry offsets, mutable chain slots, recovery continuations and bound literal targets. The layout trials also kept an explicit branch for every v7 directory edge, even when source and target became neighbors.
* Host call operands resolved to just 24 QEMU helper symbols. Two accounted for 24,766 static call sites, the 32-bit MMU load and store helpers. A direct x86 rel32 call could reach none of the 29,496 bound calls from this arena. We exercised promotion through per-callee regional veneers and verified the destination and original return PC. A promoted site still transfers through a veneer to reach QEMU. The retpoline control adds a speculative trap and an architectural return to those same helper calls.
* Lowering the helper inliner’s minimum from 1,000 observed site calls to one added exactly one splice of `helper_shl_cc`, at a site observed 581 times in that training run. The higher-volume shift site was already inlined. The widened run still reported 123 unsupported selected roots. Broadening the threshold alone cannot make those helper bodies eligible.
* A live read at START compared every public and private body in each changed speed candidate with its emitted bytes, masking the four-byte QEMU chain slots that the runtime may repatch. It also decoded every registered private jump and checked its exact live target. Folding left 8,216 private members and 9,676 edges. Duplication produced 8,441 members and 9,759 edges. The other arms retained 8,378 members and 9,691 checked jumps. The runtime oracle and live comparisons cover this workload. Production validation on other firmware and asynchronous exception paths remains open.

## Remaining headroom in the translated guest loop

We sampled the active vCPU on packaged WHOPR with TB-chaining and private regions enabled, three repetitions per input. At START the sampler identified the vCPU by CPU ticks over 45 ms. It then interrupted that thread at randomized intervals until DONE. We matched native PCs to public TBs and private members, mapped each TB entry to its guest ELF symbol, and resolved QEMU text PCs against the running executable. All nine launches activated trusted regions and matched the stock guest output. These are sampled instruction pointers during execution. They estimate self-time, with sampling overhead and the first 45 ms excluded.

| Input | All samples | Samples in translated `prvCrc16Byte` | Share of all samples |
|---|---:|---:|---:|
| 1 | 3,607 | 1,038 | 28.78% |
| 2 | 3,586 | 1,019 | 28.42% |
| 3 | 3,635 | 1,046 | 28.78% |
| Total | 10,828 | 3,103 | 28.66% |

The guest disassembly shows an eight-iteration bit loop. The CRC accumulator and the iteration counter repeatedly go through guest stack slots. A specific experiment is to carry those values in host registers across chained TBs when scopt can prove the memory behavior, with guest state materialized wherever faults, interrupts or other observers require it. The original firmware and interrupt behavior must remain part of the comparison. Targeting the loop through general scopt rules would also allow testing it on other firmware.

If the work represented by that 28.66% share took half as long and everything else stayed constant, Amdahl’s law gives **1.167× over WHOPR**. That is a sensitivity calculation. The achievable reduction still needs a paired end-to-end measurement. Separately, 726 samples (6.70%) landed inside `helper_lookup_tb_ptr` itself. The named 32-bit MMU load and store wrapper symbols together accounted for eight samples. This count excludes their callees and inline TLB checks in the generated code, so it cannot estimate the total memory-access cost.

## Other passes and their disposition

A byte-identical candidate has a structural ratio of 1.000× on this build. A separate wall-clock trial of identical code would measure run-to-run variation. The other rows explain why the class has no independent speed ratio.

| BOLT pass | Disposition | Evidence on this cache |
|---|---|---|
| `EstimateEdgeCounts` | Used for layout analysis | The native graph weights resolved member edges and models residual transfers. Its consumers were timed separately. |
| `DynoStatsSetPass` | Accounting | Initializes instruction statistics. There is no guest runtime transformation. |
| `AsmDumpPass` | Diagnostic | Dumps assembly. The native decoder supplied the opcode and edge audit. |
| `FixRelaxations` | Target mismatch | Upstream registers this pass on AArch64 hosts. The emitted host code was x86-64. |
| `VeneerElimination` | Target mismatch | The AArch64 linker-veneer recognizer has no input on this host. |
| `FixRISCVCallsPass` | Target mismatch | Requires RISC-V host call sequences. |
| `PrintProgramStats` | Reporting | The study receipt records native instruction, body and pool counts. |
| `PrintProfileStats` | Reporting | Profile coverage was compared with sampled baseline instruction pointers. |
| `PrintContinuityStats` | Reporting | Reports profile/graph continuity. Resolving the private directory and checking its live edges affects no timed instructions. |
| `ValidateInternalCalls` | Validation | The native audit checked call operands and resolved callees. The private ABI represents guest calls as TB transfers. |
| `ValidateMemRefs` | Validation | The literal permutation re-decoded its modified users and compared their pointed-to values. The canonical reader checked emitted cache structure. |
| `HugePage` | Already in baseline | QEMU requested transparent huge pages on the TCG arena. At START, Linux reported 10,240 KiB of anonymous huge pages, THP eligibility and the huge-page hint on that mapping. |
| `NormalizeCFG` | Identical | No removable duplicate conditional successor survived the anchored rewrite. Every WHOPR member has a real entry prefix and guest identity. |
| `StripRepRet` | Identical | Zero native RET instructions in the baseline TBs, including guard stubs. |
| `SpecializeMemcpy1` | No site | No host call resolved to memcpy, including the size-one case. |
| `InlineMemcpy` | No site | No host memcpy target on which to test REP MOVSB. Guest copy loops remain guest instructions in TCG output. |
| `JTFootprintReduction` | No site | All 1,819 register-indirect jumps were JMP RAX immediately after the lookup helper. The audit found no host jump table. |
| `SimplifyRODataLoads` | Identical | All 29,496 bound pool users were calls. No MOV loaded a constant from a registered immutable pool. CPU-state accesses are mutable, and calls through pointer literals are handled by call promotion. |
| `PLTCall` | No site | Every bound host call resolved to a helper implementation. SuperCache has no PLT section or lazy PLT resolver. |
| `ThreeWayBranch` | No eligible shape | The native CFG scan found zero consecutive conditional-branch successors, including guard stubs. |
| `LoopInversionPass` | Identical | Checked the two-block loop, predecessor and successor conditions and compared edge weights. Zero layout swaps. |
| `CMOVConversion` | No eligible shape | Four single-MOV conditional paths existed. All four conditionally stored an immediate to memory. x86 CMOV requires a register destination. |
| `FixupBranches` | Identical | No safe branch to the immediately following instruction could be removed in the fixed-layout arm. The v7 directory verifies an explicit instruction and displacement for each internal TB edge. |
| `DynoStatsPrintPass` | Reporting | Prints estimated instruction counts after optimization. |
| `StokeInfo` | Analysis export | Computes STOKE eligibility and liveness for an external consumer. Exporting analysis has no runtime effect. |
| `Peepholes` | Identical | All 2,788 conditional branches to a terminal jump targeted protected slots. The dedicated conditional-tail arm bypassed eligible immutable private slots while preserving the registered instruction. |
| `ADRRelaxationPass` | Target mismatch | Requires AArch64 ADR/ADRP. |
| `LongJmpPass` | Target mismatch | This registration handles AArch64 branch range extension. The native x86 linker checked rel32 ranges. |
| `FinalizeFunctions` | Link step | The native linker assigned final addresses and materialized private edges in every arm. |
| `FrameOptimizerPass` | No spill or save site | The only 65 explicit RSP-based memory operands were LOCK-prefixed barriers. No frame allocation, push/pop, or ordinary frame spill/load pair appeared. |
| `AllocCombinerPass` | No site | No stack allocation/deallocation pairs existed to combine. TCG owns the shared host frame. |
| `AssignSections` | Format-specific link step | The SuperCache writer placed public code, private regions, pools and directories. It emits no ELF output sections. |
| `PatchEntries` | Format-specific link step | BOLT patches old ELF entry points. QEMU owns the public TB entries and installs private entries by the v7 directory. |
| `InstructionLowering` | Link step | TB transfers and helper operands were already native x86 instructions when emitted. BOLT tail-call pseudos do not occur in the linked cache. |
| `CheckLargeFunctions` | Size validation | Native placement checked arena layout, member extents and branch reachability. BOLT's non-relocation-mode ELF size check has no independent runtime effect here. |
| `LowerAnnotations` | Format-specific link step | scopt serialized entry flags and relocation data in its native tables. The input has no LLVM MC annotations to lower. |
| `CleanMCState` | Compiler housekeeping | Releases LLVM assembler symbol state. The native pipeline creates no LLVM MC symbols. |

## Checks

All six native regression tests passed. With the adjacent WHOPR, O4 manifest and layout tests, 26 passed and one skipped. The complete scopt unit suite returned 1,988 passes, 496 skips and 26 failures. All 26 failing cases also failed on the unchanged parent commit in a separate checkout with the same environment.

## Reproduction

Install the optional `native-bolt-study` dependency with `python -m pip install -e '.[native-bolt-study]'` from `tools/scopt`. Append `--native-pass-study /path/to/new-study` to the packaged `scopt optimize -O4` invocation used to build the WHOPR baseline. The directory contains an identity cache, one cache and receipt per native candidate, plus `study.json` with the static audit. These are experiment outputs. O4 deployment selection remains under the normal scopt pipeline.

To reproduce the independent inliner arm, copy the exact packaged O4 pipeline, change only the pipeline name and the host-inline parameter `min_site_calls` from 1,000 to one, then rerun the same build with `--pipeline` pointing to the copy in place of `-O4`. Supply its cache to the runner with `--inliner`.

`experiments/native_pass_measure.py` takes a JSON array with one object per evaluation input. Each object contains `argv`, the full QEMU launch argument array including the executable and a literal `{cache}` placeholder, and `words`, the expected 128 hex digits between the guest output markers and process exit. The runner times only START–DONE, validates the output and writes raw paired timings and bootstrap intervals to the requested local directory.

```sh
python experiments/native_pass_measure.py --cases cases.json --study study \
  --output measurements --blocks 20 --seed confirm1 ShortenInstructions RemoveNops
```
