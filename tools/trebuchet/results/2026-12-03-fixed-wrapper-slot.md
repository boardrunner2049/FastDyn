# Folding the two key comparisons in a fixed scopt lookup wrapper

Of 74,966,541 residual training lookup events, **2,635,330 (3.52%)** came from the 1,164 scopt call sites with a compile-time destination-state pair of flags `0x10` and `cs_base=0x800400`. These sites warrant a separate test from the generic lookup in study 60. The existing fixed wrapper loads the actual guest PC and forwards the proven state plus the native TCG return address to a shared C function. Passing the constants across translation units prevents the ordinary build from specializing that function. [Training census](2026-12-03-canonical-firmware-state.md)

## Production C body and same-address control

The experimental C entry supplied both constants to the inline lookup. Only the fixed wrapper for that exact state called it. The compiler removed the two state comparisons. All ordinary and live-Thumb wrappers retained their original targets. Both arms here used study 60's cold rule, which stores only the canonical state in the flat table. The active descriptor still underwent the normal atomic `cflags` check and the original breakpoint, logging and profiling paths remained available. The fixed wrapper preserved the return address from translated code.

| Number of guest return targets | Compiled fixed helper vs original wrapper target | Identical-address removal of both checks |
|---|---:|---:|
| 2 | **+0.99% [+0.43%, +1.55%]**, 11/12 pairs | **+1.28% [+0.20%, +2.36%]**, 12/12 |
| 128 | **+1.58% [+0.69%, +2.48%]**, 12/12 pairs | **+0.37% [−0.32%, +1.06%]**, 12/12 |

Each Thumb leaf executes exactly two instructions, `adds r5,#1` and `mov pc,lr`. The first checksummed phase warms the targets. The second executes 2.5 million iterations, each making two dynamic transfers. The call into the leaf used the ordinary lookup. Only the return used the fixed wrapper. A separate native counter recorded exactly 2,500,000 entries to the selected helper and zero to the opposite helper in both guests. Each pair of sealed images had identical translation records, native code and unwind search data, across all 34 or 540 records respectively.

The compiled treatment changed just the destination of the fixed wrapper's native tail jump in an otherwise identical executable. The old and new functions occupied different addresses. The second control always routed the fixed wrapper to one dedicated function. At identical addresses, the treatment replaced each 14-byte compare, padding and conditional branch with one 14-byte NOP. The following `cflags` load, compare, branch targets and all other instructions were unchanged. The smaller effect on 128 targets limits attribution of that compiled helper's result to deleting the checks themselves.

Each guest had twelve balanced pairs per study, up to four complete initial-order attempts per pair. CPU 11 ran the vCPU and CPU 3 observed the semihosting barriers. Qualification required zero major faults, ≤5% runnable delay, ≤1% memory pressure, ≤20% sibling occupancy and ≤5 percentage points of sibling-load difference across the pair. The reported endpoint is completed guest work per vCPU running second, with paired two-sided 95% t intervals on the log ratios. All twelve first attempts gave +1.01% and +1.72% for the compiled function, and +1.76% and +0.06% for the same-address removal. These are lookup-component measurements. Whole-mission per-task throughput remains unmeasured. [All blocks and attempts](2026-12-03-fixed-wrapper-slot-blocks.csv)

## Retaining general-state flat entries

A second candidate marks alternate-state TBs at cold fill using bit 1 of the existing four-byte slot. Aligned arena TBs have a zero at that position. The encoder verifies this before it stores a tagged slot. An unrepresentable descriptor follows the existing fallback. Generic lookup masks the tag and validates the complete three-field key. The fixed wrapper may accept an untagged, nonempty slot after checking live `cflags`. Every other caller continues to check the complete key, including alternate states that hit in the flat table. Physical invalidation and flush paths already clear the entire slot.

In an independent single-PC correctness test the guest switched from canonical FP context to alternate and back. The alternate state's flat entry was marked and returned its own host TB. A fixed-wrapper request for the original state correctly rejected the marked entry and refilled once. A real cache flush also caused one refill. Separate counters on the 2,097,156-transfer ordered replay measured five full-hash lookups in both states, the same as the release. This repaired the 503,719 additional full-hash calls from study 60. Raw and ELF self-modification passed with indexing on and off.
All twelve pairs qualified in each release-to-tagged comparison.

| Replay against the unchanged two-base QEMU | Tagged throughput change | All twelve first attempts |
|---|---:|---:|
| Dominant generic lookup state | **−2.29% [−4.23%, −0.30%]** | −1.43% |
| Alternate generic lookup state | **−3.26% [−3.86%, −2.66%]** | −3.46% |
| Two fixed leaf targets | +0.43% [−0.13%, +1.00%] | +0.50% |
| 128 fixed leaf targets | −0.55% [−2.24%, +1.17%] | +0.59% |

The tag repaired the alternate-state refill behavior but added a mask and register move between the ordinary slot load and descriptor access. To isolate the mask, a second pair of executables stored only untagged offsets, routed every caller through complete key validation, and differed in exactly one three-byte instruction at the same address in the generic lookup helper. Replacing AND with NOP gained **0.90% [+0.08%, +1.73%]** on the dominant replay (12/12) and **0.61% [−0.22%, +1.45%]** on the alternate (11/12). The full source-level difference includes register allocation, instruction scheduling and placement. The mask accounted for a detectable portion on the dominant replay. Neither fixed-leaf net gain against release was established.

## Keeping the ordinary index unchanged

A final same-binary-layout pair retains all ordinary slots, key checks, alternate-state behavior and the complete generic lookup. Only the compiled destination of the matching fixed wrapper's tail jump differs. In the clone, GCC materialized the two constants in registers; it still compared both against the actual destination descriptor and checked live compilation flags. The hit counts and guest work remained identical. A real state change at the same PC and a jump-cache flush exercised the correct cold path in both builds.

The compiled wrapper gained **0.81% [+0.06%, +1.57%]** on two leaf targets and **0.62% [−0.30%, +1.55%]** on 128, all twelve pairs qualified per layout. All first attempts gave +0.83% and +0.37%. The first result establishes a small component gain without slowing ordinary callers. The 128-target result remains unresolved, and these fixtures deliberately devote half their dynamic transfers to the fixed wrapper. Its measured training share in the mission is 3.52%. Keep the general table and existing O4 defaults. No whole-mission benefit has been established for a wrapper-only clone.
