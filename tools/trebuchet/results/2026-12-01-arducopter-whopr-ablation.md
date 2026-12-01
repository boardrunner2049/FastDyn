# ArduCopter O4 with WHOPR regions enabled and disabled

Enabling the 17 firmware regions in the deployed scopt O4-IRQ cache changed fixed-mix callback throughput by **+0.18%**, with a 95% paired interval from **−1.97% to +2.37%**. All eight timed ArduCopter flights completed the five-waypoint mission and landed. Both arms ran the same FirmBOLT O4 guest and the same scopt host machine code, with immutable restore, a 1 ms IRQ and shift-4 instruction counting.

| Callback workload | Change with WHOPR regions enabled | 95% paired interval |
|---|---:|---:|
| Fixed task mix | +0.18% | −1.97% to +2.37% |
| `Copter::read_AHRS` | −0.21% | −1.68% to +1.28% |
| `Copter::update_flight_mode` | +0.17% | −1.64% to +2.02% |

## Which transfers WHOPR changed

The cache contains 17 regions, 38 private TB copies and 22 internal edges. We matched each edge to its original TB record before the region pass. Each was already a native x86 `jmp rel32` at a registered `goto_tb` slot. Twenty used slot 0 and two used slot 1. The original five bytes were `e9 00 00 00 00` in every case. Each patched displacement reached the start of its private target TB and preserved its instruction-count and IRQ entry code. None of the 22 replaced a lookup-helper call. The compiler emitted zero guarded returns and zero public static lookup links.

Two independent diagnostic flights loaded all 17 regions from the same file. Enabling region entry activated all 17. Disabling it activated zero. The runtime selected region entries 34 times between AUTO start and landing with regions enabled and zero times with them disabled. Loader selections exclude repeated direct transfers to an already-linked entry. In the four earlier profiled O4 flights, 113 of 35,448 active-callback host instruction samples landed inside private member code (0.32%). Those 113 represented 0.95% of 11,856 samples inside translated host code. This measures where the host spent time directly executing private TB instructions. Savings on transfers between TBs require the paired throughput comparison above. [Earlier runtime profiles](2026-12-01-scopt-runtime-bottlenecks.md)

## Pass controls and compiler evidence

The producer used `scopt optimize -O4 --o4-runtime irq`, steady edge and helper-site profiles, and one runtime identity for the semantic and v7 loader checks. `firmware-inline` selected steady hot-loop roots with at least 100,000 observed calls, four WHOPR partitions, four workers, `nested=public`, `trust=safe`, preserved icount/interrupts and an ISB boundary. `host-inline` spliced 17 native helper calls. Public return specialization and the two public TB-chaining passes emitted zero edits. Constant propagation, branch folding and dead host-op removal saw no variants. These counts concern this artifact and input profile. [Production IRQ configuration](https://github.com/boardrunner2049/FastDyn/blob/faca869d6ed7087de66671b021fed3e4cb48f9e5/tools/scopt/pipelines/O4-irq.toml)

The control arm set `QEMU_SC_V7_EXPERIMENT=no-regions`. The optimizer had already emitted the same regions and helpers in both files. On lookup this switch caused the loader to return to public TB selection before considering a private region. The other arm used the normal loader. Both had `QEMU_SC_IMMUTABLE_FIRMWARE=1` and automatic firmware dispatch indexing. V7 statistics stayed disabled in timed flights. For compiler-level comparisons, packaged O4 fixes its pass list and parameters. Copy the O4-IRQ TOML under a separate pipeline name and supply it with `--pipeline` before applying `--disable PASS` or a parameter change. Check the two optimizer receipts for unchanged stages and actual edits. [Runtime switch](https://github.com/boardrunner2049/qemu/blob/5d285eeba505425cf7ac72adcfac139eeacaa235/tcg/supercache.c#L3377) · [Packaged O4 option handling](https://github.com/boardrunner2049/FastDyn/blob/faca869d6ed7087de66671b021fed3e4cb48f9e5/tools/scopt/scopt/commands/optimize.py#L343)

An earlier experiment expanded FP helper inlining and WHOPR eligibility together, reducing throughput by 3.77% relative to the previous settings. Its private M4 guard experiment at the original thresholds measured +1.12% [−0.40%, +2.47%]. In a separate historical comparison, the full immutable pipeline measured −0.75% [−1.32%, −0.02%] versus uncached plain FastDyn. Each number uses a different control from the region ablation. [Earlier compiler policy measurements](2026-11-30-arducopter-optimizer-fixes.md) · [Immutable production baseline](2026-12-01-arducopter-immutable-firmware.md)

## Measurement

Four paired blocks used the orders on/off, off/on, off/on, on/off. Active callback time excludes idle execution, interrupts and other guest threads. The fixed mix used the disabled arm's callback invocation counts within each block. Individual fixed-mix changes were −0.20%, −0.83%, +2.21% and −0.45%. The table reports geometric means and paired t intervals on log ratios with three degrees of freedom. The existing reporting pipeline's paired percentile bootstrap for the fixed mix gave −0.67% to +1.54%. All intervals include zero. Of 83 callback identities, 82 had timed observations in every arm and block, covering at least 99.99976% of sampled active callback time. Minimum scheduler tick retention was 99.768%, and maximum vCPU runnable wait was 0.080% of window wall time. No timed flight performed a live guest-code hash check. [Per-task throughput measurements](2026-12-01-arducopter-whopr-ablation.csv)

The scopt compiler revision was `faca869d`. The QEMU SHA-256 was `7477206939c267c40d41f3ff478000c85d86ca3910219982606826f6e5249040`. The guest SHA-256 was `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`. The scopt artifact ID was `0dd7650c1415739ff6278b25a872bd275b25f5c66b53c88c087cfbd7eeb97ca7`.
