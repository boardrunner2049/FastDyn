# Trebuchet on the ArduCopter AUTO mission

All 32 timed flights completed the five-waypoint Courbet mission and landed. The baseline was plain FastDyn with the original O0 firmware and SuperCache off. The combined pipeline’s paired launch-to-landing speedup was +0.45% (+0.33% to +0.58%).

The per-task study measures completed callbacks per active host second during AUTO flight. [See the throughput results for all 83 scheduler tasks](2026-11-30-arducopter-tasks.md).

| Configuration | Launch to landing | Speedup vs. baseline | Simulated seconds 40–140 | Speedup vs. baseline | Mission start to landing |
|---|---:|---:|---:|---:|---:|
| Plain FastDyn, original O0 guest | 51.36 s | baseline | 31.86 s | baseline | 21.70 s |
| FirmBOLT O4, cache off | 51.35 s | +0.01% (-0.24% to +0.29%) | 31.86 s | -0.24% (-0.88% to +0.39%) | 21.76 s |
| FirmBOLT O4, ordinary warm cache | 51.08 s | +0.65% (+0.34% to +0.99%) | 31.63 s | +0.43% (-0.46% to +1.23%) | 21.72 s |
| FirmBOLT O4, scopt O4 WHOPR cache | 51.13 s | +0.45% (+0.33% to +0.58%) | 31.73 s | +0.24% (-0.22% to +0.80%) | 21.63 s |

Scopt’s incremental speedup over the ordinary warm cache was -0.20% (-0.56% to +0.09%) from launch to landing and -0.19% (-1.02% to +0.61%) over the fixed simulation window. Both incremental intervals span break-even. The ordinary warm cache had the fastest median launch-to-landing time.

## What ran

FirmBOLT's whole-image O4 release ran ChibiOS analysis and native ARM optimization. Its publication check covered 3,956 functions. The native frame pass deleted 667 loads, and private-stack promotion rewrote 98 accesses across 16 functions. Recursive FirmGraal inlining found no eligible sites. We retained 77 function symbols that the simulator binds to existing peripheral callbacks.

Scopt trained on the full mission. Its exact profile captured 50,625 translation units, and its helper profile observed calls at 38,927 of 207,318 sites. Native helper inlining spliced 14 sites. Those sites accounted for 553,695 of 435,650,163 measured helper calls (0.13%). The 4-partition WHOPR planner emitted 17 firmware regions. The compiler published the IRQ-preserving O4 pipeline without a downgrade. The table lists compiler edits on this snapshot.

| scopt pass | Edits | Compiler outcome |
|---|---:|---|
| TCG helper inlining | 14 | `native_calls_spliced` |
| specialize-returns | 0 | `target_not_profiled` |
| constant-propagation | 0 | `no_variants` |
| branch-folding | 0 | `no_variants` |
| dead-host-ops | 0 | `no_variants` |
| TB-chaining on returns | 0 | `target_not_profiled` |
| TB-chaining on static exits | 0 | `target_not_profiled` |
| Firmware inlining (WHOPR) | 17 | `firmware_regions_emitted` |

The static TB-chaining pass found 8,276 exits without a matching profiled target and 5,669 with an unsupported guest guard. The return pass recorded 3,190 and 3,006 respectively. Its existing dynamic continuation guard covers Cortex-M3 state. The Cortex-M4 floating-point context requires additional checks.

The three-instruction ChibiOS idle loop accounted for 81.0% of steady-phase TB entries in the unchained training profile. Timed flights ran with normal QEMU chaining. The periodic timer and plant advance against the same simulated clock in every arm, so finishing application code earlier can leave more simulated time in the idle thread.

## Measurement and reproduction

The host was an Intel Xeon w5-3435X. All timed processes ran on CPUs 2–5 with address randomization disabled. The eight paired blocks rotated the order of the four arms. Each flight used fresh RAM, the same release plugin and QEMU executable, the same Courbet plant and GCS controls, instruction counting at shift 4, and IRQ 66 at 1 ms. The plugin used the project's release switch, which disables MMIO tracing and compiles its host C code at O0. Each measured cache launch started from its frozen cache and produced a nonzero restore receipt. The launch-to-landing column includes simulator startup and the GCS waiting for AUTO mode. While GPS position converges, the GCS retries AUTO every five wall-clock seconds. Building the ELF, collecting profiles, compiling the cache, and staging files occurred outside the timing window.

Wall times are medians. Speedup is 100 × (geometric mean of paired baseline/candidate time ratios − 1). Parentheses give 95% percentile intervals from 10,000 resamples of complete blocks. Results cover this AUTO mission on this host.

The plain firmware SHA-256 is `635b710899575a3c2508b7ef867d9a148a2910d6a11140da20540e126613b1ba`. The timed FirmBOLT firmware SHA-256 is `217f18318a324bae429d46a6dbd224047480cb80b26368d1d04a39d4e5663fec`. Independent official O4 CLI output matched every loaded byte and all symbol addresses and sizes. Only the unallocated BOLT command-line note differed between those ELF files.

QEMU SHA-256 is `7e40ae4dbadd67c7d8d83971feb5b8f45631fe72f44036a3af440d93dde25249` and the FastDyn plugin SHA-256 is `17632aeaba16fe05f56474638b02f829d2161eefe1d0e7b943c67eeed917e7a8`. The scopt artifact is `sha256:9de95fe48807fad017e0680f6900d1c970e1ef43d8dc5f57fb2b85fb225df523`.

The Trebuchet suite passed all 95 tests. The focused scopt suite passed 182 tests and skipped 26. The wider scopt suite had 2,009 passes, 496 skips and 25 failures. The same 25 failures reproduced on the starting scopt revision. An arithmetic regression test covered both directions of integer/FP register forwarding after we fixed the FirmBOLT substitution that had prevented the whole-image build from flying.

The mission runner and build instructions are on FastDyn `treb-wip` at `453df293`. The matching optimizer revisions are FirmBOLT `feature/chibios-plo` at `cb2d2b99` and FastDyn `scopt-bolt` at `f5216385`. [Run the benchmark](../firmware/arducopter/README.md).
