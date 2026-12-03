# Applying the compilation-flag mask on the prefetched TB lookup path

The firmware-slot prefetch option introduced a second place to finish an ARM TB lookup key. It called `tcg_supercache_normalize_cflags` directly. The earlier mask option updated the ordinary key builder, so combining the original implementations left the normal no-breakpoint prefetch path calling the old normalizer. Single-stepping the eighth lookup of a real Cortex-M4 guest target showed the call and its return in both the reference and the partially connected build.

The corrected source calls `tcg_supercache_lookup_cflags` in both places. QEMU still reads the live vCPU compilation flags at each lookup. A mask initialized at SuperCache setup clears `CF_PCREL` in exact-PC mode and preserves all bits in ordinary mode. The original slot prefetch, late consuming load, barrier and TB validation remain in the same order. An independent native control changed two seven-byte instruction sequences in the prefetched helper, preserving all other bytes and addresses. Each seven-byte sequence replaced the argument move and normalization call with an AND using the initialized mask and a one-byte NOP. A realized warm lookup crossed one such sequence. [Mask option](2026-12-03-lookup-cflags-mask.md) · [Slot prefetch](2026-12-03-arm-early-index.md)

## Sealed replay at observed mission destinations

Each input replayed 524,288 guest PCs from eight ArduCopter windows four times. A fresh exact-PC producer for each executable covered all 5,957 observed destinations. Each sealed immutable replay validated 11,934 records and performed zero guest-code hash checks. Within each predicate order, all four cache files contained identical record descriptors, translated native code and search data. Input signatures identify the producing executable. Every timed launch used a disposable cache copy and verified the guest's order-sensitive checksum and stack pointer.

| Compared configurations | First 16 blocks | 16 qualifying blocks, 95% interval |
|---|---:|---:|
| Partial → two seven-byte replacements, original predicate order | +1.50% | **+1.50% [+0.79%, +2.23%]** |
| Partial → corrected source, original predicate order | −0.26% | **+2.14% [+1.59%, +2.71%]** |
| Mask off → corrected source, original predicate order | −0.43% | **+1.74% [+1.18%, +2.31%]** |
| Partial → two seven-byte replacements, LTPSIZE first | +2.80% | **+2.03% [+0.98%, +3.09%]** |
| Partial → corrected source, LTPSIZE first | +1.88% | +0.89% [−0.10%, +1.88%] |
| Mask off → corrected source, LTPSIZE first | +0.58% | +0.27% [−0.64%, +1.18%] |
| Prefetch only → prefetch, LTPSIZE first and corrected mask | +3.11% | **+2.92% [+1.56%, +4.29%]** |

The qualified samples used ≤5% vCPU runnable wait, ≤1% memory pressure, zero major faults, ≤20% sibling occupancy, and ≤5 percentage points of sibling spread across matched arms. A block allowed four attempts and preserved every rejection. The largest discrepancy in the original-order first attempts came from block 3. The corrected source took 64.7 ms of scheduled vCPU time with its sibling busy 66.7% of the timed region. The partial and fixed-image arms took 46.9 and 45.9 ms with zero measured sibling activity. This single block gave −27.5% for the source comparison and was rejected by the original gate. The source-corrected and fixed-image controls remove the same native call. Their distinct instruction placement is included in the source estimate. [All source, fixed-image and reference-control timings](2026-12-03-lookup-cflags-composition-blocks.csv)

With the mask connected only to the old route, the initial qualifying comparison against mask off gave −0.40% for the ordinary order and −0.62% for LTPSIZE first. The partial source still executed the **same instruction bytes at the same addresses** on the single-stepped hot path. All 11,934 translated native records matched their controls byte-for-byte in each order. A fresh 20-block test interleaved the partial build with two labels running the exact same reference executable and cache. The partial build measured **+0.18% [−0.76%, +1.13%]** in the ordinary order and **+0.40% [−0.20%, +1.01%]** in LTPSIZE-first order. Comparing the two identical labels gave +0.24% and +0.21%. The small earlier declines did not reproduce. The demonstrated failure was the hot call that the partial implementation left in place.

## Work removed, validation and configuration

| Live ordinary lookup | Reference or partial | Two seven-byte replacements | Corrected source |
|---|---:|---:|---:|
| Original predicate order | 139 host instructions, 2 calls | 133 instructions, 1 call | 132 instructions, 1 call |
| LTPSIZE first | 131 host instructions, 2 calls | 125 instructions, 1 call | 124 instructions, 1 call |

All eight timed executables matched their expected warm and cold guest behavior. The index-on/off checks included ordinary replay, explicit exact-PC ranges, sealed instruction-count replay, faults, and debugger operation. The interrupt and watchpoint fixture reproduced all 3,195 register rows and 108 SysTicks across the builds. The shipping patches reproduced six complete tested x86-64 binaries across the two predicate orders and three mask configurations, including the prefetch build without the mask patch, the mask installed and disabled, and both options enabled.

Apply the firmware-index fill, by-reference lookup, direct ARM getter, and prefetch patches in their documented order. Then apply the cflags-mask patch and define `CONFIG_TCG_LOOKUP_CFLAGS_MASK=1` when building both `accel/tcg/cpu-exec.c` and `tcg/supercache.c`. The optional `--enable-tcg-arm-ltpsize-first` selects the second predicate order. The corrected mask patch also applies to the earlier standalone mask study's source. [Prefetch patch](../../scopt/patches/qemu-arm-fw-slot-prefetch.patch) · [Mask patch](../../scopt/patches/qemu-lookup-cflags-mask.patch) · [M4 and M55 predicate results](2026-12-03-arm-predicate-order.md)

The combined ELF has SHA-256 `9b66f77a14a44009a68b06f420abc69313f6125cfd7ef2b2b844ea14e5b66464`. Its full-mission follow-up uses the prefetch-only O4 control `5eab3e20d0389f501ef71dba7c8e72ed83840ec10cd184bb2643c82636b30e68`. The component percentages measure the replayed lookup sequence. Whole-mission callback throughput remains pending.
