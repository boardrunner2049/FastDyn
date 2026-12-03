# Dynamic TB lookup after guest memory on Cortex-M4

**O4 keeps its current dynamic lookup path.** Reusing the ARM translation key after a guest memory access gave **0.31% higher throughput** in a translated Cortex-M4 loop, with a paired 95% interval of **−0.18% to +0.83%**. The isolated helper became faster, but the optimization retained the lookup of the next TB. This experiment produced no ArduCopter mission speedup measurement.

## Measured workload

The Thumb caller reads RAM, adds the value to a counter and executes `BX r12`. Successive iterations select two different public guest entries. Each increments a second counter and returns through `BX LR`, which performs its own ordinary lookup. Each process verified both guest counters after 100,000 warmup iterations and 30 million measured iterations. The endpoint was process CPU time per guest iteration on host CPU 3, using the same QEMU ELF in all arms (SHA-256 prefix `5829863d`).

The original x86-64 lookup uses a six-byte indirect `CALL [RIP+disp32]` through the TB's local helper-pointer pool. The prototype replaced it with a six-byte `CALL [RBP+disp32]` through a slot relative to the vCPU environment. Each addressing form could invoke either the generic helper or the wrapper that reads the live guest PC and Thumb bit and reuses the remaining validated key. Host breakpoints during the measured phase verified both callee PCs and the identical profiling return PC for both helper selections. The scratch probe used an unused slot in its integer-only test VM. A release implementation would need separate host-owned state, initialized to generic and activated only at a quiescent vCPU boundary after validating the active memory dispatch.

| Addressing form | Helper | Median ns per guest iteration | Paired throughput change vs original (95% interval) |
|---|---|---:|---:|
| RIP-relative pool | Generic | 24.229 | Reference |
| RBP-relative slot | Generic | 24.326 | −0.52% [−1.33%, +0.23%] |
| RIP-relative pool | Specialized | 24.202 | +0.10% [−0.53%, +0.77%] |
| RBP-relative slot | Specialized | 24.212 | +0.31% [−0.18%, +0.83%] |

With the RBP slot held fixed, specialization gave +0.84% [+0.13%, +1.76%] in this run. A second crossover with the same addressing form gave −0.31% [−0.86%, +0.18%]. With the specialized helper held fixed, changing the addressing form gave +0.21% [−0.15%, +0.58%]. The four-arm run used 12 complete blocks with balanced arm order. Changes are geometric means of within-block throughput ratios. Intervals are percentile bootstrap estimates over 50,000 paired block resamples.

## Where the savings went

- **Isolated helper.** A C loop in the same live VM called each helper with those same two warm PCs and compared its returned pointer with the expected TB. Across 16 paired blocks, the median fell from 11.004 to 9.926 ns. The paired mean saving was **0.995 ns per lookup**, or +9.86% throughput [+8.14%, +11.62%].
- **Translated loop.** Host single-stepping measured 162 instructions through the generic lookup and 107 through the specialized version. The wrapper used 10 instructions in place of 65 in `arm_get_tb_cpu_state`. The other 252 instructions per iteration stayed the same, including the second generic return lookup. The real loop uses the returned pointer to transfer control into translated guest code. Its timings show that the isolated saving does not add directly to iteration time. Hardware performance counters were unavailable for a cycle-by-cycle breakdown.
- **Upper-bound diagnostic.** A separate 12-block crossover kept the same indirect call and return PC but supplied the host entry selected from the two known targets. Both actual destination TBs, the guest counters and the second ordinary lookup remained in use. Bypassing the first full lookup saved **7.141 ns per iteration** [6.975, 7.331], or **+42.72% throughput** [+41.56%, +44.09%]. This two-target oracle is specific to the fixture. It locates the larger opportunity in eliminating work that the key-specialized helper still performs.
- **ArduCopter coverage.** Screening the existing mission trace found 1,385 candidate sites and 22,031,033 training lookups across four translation keys. Two of the keys accounted for all 648 associated active lookup samples, out of 3,456 attributed lookup samples. These counts precede publication constraints and do not establish runtime savings.

A four-slot table could share these keys across callers with no added warmed comparison. The whole-loop measurement does not justify adding its activation, reset and mapping-lifetime machinery to O4. The two-target diagnostic gives a reason to prioritize cases where offline proof can remove the full lookup.
