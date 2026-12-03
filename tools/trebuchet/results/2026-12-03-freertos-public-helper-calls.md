# Public helper-call relaxation across three FreeRTOS programs

The release scopt pass `--relax-helper-calls` measured **−0.89% [−2.96%, +1.22%]** incrementally over full O4 with the SuperCache already near QEMU. The experiment does not establish a throughput advantage or a regression at the application level. Each of the three firmware estimates also spans zero. The option remains off by default. [Pass implementation and prior component results](2026-12-03-late-helper-calls.md)

| Firmware | Public call sites changed | O4 WHOPR regions | Throughput change | Paired 95% interval |
|---|---:|---:|---:|---:|
| Compute | 10,086 | 70 | −2.05% | −6.74% to +2.86% |
| Kernbench | 8,884 | 40 | −0.41% | −2.77% to +2.01% |
| Libbench | 7,712 | 9 | −0.19% | −4.74% to +4.57% |
| Equal-weight suite | | | **−0.89%** | **−2.96% to +1.22%** |

Each matched pair reused the exact guest, near-address training snapshot, runtime, profile and helper selection. Both arms had four-partition WHOPR, LLVM helper specialization, maximal native inlining, immutable sealed execution, and the FastDyn release plugin. Offline checks verified the changed instruction bytes, original pool target and unchanged native return address at every edited site. Within each firmware the two arms had identical WHOPR region/member layouts and edit digests before the public-call rewrite. Each final input produced the expected result with zero additional translations. The Cortex-M board provided 32 external IRQs and a 25 MHz clock.

## Dynamic exposure

The pass replaces a six-byte call through a pool with a same-width direct host call. Any benefit comes from the dispatch instructions around the call. The helper's own computation still runs. The measured +8.17% in the earlier ordered lookup replay used a much higher concentration of these calls than the complete programs.

| Six profiles of the direct arm | Runnable samples | In a verified private WHOPR member | In a native helper unwound to an edited public call | In a native helper unwound to a private pooled call | At an edited public call opcode |
|---|---:|---:|---:|---:|---:|
| Compute | 8,096 | 4,526 | 682 | 442 | 3 |
| Kernbench | 7,367 | 834 | 521 | 380 | 1 |
| Libbench | 3,641 | 2,597 | 35 | 288 | 0 |

The profile samples executing helper instructions as well as dispatch. An unwind identifies the caller, and its count includes all time inside that helper. The public pass leaves 16,646 pooled helper sites in Compute's private members, 5,817 in Kernbench and 910 in Libbench. These observations motivated the separate private-member pass. [O4 pass options](../../scopt/docs/O4.md)

## Timing and investigation of slow runs

Twelve randomized paired blocks covered all three final inputs per firmware, giving 108 pairs. The primary estimate uses every first attempt. It averages the three input log ratios within each workload and block, then reports the paired t interval across blocks. The suite gives all three workloads equal weight. This cohort used CPUs 25 and 11. It was registered after the four-way placement comparison had started, with identical qualified caches and its own randomized order. [All timed pairs and host measurements](2026-12-03-freertos-public-helper-calls-pairs.csv)

Compute's largest slowdown came in block 6, input 3. The near-pooled arm took 1,122 ms with its worker's physical sibling 33% busy. The direct arm took 1,882 ms with that sibling 99% busy. The largest slowdowns in Kernbench and Libbench coincided with sibling occupancy moving from 83% to 100% and 11% to 53% respectively. Across all 36 pairs per firmware, the correlation of the change in worker-sibling load with log throughput was −0.93, −0.76 and −0.94 respectively. Host contention explains the large excursions. The data lack the precision to attribute the remaining small differences to the instruction rewrite.

Twenty-five pairs met the prespecified zero-fault, memory-pressure and sibling-load limits. Only Compute had complete three-input blocks after applying those limits. Its two qualifying blocks gave −0.92% [−2.70%, +0.89%]. The separately registered four-way campaign tracks the far/near placement change and full O4 versus plain FastDyn. Its whole-pipeline speedup is a different comparison.
