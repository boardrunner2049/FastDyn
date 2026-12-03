# Limit NVIC scans to external interrupt lines that could be active

Kernbench with full O4 ran **29.60% faster** on the FastDyn Cortex-M3 board configured with 240 external IRQs when QEMU limited how many interrupt vectors it examined. The paired 95% interval was **+25.01% to +34.36%**. On the 32-line board used for the stock-QEMU comparison, the same experiment measured **+1.81% [−1.94%, +5.70%]**. An independent quiet-core confirmation on the 32-line board gave **+4.37% [+3.77%, +4.98%]**. All percentages compare the option on and off in the same FastDyn executable. The option is off by default. [QEMU implementation](https://github.com/boardrunner2049/qemu/commit/51ae96fed4afb2bfb05538c27c509d3d98c1c34f)

## Kernbench throughput

Each arm sent and checked 90,000 records between two FreeRTOS tasks. The timer measured completed work between the guest's START and DONE markers. Twelve blocks covered three final inputs per configuration, every output matched the expected 512-bit value, and adjacent blocks balanced the arm order for each input. Each block equally weights the three within-input log throughput ratios. All 144 first-attempt pairs entered the registered primary calculation. [Pair timings and host-quality observations](2026-12-03-kernbench-nvic-scan-pairs.csv)

| External IRQs | Guest and runtime | Throughput change | Paired 95% interval | Pairs meeting host limits |
|---:|---|---:|---:|---:|
| 32 | Original guest, plain FastDyn | +2.90% | +1.68% to +4.13% | 14/36 |
| 32 | Full O4 | +1.81% | −1.94% to +5.70% | 6/36 |
| 240 | Original guest, plain FastDyn | +27.07% | +25.15% to +29.02% | 14/36 |
| 240 | Full O4 | +29.60% | +25.01% to +34.36% | 6/36 |

The O4 arms used the same FirmBOLT guest, four WHOPR partitions, maximal native helper inlining, LLVM helper specialization, near cache placement and post-link public helper-call relaxation. Each geometry had its own training, profile and sealed O4 publication. The on/off arms for a given geometry restored the identical cache. All 12 final-input checks activated 39 regions, incurred zero guest hash checks and translated zero additional TBs. The board clock was 25 MHz throughout.

The worker and observer ran on CPUs 25 and 11. The secondary selection required zero major faults, mean host memory pressure at most 1%, both physical siblings at most 20% busy, and at most five percentage points of within-pair difference on each sibling. Only the 240-line plain configuration had a full qualifying three-input block, which gave +26.91%. In 32-line O4 block 2, input 3, the worker's physical sibling went from 35.8% busy with the option off to 100% with it on. The guest work window grew from 1,201 to 1,982 ms. This host variability limits the precision of the smaller-board estimate. The timed workload is Kernbench; ArduCopter task throughput requires its own flight comparison.

## Independent confirmation on the 32-line board

A separate full-O4 run measured **+4.37% [+3.77%, +4.98%]** on the 32-line board across eight qualified blocks. It used the identical Kernbench ELF, sealed cache, QEMU and three final inputs on a different physical core. The first attempt from every block and input gave **+2.87% [−0.68%, +6.54%]**.

We registered this comparison after the initial 32-line result. QEMU ran on CPU 17 and the marker observer on its physical sibling CPU 1. Each matched pair waited for a quiet sibling and low memory pressure before starting. A failed pair repeated in its original order, up to eight attempts. Both arms needed zero major faults, at most 1% mean memory pressure and at most 20% busy time on the physical sibling, with a maximum five-point difference between arms. All 24 required pairs qualified within 32 attempts. [Every original and repeated pair](2026-12-03-kernbench-nvic-32-confirmation.csv)

## Why the board size changes the gain

QEMU recomputes the highest-priority pending and active exceptions when software pends, acknowledges or completes an interrupt. The original non-security controller scans every configured vector except slot zero. Its return-to-base test also searches for active exceptions. Kernbench repeatedly uses the internal PendSV and SysTick exceptions. It never enabled an external line on either board in the observed final-input run.

The new controller includes all 16 internal slots and extends its scan upper bound when software enables a higher external line. An external line must have been enabled to become active. The bound stays high if firmware disables a line while it is active. Migration rebuilds the bound from every enabled **or active** external vector. The external-pending status register still sees disabled pending lines. Cortex-M implementations with the security extension use their full scan. The change adds work when enabling external lines and adds no instructions to translated guest TBs.

| External IRQs | Option | Priority recomputations inside the guest work window | Vector entries per priority scan |
|---:|---|---:|---:|
| 32 | Off | 955,278 | 47 |
| 32 | On | 954,923 | 15 |
| 240 | Off | 955,982 | 255 |
| 240 | On | 955,070 | 15 |

The counts came from separate untimed traces. A native debugger read the running controller's final bound in all four configurations. Each delivered exactly 315,001 PendSV exceptions and one SVC. SysTick follows elapsed time and its count varied. Applying the original scan width to the candidate's 955,070 recomputations gives **229,216,800 avoided vector examinations** on the 240-line board before accounting for return-to-base work. The equivalent count on the 32-line board is 30,557,536.

A separate control enabled and then disabled the highest external IRQ while the vCPU was stopped. The enable, pending and active registers read zero again before the guest started. This gave the enabled option the same upper bound as the original scanner. Across six balanced triples on the first O4 input, the enabled option with the maximum bound measured +6.80% [−14.17%, +32.89%] against disabled on the 240-line board and +1.36% [−8.11%, +11.82%] on the 32-line board. The wide intervals include zero. With the ordinary short bound, the 240-line control measured +26.69% [+8.43%, +48.03%] against disabled.

The earlier ArduCopter O4 profiles recorded 7, 9 and 11 active-task samples in `nvic_recompute_state`, totaling **27 of 21,974 (0.123%)**. The sampler observes scheduled callbacks outside exceptions, so these counts address the per-task throughput metric and omit time spent running interrupt handlers. A large transfer of the Kernbench gain to that metric is unlikely. [ArduCopter sampling window and configuration](2026-12-03-arducopter-post-memory-profile.md)

## Enabling and checking it

Pass `-global armv7m_nvic.bounded-scan=on` to QEMU. A FastDyn TOML configuration can enable it during preparation and execution.

```toml
[Machine.globals]
"armv7m_nvic.bounded-scan" = "on"
```

The separate Cortex-M4 guest fixture checks disabled pending interrupt lines, byte enables across register-word boundaries, and nested preemption while a high interrupt remains active after software disables it. Twelve cases passed on the original executable and both option settings. Four real migrations passed, including original to enabled and enabled to original. Before resuming the destination, qtest observed exception 255 active with its enable bit clear. Removing the enable-update code or omitting disabled-active vectors from migration caused the relevant guest assertion to fail. Two Cortex-M33 boards retained all 140 configured vector slots in both modes. [Reproduce the interrupt and migration checks](../experiments/nvic_scan/fixture.py)

The matched QEMU SHA-256 was `f66507d7f1feacda7d06b658e6b9c462d20b2853460a9b0b73bf5303ca7e758c`. Before substituting the NVIC object, relinking reproduced the previous FreeRTOS release executable byte for byte (`3c8cbe39…`). The NVIC device size and existing member offsets matched. The original study design digest was `e91d08a86796b26e40736025be0d7f0558e8139e8c899cadfbb3d31bcdfe497d`.
