# Computing the native entry address on firmware TB hits

Replacing the final native code-pointer load with address arithmetic increased sealed ordered-lookup throughput by **8.14% [7.40%, 8.93%]** across 14 qualified blocks. It changed four executable bytes in total across the two next-TB helpers. The cache, live guest state checks, branch targets, registers, and instruction boundaries matched. The arithmetic prototype gained **8.09% [7.31%, 8.91%]** over the packaged compact-slot executable in the same blocks. The separate per-task ArduCopter effect remains open.

## Why the pointer can sometimes be computed

The firmware slot produces a QEMU `TranslationBlock *`. A hit checks its translation flags, then reads `tb->tc.ptr` before jumping to native code. In the qualified broad-memory O4 ArduCopter cache, every one of the 2,030,911 committed public records put the native entry 192 bytes after its descriptor. QEMU allocated 152-byte descriptors on this host and aligned public code to the next 64-byte line. The original steady profile supplied 74,966,541 exact non-promoted lookup hits. Each destination key mapped to public records with that same offset.

Fourteen private WHOPR entry points had a different layout. Thirteen used a 304-byte offset and one used 912 bytes. Other internal members had additional displacements. The entry PCs collectively received 449,513 of the original profile's hits (0.60%). That is an upper bound on affected hits from those destinations in this training sample. Private dispatch, mapping changes and different phases can change the executed mix. The measured sealed cache was `aefb3d0dea8d92f7ff832f426ac2148aebf0da18519d799a308a9863975eaf62`.

## Native control

The equality check runs when a descriptor is inserted. A differing code address leaves the flat slot empty, so QEMU retrieves the real target through ordinary lookup. Both controlled builds use this same check. The timed instruction at each successful firmware lookup was a seven-byte x86-64 MOV from descriptor offset 32 in the control and a seven-byte LEA with displacement 192 in the candidate. Only their opcode and displacement differed at each of the two entry points. The ELF build identifier also changed.

| Comparison | Qualified / planned | Throughput change and paired 95% interval | All first attempts |
|---|---:|---:|---:|
| LEA vs MOV, identical executable layout | 14/16 | +8.14% [+7.40%, +8.93%] | +7.50% |
| LEA vs packaged compact-slot runtime | 14/16 | +8.09% [+7.31%, +8.91%] | +7.62% |

Four arms used a balanced Williams design. Each verified sealed cache replayed 524,288 chronological flight destinations four times. The vCPU, I/O thread, sibling activity limits and pressure gates matched the [compact firmware index experiment](2026-12-03-compact-firmware-index.md). An independent sample of three real missions had zero interrupts landing on the exact host MOV. Statistical samples at a single instruction do not isolate the latency of producing the next jump target. The fixed-layout timing experiment measures the effect directly on the replay.

## Other host mappings

With separate writable and executable JIT mappings enabled, the same live test guest produced native entry pointers 114,794,304 bytes **below** the writable descriptor. The +192 cold test correctly rejected them. Extending a checked loop from 24 to 88 iterations then increased ordinary hash lookups from 112 to 240; the production compact runtime stayed at 31 for both loop lengths. This prototype therefore needs efficient handling for other layouts before promotion.

A second design stores the code address beside the descriptor when the slot is filled. One implementation stores the exact native pointer in a 16-byte slot, independently of the writable/executable mapping distance. Another uses an eight-byte atomic slot with a compact descriptor offset and signed 32-bit code displacement. A displacement the latter cannot represent routes through ordinary lookup. Both variants retained 31 hash lookups at each loop length with both mapping settings. A follow-up instead used QEMU's existing per-CPU jump cache when a flat slot missed. It restored the same 31 ordinary lookups for both loop lengths with split mappings and when the descriptor exceeded the compact range. Matched throughput tests are in progress for these generalizations.

## Handling both executable mappings

The four-byte version computes two addresses from the same slot. One base yields the real TB descriptor and the second yields its predicted executable entry. QEMU initializes the bases once from the realized TCG allocation, cache-line alignment and writable/executable mapping displacement. Each cold fill compares the actual code pointer to the prediction. A private or foreign entry that fails that check uses the existing per-vCPU jump cache. A warm flat hit pays no extra geometry check, and the slot stays four bytes wide.

| Implementation vs existing four-byte index | Sealed chronological replay | Split writable/executable JIT |
|---|---:|---:|
| Constant 192-byte displacement with per-vCPU jump-cache fallback | +3.17% [+1.09%, +5.29%], 11/12 blocks | −23.53% [−24.08%, −22.98%], 12/12 |
| Separate descriptor and code bases, four-byte slots | **+6.98% [+6.36%, +7.61%]**, 12/12 | **+25.14% [+22.42%, +27.92%]**, 10/12 |

The constant-displacement fallback restored the original number of full hash lookups, but every split-mapping hit still missed the flat index first. The dynamic path executed 212 native instructions and 26 conditional branches. The two-base path remained in the flat index and executed 165 instructions and 24 conditional branches. On the sealed trace, the constant-displacement fallback also lost 4.60% against the first arithmetic prototype despite executing the same 165 instructions. Register assignment and code placement changed between those builds. Their individual effects remain unresolved. All 12 first attempts of the two-base comparison gave +7.50% sealed and +25.14% split.

