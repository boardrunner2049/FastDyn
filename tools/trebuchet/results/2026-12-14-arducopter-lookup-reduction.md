# Removing ArduCopter next-TB lookups

Default IRQ-safe scopt O4 measured **−0.80%** against ordinary warm FastDyn over six paired five-waypoint flights. The 95% interval was **−5.52% to +4.15%**. About 40% of samples taken during active scheduler callbacks fell in next-TB lookup or its callees on either cache. This study tracks changes against that baseline. [Mission and sampling results](2026-12-14-warm-cache-throughput.md#default-o4-versus-ordinary-warm-on-the-arducopter-mission)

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
