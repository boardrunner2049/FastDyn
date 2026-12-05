# Trebuchet O4 on FreeRTOS and ArduCopter

The full FirmBOLT and scopt pipeline improved active-work throughput by **23.15% over stock FastDyn** across six workloads. Every workload gained. On the five FreeRTOS workloads that stock QEMU could also run, the full pipeline improved throughput by **23.40% over stock QEMU**.

| Comparison | Throughput change | 95% paired-block interval | Workloads |
|---|---:|---:|---:|
| Stock FastDyn vs stock QEMU | −3.14% | −3.31% to −2.97% | 5 |
| Full O4 pipeline vs stock FastDyn | +23.15% | +22.93% to +23.37% | 6 |
| Full O4 pipeline vs stock QEMU | +23.40% | +23.21% to +23.59% | 5 |
| FirmBOLT emulator profile vs stock FastDyn | +17.15% | +16.93% to +17.37% | 6 |
| Ordinary warm SuperCache vs stock FastDyn | +0.17% | −0.06% to +0.37% | 6 |
| scopt O4 warm SuperCache vs stock FastDyn | +9.84% | +9.65% to +10.02% | 6 |

Each row gives the geometric mean of the eligible workload throughput ratios. Positive values mean faster execution. The intervals come from 10,000 paired-block bootstrap draws and describe repeatability on one host.

| Workload | FastDyn / QEMU | Full / FastDyn | Full / QEMU | FirmBOLT / FastDyn | Warm / FastDyn | scopt warm / FastDyn |
|---|---:|---:|---:|---:|---:|---:|
| compute | −1.14% | +10.37% | +9.11% | +4.20% | +0.48% | −0.67% |
| fwbench | −1.37% | +28.56% | +26.80% | +26.62% | −0.92% | +8.71% |
| kernbench | −8.42% | +22.34% | +12.04% | +20.24% | +1.66% | +4.60% |
| libbench | −3.13% | +57.99% | +53.05% | +34.93% | −1.23% | +36.70% |
| algobench | −1.43% | +22.36% | +20.61% | +17.52% | +0.17% | +14.25% |
| ArduCopter | — | +3.97% | — | +2.77% | +0.88% | −0.43% |

## Timing and coverage

The five FreeRTOS applications share a Cortex-M3 board and kernel. We trained on three inputs per application and timed three other inputs in 12 balanced blocks at matching guest instruction boundaries. All 1,080 runs returned the expected words. Across its 180 windows, stock FastDyn took **187.358 s**, compared with **149.491 s** for the full pipeline. Summing these times gives **25.33%** more completed work per second. Giving each application equal weight gives **27.40%**. Including emulator startup and shutdown lowers the latter gain to **22.06%**. These process timings exclude private file preparation and offline compilation.

For ArduCopter 4.6.2 on Courbet, we measured the sampled time for active scheduler callbacks during a five-waypoint AUTO mission, weighted by the uncached reference's invocation mix. The matched 81 of 83 task slots accounted for more than 99.99% of assigned task time. Two three-arm cohorts each ran all six order permutations. All 36 flights landed. The full pipeline raised fixed-mix task throughput **3.97%** and reduced kernel vCPU running time **2.02%**. Average AUTO-start-to-landing time was 20.38 s on stock FastDyn and 20.10 s with full O4. The paired wall-time interval included zero change (−5.39% to +2.04%). Training and evaluation flew the same mission. Stock QEMU lacked a matching Courbet plant and peripheral setup.

## Regressions and controls

- **Stock FastDyn.** Holding the FreeRTOS guest and native MPS2 board constant, the clean FastDyn emulator pin ran 4.67% slower than packaged QEMU. On the pinned generic board, adding the FastDyn launch, plugin and RAM configuration cost a further 0.73%. These controls place much of the gap in the engine builds. Upstream version, toolchain and distribution packaging changed together.
- **Ordinary warming.** Libbench restored only 530–532 translations per window across about 155 million translation-block entries. Even the uncached JIT reuses blocks after their first execution. An empty recording cache with zero restores still cost 1.35% on libbench. Turning off guest-code hashing also left a loss. Across FreeRTOS, ordinary warming changed throughput by +0.03% inside the workload and −2.80% with process startup and shutdown. Outside the markers, warm runs averaged 47.6 ms per process and uncached FastDyn averaged 17.0 ms.
- **Private regions.** On compute, removing only scopt's final private firmware-region pass improved throughput **11.43%** over full scopt. On one qualified input this increased installed direct branch-and-link chains from 92 to 104. On the original ArduCopter guest, enabling private routing in the same optimized cache reduced fixed-mix throughput **1.10%** across six independent flight pairs (95% interval −1.65% to −0.59%). The 17 regions covered 0.69% of steady training block dispatches. The primary table retains both measured regressions.

## Pipeline and builds

Stock FastDyn, standalone FirmBOLT and ordinary warm replay used FastDyn's clean QEMU pin `51ae96fed4afb2bfb05538c27c509d3d98c1c34f`. Both scopt arms used that pin plus the memory-specialization patch, so their estimates against stock FastDyn include the runtime changes. Both QEMU builds identified as 10.0.50 and used `-O2`. The stock comparator was Ubuntu QEMU 8.2.2. All FastDyn configurations used the same release plugin, built with developer logging disabled and `-O0`. The host was an Intel Xeon w5-3435X. The measured FastDyn source started at `601989898efd412e3cc5994419598083e8ae3245`.

Each guest began as a GCC 13.2.1 `-O0` image. FirmBOLT main `7be4aa08016479dbab3bc96687adfaab5e3eb230` used `--emulator-profile` with LLVM `7864c0736a8a09670dfbfc513f1e9649799f2486`. The full pipeline captured and profiled the rewritten guest afresh. scopt used four WHOPR partitions and the native helper inliner. FreeRTOS used fixed-point O4 with direct calls and the admitted memory-chaining contract. ArduCopter used the single-outer-pass IRQ profile, retaining instruction counting and interrupt checks. The rewritten flight image needed a longer offline return-specialization deadline. The verified retry reproduced the native cache byte for byte and passed independent flight qualification before timing. [Build, run and analysis instructions](./2026-12-05-six-stages/reproduce.md)