A genuine private SC7 region had a 160-byte descriptor-to-entry displacement in a separate diagnostic. The two-base build retrieved that exact entry from the per-vCPU jump cache. After a real mapping eviction, ordinary lookup ran once and returned the same entry. With a deliberately unrepresentable descriptor, adding 64 guest loop iterations generated 128 extra flat misses but no additional full hash lookups.

Two alternatives stored extra data in every slot. Eight-byte slots with a signed relative address gained 3.49% [+0.03%, +6.35%] vs compact, and 16-byte slots with a full pointer gained 2.68% [+0.74%, +4.67%]. Only five of the 16 four-arm blocks qualified under host pressure. All first attempts gave +3.31% and +1.74% respectively. Both correctly took the original 31 full hash lookups under both mapping policies. Given the retained four-byte footprint, wider coverage, and reproduced component gains, the two-base design advances to production-option validation and independent full O4 timing.


## Source-package layout control

A separate 12-block series tested three executables on both guests. The enabled and disabled builds came from the same first source refactor. The third executable was the original compact index release. All twelve blocks qualified for each guest. Intervals are paired 95% intervals on the geometric mean of vCPU-time ratios.

| Comparison | Sealed ordered replay | Split writable/executable JIT |
|---|---:|---:|
| Enabled versus original compact index | +5.28% [+3.65%, +6.94%] | +27.72% [+26.82%, +28.62%] |
| Disabled versus original compact index | −0.57% [−1.35%, +0.21%] | +27.87% [+27.01%, +28.74%] |
| Enabled versus disabled in the same refactor | +5.89% [+4.33%, +7.47%] | −0.12% [−0.89%, +0.66%] |

The first packaging refactor changed GCC's register allocation even when entry-address derivation was disabled. On split W/X, that disabled executable reproduced the entire headline improvement. The prototype's +25.14% remains an observed difference between executable builds. This measurement does not establish how much split-W/X throughput the address computation itself contributed. The positive effect in the chronological sealed replay persists in the enabled-versus-disabled comparison. A subsequent package preserves the original disabled hot path.


## Maintained option and same-address check

Build 64-bit system TCG with `--enable-tcg-compact-firmware-index --enable-tcg-firmware-entry-bias` to enable both the four-byte index and executable entry calculation. Leaving the second option disabled retains the compact lookup path. The final disabled binary's generic and proven-state lookup helpers matched the original 187 and 195 native instructions, respectively, apart from an assertion's source line on its cold failure path.

After QEMU allocates its TCG arena, it records one executable-entry bias using the actual writable-to-executable mapping delta and the descriptor alignment used by `tcg_tb_alloc`. Both the JIT fill and the QHT refill compare each actual `tc.ptr` against the derived address before publishing the compressed slot. A warm hit still checks the original live translation key. An unrepresentable or differently placed TB retains its full pointer in the existing per-vCPU jump cache, which validates the virtual PC and key before returning its real `tc.ptr`.

In the reviewed runtime, `tb_gen_code` initializes the JIT pointer before publication. SuperCache initializes it when restoring the public TB, preparing an SC6 variant, preparing a safe or trusted SC7 member, or registering the safe composite region entry. A member can have a different body offset. All of these address assignments precede publication of that descriptor as a destination. Physical invalidation clears the associated flat slot and matching jump-cache pointer. PC-relative invalidation and full flushes clear both caches. Per-page TLB eviction also clears the preceding page for cross-page TBs. The firmware table is installed only by the ARMv7-M board path. The same full-PC hashed tag and invalidation behavior already used outside that range applies inside it.

The production candidate was `b478075de2229a1d2ef2ae34c02b796b7c12051801dbf9c21f7064384d24b9c5`. Its original-compact control was `b343e9a326b13fe575a7be47cf7cf5a704b8a72711a6a717e72748a171cb1a91`. A second control changed exactly ten bytes of the production ELF. At each of the two validated hit sites, it replaced a seven-byte addition of the independent executable bias with a seven-byte read of `tc.ptr` from the actual descriptor. All code, data, branches, register assignments and native addresses outside those two instructions stayed identical. DWARF confirmed the field offset of 32 bytes. Both arms completed guest checksums and sealed replay. Each row below uses independent, order-balanced vCPU-time trials.

| Comparison | Ordered sealed replay | Two-target split-WX JIT |
|---|---:|---:|
| Final package versus original compact release | +6.31% [+4.62%, +8.03%] | +27.29% [+25.69%, +28.90%] |
| Final package versus its corrected disabled build | +7.52% [+6.69%, +8.35%] | +27.44% [+25.53%, +29.37%] |
| Same-address change of the two instructions | **+7.52% [+5.95%, +9.12%]** | **+0.24% [−0.57%, +1.07%]** |

All twelve same-address pairs qualified for each workload. The first attempts gave +8.27% on ordered replay and −0.10% on split W/X. Computing the executable address accounts for the ordered-replay gain. The two-target guest repeatedly visits the same descriptors and showed no resolved gain from the changed instructions in isolation. The much larger split-W/X difference between independently compiled executables therefore cannot be assigned to removing that descriptor load. No PMU measurements identify the remaining microarchitectural cause.

The full five-waypoint comparison with the compact-index O4 control is registered for eight paired blocks. Both arms require WHOPR, helper inlining and specialization, and broad memory-call TB chaining. The candidate passed the executable, catalog, exact board/binary and cold-behavior preflight and its independent producer was launched. Whole-mission per-task throughput is pending. [Live Cortex-M4 fallback test](../experiments/firmware_index/check_entry_bias.py)
