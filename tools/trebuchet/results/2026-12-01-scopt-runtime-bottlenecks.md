# Runtime bottlenecks with scopt O4

On the five-waypoint ArduCopter mission, the largest named host function was `helper_lookup_tb_ptr`. It accounted for 12,719 of 35,448 active-callback instruction-pointer samples (35.9%). All translated host code together accounted for 33.4%. The separate ARM translation-state builder accounted for 5.2%. Every flight loaded the same FirmBOLT O4 guest and scopt O4-IRQ cache, used four WHOPR partitions, preserved interrupts and instruction counting, and recorded zero live guest-code hash checks.

## Where the lookups come from

On two of the four flights, the observer also read the helper's return address and guest PC while the vCPU was stopped. For 6,315 samples it matched the caller instruction in the optimized public cache to the exact production helper and uniquely identified the source TB in the training snapshot. Each matched TB had one indirect host dispatch exit. 48 sampled stack returns fell outside the public TB records and were excluded.

| Source guest instruction | Samples | Share of attributed lookups |
|---|---:|---:|
| Direct Thumb call (`BL`) | 2,708 | 42.9% |
| Other static transfers | 264 | 4.2% |
| Returns | 3,013 | 47.7% |
| Other indirect transfers and fallthroughs | 330 | 5.2% |

All 2,708 sampled direct calls crossed a 1 KiB guest page boundary and had a destination in the capture metadata. Independently decoding the Thumb instruction reproduced the observed guest PC in every one. Across all attributed samples, the most frequent destination from the existing steady-phase training profile matched 4,851 (76.8%). Its top two matched 5,304 (84.0%). These percentages weight sites by time sampled inside the lookup helper. They measure guest-PC predictability. Linking still requires a matching live translation state and a valid destination block.

**First scopt candidate.** Apply guarded TB-chaining to frequent direct calls across guest pages. Start with the target encoded in the guest instruction. The current public chaining guard admits Cortex-M3. It lacks the live Cortex-M4 floating-point context checks needed on this mission, and the production receipt recorded zero additional public static or return links. The private region path has an M4 guard that can inform the public implementation. The two observed flights matched a top-two training destination on 2,019 of 3,013 return samples (67.0%), making hot returns a second candidate. Keep existing invalidation, interrupt, instruction-count, breakpoint and translation-state semantics, with an ordinary lookup whenever the guard fails. The prior wider private-region campaign gave inconclusive results. Guard cost and incremental link coverage need paired timing on the qualified artifact. [Public chaining guard in the measured compiler](https://github.com/boardrunner2049/FastDyn/blob/faca869d6ed7087de66671b021fed3e4cb48f9e5/tools/scopt/scopt/analysis/return_edges.py#L487) · [Earlier M4 experiments](2026-11-30-arducopter-optimizer-fixes.md)

## Shorter runtime lookup experiment

A separate candidate used the same direct firmware index. It fetched the candidate block early, inlined ARM translation-state and control-flag construction, compared the complete live key, and rechecked the slot before returning. Debugging, tracing, misses and alternate execution states retained the ordinary path. Both arms used one candidate QEMU executable and the FirmBOLT O4 guest with SuperCache disabled. This paired experiment isolates the runtime change. Its measured gain applies to those uncached flights. The full scopt O4 cache and the proposed public chaining change require their own timing.

| Short lookup vs ordinary lookup | Callback throughput change, approximate 95% interval |
|---|---:|
| AHRS | +4.69% [+0.65%, +8.90%] |
| Flight mode | +4.07% [+0.78%, +7.48%] |
| Fixed task mix | +4.75% [+1.66%, +7.92%] |

The eight flights all reached waypoint five and landed. Four balanced pairs used the control arm's callback counts as weights. 82 of 83 callbacks had active samples in every run, covering at least 99.999% of measured callback time. Minimum scheduler tick retention was 99.59%. Maximum vCPU run-queue wait was 0.14% of wall time. Intervals use a paired t calculation on the four block log ratios. The four fixed-mix gains were +3.58%, +6.74%, +2.64%, +6.09%.

## FreeRTOS with sealed O4

| Firmware | Work-window samples | Generic lookup helper | Translated host code | Two interrupt-controller routines |
|---|---:|---:|---:|---:|
| compute | 6,067 | 7.5% | 65.9% | 7.4% |
| kernbench | 7,497 | 4.2% | 21.0% | 22.5% |
| libbench | 2,998 | 4.8% | 88.1% | 0.3% |

Each firmware used all three final inputs, a fresh copy of its matching sealed O4 cache, and immutable restore. All returned the reference outputs. Samples spanned START to DONE, including guest interrupt work. The interrupt-controller column combines `nvic_recompute_state` and `nvic_rettobase`. The ArduCopter samples above cover active application callbacks with interrupts and other guest threads excluded. [FreeRTOS configurations](2026-12-01-freertos-immutable.md)

## Measurement details

A separate observer interrupted the vCPU at randomized intervals, read its host instruction pointer and immediately resumed it. ArduCopter samples ran from AUTO start to landing and checked the main-thread, scheduler-task and exception markers on the stopped vCPU. Sampling ran separately from throughput timing. Shares describe sampled instruction pointers and can include interrupt-delivery bias. They do not give instruction-level cycle counts. Per-flight helper shares were 36.1%, 36.0%, 35.4%, 36.0%. A preliminary launch whose configuration change invalidated the cache was discarded before analysis.

The profiled QEMU SHA-256 was `7477206939c267c40d41f3ff478000c85d86ca3910219982606826f6e5249040`. The optimized cache ID was `0dd7650c1415739ff6278b25a872bd275b25f5c66b53c88c087cfbd7eeb97ca7`. The scopt compiler revision was `faca869d`. The separate runtime experiment used QEMU SHA-256 `87d1698186c4750fc7d7df01f6cc1af88d4384a367117c0181e6a135612573d3`.
