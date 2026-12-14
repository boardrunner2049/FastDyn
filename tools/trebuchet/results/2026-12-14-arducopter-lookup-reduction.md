# Removing ArduCopter next-TB lookups

Default IRQ-safe scopt O4 measured **−0.80%** against ordinary warm FastDyn over six paired five-waypoint flights. The 95% interval was **−5.52% to +4.15%**. About 40% of samples taken during active scheduler callbacks fell in next-TB lookup or its callees on either cache. This study tracks changes against that baseline. [Mission and sampling results](2026-12-14-warm-cache-throughput.md#default-o4-versus-ordinary-warm-on-the-arducopter-mission)

## Paired task throughput on the release QEMU

Six further balanced blocks each ran four configurations on the same ArduCopter executable, QEMU, plugin and five-waypoint mission. All 24 flights confirmed GPS and estimator readiness before AUTO, completed the mission and landed. All started on their first attempt and restored cache entries. Each comparison used the ordinary flight's callback counts to weight per-task CPU cost within the block. The 82 common callbacks covered **99.999895%** of ordinary active callback time. Intervals are paired 95% intervals on the six log throughput ratios. [All per-task rates of change, sample counts and intervals](2026-12-14-arducopter-lookup-reduction-tasks.csv)

| Configuration | Throughput versus ordinary warm | Throughput versus default O4 |
|---|---:|---:|
| Default IRQ-safe O4 | +0.70% [−0.60%, +2.02%] | Reference |
| O4 with helper-wrapper folding | **+0.86% [+0.09%, +1.64%]** | +0.16% [−1.55%, +1.90%] |
| O4 with lookup-state reuse and fast RAM returns | −0.63% [−2.51%, +1.29%] | **−1.32% [−2.24%, −0.40%]** |

**Helper-wrapper folding.** The compiler changed 6,384 pool words across 4,251 public TBs. At 13,242 call sites the original call instruction and return address stayed in place, and the pool pointed directly to the wrapper's verified callee. Those sites accounted for 66,284,194 training calls. The underlying software floating-point operation still runs. In an independent default O4 flight only 114 of 8,110 task-active samples landed inside the nine wrapper bodies (1.41%). Public and private direct-call relaxation also ran, but the cache was too far from the executable and neither pass emitted an edit. The folded configuration beat ordinary warm in all six pairs. Its difference from default O4 is unresolved.

**Lookup-state reuse and fast RAM returns.** This configuration was slower than default O4 in all six blocks. Both changes shorten a lookup while still resolving its destination at runtime. Their edited sites accounted for 14,904,650 training lookups. Adding the RAM-return miss paths grew 1,710 TBs by 82,080 native bytes in total. Of the 619 relocated TBs, 307 were active and accounted for 2,788,751 training lookups. The three largest contributions to the fixed-work CPU increase came from flight-mode update (+0.519 percentage points), AHRS read (+0.265) and motor output (+0.118). These data locate the regression in the combined configuration. The cost attributable to each change or to relocation has not been established. Separate state-only and RAM-return-only configurations are under test. Both options remain disabled by default.

## Chaining PC-relative direct calls

The existing `--chain-multi-bl` pass knew the target of a decoded Thumb call. Its native-code proof still asked whether the translated block wrote an absolute constant into PC and LR. On this firmware QEMU commonly computes both from the live entry PC. That prevented chaining even when every execution computes the correct addresses.

The compiler now proves the guest target and Thumb return address as displacements from the entry PC, for every aligned Thumb entry and every native path that reaches the lookup. It uses 32-bit arithmetic, including wraparound. The existing requirements on CPU state, plugin effects, guest bytes, source and destination identity, ROM mapping and loader chaining still apply. Accepted sites use QEMU's existing source-owned link slot, with no additional runtime test. [Pass option and proof conditions](../../scopt/docs/O4.md)

| Evidence on the Courbet Cortex-M4 capture | Count |
|---|---:|
| Previously unchained public call sites given a native slot | 1,548 |
| Sites executed in the steady training profile | 658 |
| Steady lookups attributed to those sites | 2,704,595 |
| Share of steady static-target lookups | 5.19% |
| Share of all 104,594,654 steady lookup hits | 2.59% |

The final candidate retains all 12 private regions and all 24 accepted helper inlines from the default O4 build. Inspection verified the code before each replaced lookup and the source-slot markers in the written cache. A separate implementation produced the same cache bytes. The ARM fixture retained the stacked-PC checksum `54df0f3c` across 24 SysTick interrupts in both absolute and PC-relative translation modes. The fixture also exercised execute-never memory protection, a warmed breakpoint, single-step execution and rejection on runtime option mismatch.

The recorded hits measure how often the old path ran during training. Actual retired lookups depend on whether QEMU installs and retains each link during replay. The candidate has a separate per-task throughput comparison against ordinary warm and default O4. Until that comparison completes, the default stays unchanged.

The guest SHA-256 starts with `d40074bccdea`, the QEMU SHA-256 with `5829863d744b` and the training snapshot ID with `1075ce2b5504`. The O4 candidate adds only `--chain-multi-bl` to the IRQ-safe default. Its cache SHA-256 is `513ef9cd3c89071827d8969607b567826e634cf01033017f6990789f97dc3eca`.

## Chaining unconditional branches and page fallthroughs

The separate `--chain-pure-static` option covers integer-only public TBs that end in an unconditional branch or continue on the next guest page. The compiler proves the outgoing guest PC and CPU state and preserves the body, including writes to LR. A guest memory access, opaque helper or PC-modifying callback makes the source ineligible. [Compiler and training options](../../scopt/docs/O4.md)

| Transfer | Additional sites | Executed sites | Steady training lookups |
|---|---:|---:|---:|
| Unconditional Thumb branch | 237 | 133 | 921,899 |
| Page fallthrough | 55 | 21 | 131,893 |
| Combined | 292 | 154 | 1,053,792 |

Comparing the combined candidate against the call-chaining candidate above found changes in exactly these 292 public records and bodies. The two passes together cover 3,758,387 lookup hits, or **3.59%** of the recorded steady total. Each transfer type passed its own interrupt, memory-protection, debugger and option-mismatch fixture on the mission QEMU. The combined cache SHA-256 is `09b1eeabda79a2d9945fec3f0e93c3e60a307c60e678b0b0ffb908d9b7b4c1b3`.

Two separate qualification flights also examined the installed machine code at final landing. With call chaining alone, 1,237 of 1,548 slots linked to the expected public destination, accounting for 2,704,524 of 2,704,595 historical hits. With both passes, 1,237 call slots and 270 of the 292 additional branch and fallthrough slots linked to their expected destinations. In that flight the linked sites accounted for 3,758,318 of the 3,758,387 historical hits. Every remaining slot targeted its original QEMU reset path. The observer read the live jump displacements at landing without changing the translated code. This confirms real runtime linking. A separate timing series measures its effect on task throughput.

All 139 focused compiler tests passed. The full unit run had 2,605 passes, 527 skips and 22 failures. The same 22 test IDs failed on the unmodified parent. Twenty-one tests expect older packaging or audit behavior. The remaining test checks a host-inlining fixture pinned to an earlier QEMU commit.

## Preserving helper and plugin placement in the mission runner

The ArduCopter runner cleared all `QEMU_SC_*` environment variables between phases. This inadvertently discarded two campaign settings, `QEMU_SC_NEAR_HELPERS=1` and `QEMU_SC_STABLE_PLUGIN_LAYOUT=1`. A direct five-byte x86 call needs its target within signed 32-bit displacement range. Clearing the first setting placed the cache far outside that range. It prevented a fair evaluation of offline rewriting from a pooled helper call to a direct call.

On the same Cortex-M4 QEMU executable (`f67f6ae24511`), the original ordinary cold capture put the cache at `0x7fff70000000`. Neither setting appeared in the QEMU child. Preserving the settings placed the new cache at `0x555565600000`. The child had both settings enabled, and its mapping agreed with the capture header. The distance from the start of the arena to `helper_lookup_tb_ptr` was **266,107,216 bytes**, within reach for a direct call at the start of the arena. Individual call sites still require a displacement check by the offline writer.

Both ordinary warm and O4 now inherit the requested placement through capture, profiling and replay. Each phase still scopes its own diagnostic options. The change adds no guest execution overhead. These address checks establish eligibility for the new experiment. They do not quantify task throughput. [QEMU placement option](2026-12-03-near-helper-cache.md) · [Plugin layout option](2026-12-03-supercache-plugin-layout.md)

The original pinned package had one Cortex-M3-specific helper and refused Cortex-M4 at startup with specialization enabled. The replacement catalog retains 98 model-independent variants and supplies a Cortex-M4-specialized NZCV helper in the remaining slot. Both benchmark arms use the same resulting QEMU executable. The corrected O4 capture contains 50,836 TBs and 240,622 typed pooled calls. All 240,572 call sites that resolve to verified QEMU function entries are within direct-call range. A full mission counted 384,608,911 helper invocations across 42,211 executed sites. Writer eligibility and per-task throughput are measured separately.
