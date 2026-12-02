# Why kernbench lost throughput against stock QEMU

The original full-O4 comparison measured **−12.22%** for kernbench. In a separate paired experiment, the unchanged O4 runtime and cache measured **−12.49%** against stock with the FastDyn board defaults and **+16.20%** with the stock board’s interrupt count and clock. Both comparisons use the guest START-to-DONE window and the same three final inputs. The original result remains the measurement for the default configuration. [Original stock comparison](2026-12-01-o4-helper-spec.md#full-o4-compared-with-stock-qemu)

## Interrupt configuration

| Configuration | Guest work window, ms | Throughput vs. stock | Paired 95% interval |
|---|---:|---:|---:|
| Stock QEMU 8.2.2, original guest | 1,192.2 | reference | |
| Full O4, 240 lines, 168 MHz | 1,362.4 | −12.49% | −13.98% to −10.98% |
| Full O4, 240 lines, 25 MHz | 1,258.6 | −5.27% | −6.71% to −3.81% |
| Full O4, 32 lines, 168 MHz | 1,080.6 | +10.33% | +9.05% to +11.63% |
| Full O4, 32 lines, 25 MHz | 1,026.1 | +16.20% | +13.64% to +18.81% |

At 168 MHz, changing only the interrupt controller from 240 external lines to 32 increased O4 throughput by **+26.08% (+25.08% to +27.08%)**. At 240 lines, changing only the board clock from 168 MHz to 25 MHz increased throughput by **+8.25% (+6.80% to +9.72%)**. Changing both increased throughput by **+32.78% (+29.75% to +35.88%)** relative to the default O4 run.

Kernbench sends 90,000 records between two FreeRTOS tasks on each final input. The higher-priority consumer repeatedly wakes and blocks. During exception handling, QEMU’s nested vectored interrupt controller (NVIC) searches for pending and active exceptions. Its non-secure priority recomputation scans the configured vector array. Its return-to-base check scans for a second active exception. The board with 240 external lines has 208 extra entries in those scans versus the Cortex-M3 MPS2 board with 32. Kernbench’s frequent PendSV context switches pay this host cost even when the external lines stay idle. [Firmware workload](../firmware/workloads/main_kernbench.c) · [NVIC implementation](../../../third_party/common/qemu/hw/intc/armv7m_nvic.c)

FreeRTOS also assumes a 25 MHz core and sets a 24,999 reload for its 1 kHz SysTick. The FastDyn board supplies 168 MHz, which makes the programmed period about 149 microseconds. On a 25 MHz core it is one millisecond. Matching the clock reduces the interrupt work during the same fixed record count. [Firmware clock](../firmware/compute/FreeRTOSConfig.h) · [FastDyn clock](../../../third_party/common/qemu/hw/arm/cortexm.c) · [FastDyn IRQ count](../../../third_party/common/qemu/hw/arm/cortexm_soc.c) · [Stock board configuration](../../../third_party/common/qemu/hw/arm/mps2.c)

Full-launch exception traces recorded exactly 315,001 PendSV acknowledgements and one SVC per run across all three final inputs and all board configurations. That is about 3.5 calls to the context-switch handler per record. Stock acknowledged 1,362–1,394 SysTicks, default O4 acknowledged 10,215–10,489, and O4 with both settings matched acknowledged 1,223–1,244. The device frequencies and firmware reload imply 1,000 SysTick expirations per second at 25 MHz and 6,720 at 168 MHz. The CSV gives the full-launch counts and the separately measured guest work-window lengths. These diagnostic runs were separate from timing. [Exception counts](2026-12-01-kernbench-exception-counts.csv)

At 168 MHz, 1,260 of 5,776 active-window vCPU samples (21.81%) landed in `nvic_recompute_state` or `nvic_rettobase` with 240 lines. With only the line count changed to 32, that fell to 250 of 4,577 samples (5.46%). At 25 MHz the same two routines accounted for 22.96% with 240 lines and 5.95% with 32. Each configuration sampled all three final inputs on the same O4 executable and cache, separately from timing. [Host samples by board configuration](2026-12-01-kernbench-nvic-active-samples.csv)

## Runtime and firmware controls

| Configuration on the same FastDyn runtime | Guest work window, ms | Throughput vs. plain FastDyn | Paired 95% interval |
|---|---:|---:|---:|
| FastDyn QEMU, cortexm, original guest | 1,625.9 | reference | |
| FastDyn QEMU, MPS2, original guest | 1,279.8 | +27.05% | +25.26% to +28.85% |
| FastDyn QEMU, cortexm, FirmBOLT O4 guest | 1,600.4 | +1.60% | −1.32% to +4.60% |
| FastDyn QEMU, cortexm, full O4 | 1,369.6 | +18.71% | +17.19% to +20.26% |

The board cost was already present with the original O0 guest and no SuperCache. Changing only the machine on the same FastDyn executable from cortexm to MPS2 improved original-guest throughput by +27.05% (+25.26% to +28.85%). The full pipeline improved throughput by +18.71% (+17.19% to +20.26%) on the default cortexm board. A separate control held stock QEMU 8.2.2 and its MPS2 board fixed and changed only the original guest to the FirmBOLT guest. Throughput changed by +1.99% (−0.18% to +4.20%).

## Measurement

Each study used six blocks, with all three final inputs in every block and reversed order within successive pairs of blocks. All arms used the same pinned host CPU, a single TCG thread, a 32 MiB TB cache and instruction counting disabled. The stage study had nine arms. The board study had five. All 252 timed executions returned their expected 16 result words. Elapsed windows are geometric means. Intervals are two-sided paired t intervals across six block log ratios, equally weighting the three inputs within a block. [Paired timings and run order](2026-12-01-kernbench-interrupt-cost-pairs.csv)

The board controls used the original release QEMU and a fresh copy of the same sealed cache for every O4 run. In all four board configurations, GDB supplied the clock period and external IRQ count at their existing board-initialization call sites, then detached before the guest executed. The default arm used the same procedure with the original values. Qualification checked cache acceptance, all 40 WHOPR regions loaded and zero guest-code hash checks. Guest instructions and exception handlers were unchanged. The matched settings apply to this specific firmware and board comparison.
