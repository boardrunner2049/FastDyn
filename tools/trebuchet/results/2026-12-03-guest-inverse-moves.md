# Inverse register copies in FirmBOLT's ArduCopter O4 guest

The released guest contains consecutive Thumb instructions such as `mov r3,r0` followed by `mov r0,r3`. On the selected broad-memory O4 cache, the second move generated **zero host register copies across all 533 active record/site combinations**. A real Cortex-M4 function benchmark measured **+0.39% [−0.51%, +1.30%]** for physically deleting two such instructions. We left FirmBOLT O4 unchanged.

## Where the work disappeared

FirmBOLT O4 enables `--firmbolt-copy-cleanup`. Its ARM implementation skips functions containing calls or a Cortex-M state boundary and recognizes a move followed by selected ALU instructions. The two inverse moves in `chMtxQueueNotEmptyS` survive. Later, QEMU's TCG optimizer records when temporaries hold equal values. Its `tcg_opt_gen_mov` removes a move between known copies during the same translation block. [QEMU TCG optimizer](../../../third_party/common/qemu/tcg/optimize.c)

We matched the ARM bytes, instruction boundaries, guest hashes, PCs, flags, instruction counts, physical pages and unit identities of all 53,215 original and published ordinary cache records. The screen recognized narrow, unflagged MOV between distinct R0–R12 registers, outside IT, then matched the reversed operands. It found 923 candidate guest addresses and 389 where both instructions ran in the same TB during steady training. Those sites covered between **10,810,685 and 10,811,276** second-move visits. The lower bound excludes every aborted or long-jumping entry to the containing block. The upper bound counts every entry. This amounts to about 0.268% of the 4.035 billion possible guest instruction executions across matched records. Separately, 4,574 profile rows lacked an ordinary-cache record. They contributed 57 additional same-TB visits and seven additional entries at candidate second instructions. [Corpus screen](../experiments/firmware_index/screen_inverse_moves.py)

| Published host instructions in the second guest MOV's unwind interval | Training-weighted visits | Active record/site combinations |
|---|---:|---:|
| Zero native bytes | 7,877,023 | 233 |
| Set `can_do_io` for the following guest instruction | 2,934,183 | 271 |
| TB exit, including PC publication, branch and optional alignment | 70 | 29 |

The weights come from the ordinary training records matched to the published public O4 records. A deployed sealed cache can select additional TB variants and private WHOPR regions. Counting ordinary training entries estimates exposure in that capture. It does not count retirements in a final mission.

The two source examples at `0x084ee090` and `0x084ee098` accounted for 197,746 and 197,747 same-TB visits. Another 8,593 ordinary TB entries began directly at a candidate second instruction across 36 guest addresses. A first-instruction TB key can arise from stepping, deadlines or ordinary control flow. That key alone cannot prove the preceding register equality. In the negative fixture, a caller entered the first second-MOV address with unequal R0 and R3. The original guest produced the expected return value. Replacing the second move with NOP caused the checked guest to fail.

## Runtime controls

Frozen QEMU `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f` ran the exact 24 bytes of `chMtxQueueNotEmptyS` at their released guest addresses. A deterministic test callee at the released BL destination returned its argument plus one. The guest checked the live R0 and R3 on every call. Replacing both reverse moves with size-matched NOPs preserved every host byte in both TBs, including literal pools (280 and 192 bytes). Physically deleting the two instructions preserved all x86 opcodes, lengths and native offsets. Three immediate operands changed, two for the guest instruction-count decrements and one for the BL return address. [Runnable positive and independent-entry controls](../experiments/firmware_index/check_inverse_moves.py)

| Four million calls per launch | 16 qualified blocks, throughput change and paired 95% interval | All 16 initial blocks |
|---|---:|---:|
| Physical deletion vs original | +0.39% [−0.51%, +1.30%] | +2.26% [−2.21%, +6.94%] |
| Equal-size NOPs vs original | +0.42% [−0.57%, +1.41%] | +2.28% [−1.35%, +6.04%] |
| Physical deletion vs equal-size NOPs | −0.03% [−0.37%, +0.32%] | −0.02% [−2.10%, +2.11%] |

All 16 three-arm blocks qualified in 28 attempts. We paired vCPU thread scheduled time using reversed arm orders across adjacent blocks, CPU 17 for QEMU and CPU 3 for observation. Each qualifying arm had zero major faults, at most 5% runnable wait, at most 1% memory PSI and at most 20% load on the sibling CPU. A block allowed at most five percentage points of sibling-load spread. The interval uses paired log ratios and Student's t distribution. The exact paired sign-flip p-value for deletion vs original was 0.511. This component checks the executed register-copy mechanism. Firmware image size, layout and instruction-cache effects from repacking an entire guest were outside this measurement. [All block attempts](2026-12-03-inverse-move-blocks.csv)
