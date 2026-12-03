# Removing a Thumb callee return while preserving the caller’s frame

On two code slices extracted from the released ArduCopter ELF, copying a callee together with its caller’s return sequence improved rangefinder throughput **25.55% [24.90%, 26.20%]** and servo throughput **2.95% [2.65%, 3.26%]**. Rangefinder removed one next-TB lookup per call. Servo incurred a new cross-page call lookup for every return lookup it removed. The results apply to the Cortex-M4 slice loops. Whole-mission throughput remains unmeasured. FirmBOLT has no new shipping pass from this study.

## What the traces show

The released O4 firmware is `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`. The screen joined exact steady call and return edges to the captured TB instruction lengths and hash-verified linked Thumb bytes. It accepted retained function bounds only when the old and current bytes matched throughout that function.

| Coverage | Released training | Independent training on #25 |
|---|---:|---:|
| Matched direct calls and returns across 78 structurally eligible sites | 1,309,005 | 1,306,727 |
| Among these, 11 sites whose callees contain internal branches | 324,345 | 324,040 |
| Among the 11, seven sites with an already cross-page call | 16,701 | 16,678 |
| Branchy cross-page returns also matched to an observed lookup on the incoming call | 16,700 | 16,677 |

Of 56,087,926 observed direct calls, 6,785,769 across 671 sites were followed by a candidate frame-restoration and return sequence. An additional 1,540,774 transfers at 70 sites already used an unconditional tail branch. After structural filtering, 78 sites accounted for 1,394,969 direct calls. Each number in the table takes the smaller of the observed call count and the count of lookup returns from the verified callee return instruction to that exact continuation. These are opportunity bounds. The 78 sites share code with other callers. Across three independent active-task captures, 275 of 21,974 samples were at matching return TBs; the sampled stack does not identify the incoming caller for those observations.

FirmBOLT main at `db131a3` contains native small-function inlining and conditional tail-call simplification. The separate #47 experiment inlines a straight-line leaf into a copied caller. The screen excluded its selected site and rewritten incoming calls. Eleven branchy callees meet the structural rule here and fall outside #47’s straight-line restriction. The other 67 merit comparison with existing inlining before adding another pass. [FirmBOLT emulator passes](https://github.com/boardrunner2049/firmbolt/blob/db131a3/docs/user/PLO/emulator-performance.md)

## What executed

At the original call instruction, an ordinary four-byte BL sets exactly the original Thumb continuation in LR. Its destination becomes a private copy of the callee. The copy preserves the callee’s instructions and internal branch displacements. Its sole unconditional BX LR falls through to a copy of the original caller epilogue. Consequently, the register moves, stack adjustment and final PC load execute with the original frame in place. Public entry points in both functions remain callable.

Moving the epilogue ahead of BL would change SP at the actual guest callee, which writes a local stack slot even in the servo predicate. The move can also expose a different exception frame at a privilege-state change such as `chSysUnlock` writing BASEPRI. The tested frames retain their positions through the callee, all loads, and the final return. Static checks covered direct unpredicated BL, mapped function bounds, conditional branches confined to decoded instruction boundaries, complete IT blocks, untouched LR, position-independent operations, the final stack return, configured protected PCs, and the ARM EHABI ranges of the caller, callee and new executable flash. The tested ranges have CANTUNWIND coverage.

Each original, relocated control and composed slice passed all 65,536 signed-halfword or two-byte predicate inputs. The checks covered R0, R3, LR, SP, a different caller entering the public helper, and real SysTicks interrupting the callee. The rangefinder test denied its data load with the guest MPU. It checked CFSR, MMFAR, the actual fault PC and its original-code correspondence, the original LR and the 56-byte displacement from the wrapper-entry SP to the stacked basic exception frame. Restoring access resumed the faulting load and returned the expected result. An exception in copied code records the copied numerical PC; a deployment that observes the literal stacked PC needs an instruction map and a matching observation contract.

## Why the gains differ

| Native next-TB helper entries over 512 calls | Original | Relocated callee, ordinary return | Callee and caller epilogue |
|---|---:|---:|---:|
| Rangefinder, BL at `0x084103d0` | 2,053 | 2,053 | 1,541 |
| Servo, BL at `0x0845b988` | 2,053 | 2,565 | 2,053 |

Host debugger breakpoints counted the actual QEMU helper entries and their requested guest PCs. Rangefinder already crossed a guest translation page to call `0x0849bfbc`. Its new call incurred the same lookup; the 512 lookups of continuation `0x084103d4` disappeared. Servo originally called `0x0845b954` within the caller’s page. Moving that callee to the reserved flash page added 512 call lookups. Composition removed the 512 lookups of continuation `0x0845b98c`. The number of remaining helper entries therefore stayed the same, while one guest BX and its TB boundary disappeared.

| Paired throughput change | Rangefinder | Servo |
|---|---:|---:|
| Relocation alone over original | −0.01% [−0.44%, +0.43%] | −15.46% [−15.85%, −15.06%] |
| Composition over the identically placed relocated control | +25.56% [24.91%, 26.22%] | +21.78% [21.28%, 22.28%] |
| Composition over original, qualified | +25.55% [24.90%, 26.20%] | +2.95% [2.65%, 3.26%] |
| Composition over original, first complete | +22.95% [19.50%, 26.50%] | +3.43% [2.64%, 4.22%] |

Twelve matched triples per slice qualified, covering each arm order twice. Each arm executed 1,048,576 predicate calls, checked a nonzero checksum for a shuffled 256-input sequence each round and timed vCPU execution outside initialization and warmup. Per-block gates measured vCPU wait, physical-sibling occupancy, major faults and memory pressure. The original periodic order had a zero checksum, which could miss a constant-zero implementation. The published primary measurements used a shuffled order with a nonzero checksum. [All primary attempts and quality data](2026-12-03-arducopter-guest-tail-blocks.csv)

## FirmBOLT handoff

FirmBOLT merged the straight-line Thumb leaf pass in `5f26955`. Its placement code keeps the copied caller inside one 1 KiB translation page. It checks that the incoming BL can reach the copy, without scoring whether that BL now crosses a page. For the branchy-callee extension studied here, the servo relocation control isolates the cost of that incoming edge. The straight-line clamp has its own independent measurements. [Merged placement code](https://github.com/boardrunner2049/firmbolt/blob/5f269552dbdb09e8f1d003e46fd08fd991057554/src/PLO/passes/profiled_leaf_inline.py#L215-L240) · [FirmBOLT clamp review](https://github.com/boardrunner2049/firmbolt/blob/5f269552dbdb09e8f1d003e46fd08fd991057554/docs/developer/PLO/results/profiled-thumb-leaf.md)

The highest-value selector measures both the return and incoming call. The servo site recorded 266,464 exact return lookups and zero incoming call lookups in primary training; rangefinder recorded 15,462 of each. An opt-in implementation could prioritize original cross-page BLs with an actual paired return, or require verified same-page placement or a demonstrated warmed direct caller link before expecting a net lookup reduction on a local BL. Emit a static origin map for debugger, fault and unwind consumers.

One additional admission rule remains open. Choose a clone address that preserves the BL’s second halfword and verify the preceding halfword cannot start a 32-bit instruction consuming the changed first halfword. This would protect alternate Thumb entry or fetch across that edit. The frozen experiments used linked-program instruction boundaries. They did not test that stronger rule or a full-O4 warmed caller chain. The research scripts and produced ELF files remain local under `/workspace/firmbolt-tail-study`; the FirmBOLT worktree stayed clean.
