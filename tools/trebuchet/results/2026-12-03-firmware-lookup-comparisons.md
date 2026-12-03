# Comparing the firmware-index TB key

Each hit in the flat firmware PC index reads a TB pointer and checks three fields before entering the cached code. Grouping their equality tests produced **no resolved gain on the observed-order ArduCopter lookup replay**. We kept the existing code. The trial timed a Cortex-M4 guest that dispatches to the first 65,536 successful destinations from a broad-O4 flight. [Replay method and coverage](2026-12-03-arm-lookup-getter.md#replaying-the-observed-destination-order)

## Changes and controls

The control first compares the TB’s immutable architecture state (`cs_base` and `flags`), and then reads the live atomic `cflags`. One candidate XORs each immutable TB field with the requested value and branches once on their bitwise OR. The second includes the atomic `cflags` mismatch in the same reduction. All three retain the null check, invalidation flag, breakpoint handling, miss handling and ordinary hash-table lookup. They use the fieldwise ARM getter, firmware-index assertion on fill, and lookup key by reference. The control rebuilt the exact QEMU used by the ARM-getter mission candidate, SHA-256 `d0871869ca3672a78c94eb8a23791d16f6395be85a0f5a72109be324f8cd3f11`.

The first series used the three separately linked source builds. The second changed only the 35 bytes between the warm non-null check and the cold miss path in one executable. Any padding in the shorter encodings ran only on a miss. All branch targets and the addresses of unrelated code and data stayed fixed. The two following series isolated the load order, compare operands and arithmetic reduction.

| Fixture and comparison | Group two immutable fields | Group all three fields |
|---|---:|---:|
| Observed order, separate source builds | −1.13% [−1.82%, −0.43%] | −0.70% [−2.05%, +0.66%] |
| Observed order, fixed addresses | +0.10% [−1.14%, +1.36%] | +1.33% [−0.06%, +2.75%] |
| Same PCs shuffled, fixed addresses | +0.83% [+0.16%, +1.50%] | +1.01% [+0.20%, +1.82%] |
| Two alternating targets, fixed addresses | −2.28% [−3.44%, −1.11%] | −1.97% [−3.16%, −0.77%] |

The first observed-order loss disappeared when only the compare window changed. A final same-address repeat with all six instruction variants changed observed-order throughput by −0.08% [−1.13%, +0.98%] for the two-field version and +0.27% [−0.71%, +1.26%] for all three. Code generation and placement outside the local comparison affected the original estimate.

The two-target loss persisted at fixed addresses. The stock code loads each requested key field from the stack and uses the TB header as the memory operand of the compare. GCC’s grouped form starts from the TB header. A control that reversed only those operand directions, retaining separate compares and the existing short-circuit branches, reproduced a **−2.08% [−3.36%, −0.79%]** two-target change. Moving the two loads up front then changed −0.59% [−1.73%, +0.57%]. Given the same two early loads and XORs, merging their mismatch branches changed −0.69% [−2.00%, +0.64%]. Hardware stepping counted 130 instructions, 38 explicit reads, eight explicit writes and two calls on a warm lookup in every source build. The branch saving bought additional arithmetic and preserved all field reads. The experiment isolates operand selection on the tight loop. It does not establish a particular host microarchitectural stall. [All control comparisons, qualified and original attempts](2026-12-03-firmware-lookup-comparisons.csv)

## Validation and timing

Index on/off runs in all three source builds agreed through invalid Thumb state, an MPU fault, single stepping, breakpoints and warm profile replay. They reproduced 122 guest trace observations, 24 TB records, 28 edge rows and 79 successful indexed lookups in the short guest. A separate interrupt and watchpoint guest matched 3,195 register observations, 108 SysTicks and the saved-PC checksum. Five extracted machine-code windows each passed 8,192 checks, including mismatches in each field and combinations of mismatches with randomly selected bits across all 64 or 32 field bits.

Each series used 16 counterbalanced blocks per guest with up to four attempts per block. Timing used vCPU running time, after warmup. The host limits were zero major faults, at most 5% vCPU runnable wait, 1% system memory pressure, 20% sibling activity and a five-point maximum sibling-activity difference across arms. All 16 observed-order blocks qualified in all four series. Thirteen two-target blocks qualified in the final six-arm comparison. All first attempts are retained. Percentages are throughput changes with paired 95% Student-t intervals on log ratios. [Per-arm times and quality measurements](2026-12-03-firmware-lookup-comparison-blocks.csv)
