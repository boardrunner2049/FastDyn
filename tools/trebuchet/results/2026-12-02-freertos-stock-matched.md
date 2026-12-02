# Full O4 against stock QEMU on the corrected FreeRTOS benchmark

Full O4 delivered **+29.80% throughput** over stock QEMU 8.2.2 across compute, kernbench and libbench. A second campaign on the same artifacts measured **+30.13%**. Both used a 25 MHz SysTick processor clock and 32 external interrupt lines. The primary numbers below come from the first complete campaign.

| Workload | Stock window, ms | Full O4 window, ms | Throughput vs. stock | Paired 95% interval | Confirmation |
|---|---:|---:|---:|---:|---:|
| compute | 1,191.04 | 983.78 | **+21.07%** | +19.64% to +22.51% | +22.51% |
| kernbench | 1,185.89 | 1,018.27 | **+16.46%** | +14.77% to +18.18% | +15.37% |
| libbench | 820.81 | 529.18 | **+55.11%** | +53.33% to +56.91% | +55.90% |
| Equal-weight geometric mean | 1,050.52 | 809.32 | **+29.80%** | +28.54% to +31.08% | +30.13% |

## Hardware and artifacts

Stock runs the original O0 image on its native Cortex-M3 MPS2-AN385 board. FastDyn runs the FirmBOLT O4 image on its ROM-backed `cortexm` board with `sysclk-hz=25000000,num-irq=32`. FastDyn’s native MPS2 maps executable code into writable SRAM, which fails immutable sealed pretranslation. The FreeRTOS guests select the processor clock for SysTick. The alternate reference clocks differ (1 MHz on stock and 3.125 MHz on FastDyn). The benchmark verifies the clock actually selected by this firmware and the realized interrupt count through QMP before timing.

The three existing FirmBOLT O4 images had no execution profile during firmware optimization. The guest bytes and the linked LLVM helper catalog were held fixed from the prior study. All three scopt captures, training profiles and caches were regenerated on the corrected board, with four-partition WHOPR and LLVM O3 helper specialization. The timing command explicitly deploys each published O4 artifact. Automatic selection against an ordinary warm cache was unverified. The trusted FreeRTOS configuration permits deferred interrupt delivery inside a firmware region. The result checks verify application outputs.

| Workload | Executable halfwords covered | Loaded WHOPR regions | Activated trusted regions on the three final inputs |
|---|---:|---:|---:|
| compute | 16,086 | 70 | 67, 67, 67 |
| kernbench | 14,194 | 40 | 39, 39, 39 |
| libbench | 12,856 | 9 | 9, 9, 9 |

## Timing and provenance

Each campaign had eight paired blocks and three final inputs per firmware. Within each firmware and input, stock ran first four times and O4 ran first four times. Each of the 288 timed executions across both campaigns returned all 16 expected words. Timing covers guest START to DONE on a single pinned host core (CPU 14) with single-threaded TCG, a 32 MiB TB cache, and instruction counting disabled. Cache loading, pretranslation and offline optimization precede the timed window. The interval uses the eight paired block log ratios from the primary campaign. Input and workload weights are equal. [All paired timings](2026-12-02-freertos-stock-matched-pairs.csv)

Stock QEMU SHA-256 was `e5dc5f9ef15a3f39d65666ae0ff8facc3ae08c97cf642dfa1164531aa91bfdfb`. FastDyn QEMU SHA-256 was `248b6c9e555dad0df5992265d54e2f301523220723bbd35dbfd3dbe454627e05`. FastDyn QEMU source revision was `4664b7f8262c8b398067cf3122d32853df1fe6de`.

| Workload | Published scopt artifact ID |
|---|---|
| compute | `sha256:c1fce38ea127f09e2fd4e97d36e96a654904ca0187cfb03d45f82678cf6a91bd` |
| kernbench | `sha256:8134cd2e0bdcc6604e2348d5c51965886caee8ce8ca09e68e24928fe80a4c510` |
| libbench | `sha256:199b5517496fe378a24b40d8ad5a72891b6c33330042c0b80fe4dcf7695741e2` |

The previous three-workload result (+11.13%, with kernbench −12.22%) used FastDyn’s generic 168 MHz and 240-line defaults. The hardware changes enlarged the interrupt-controller scans and raised the SysTick rate. New fixture runs reject captures made with that configuration. [Root-cause experiment](2026-12-01-kernbench-interrupt-cost.md) · [Rerun instructions](../README.md#freertos-stock-comparison)
