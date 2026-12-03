# Specializing deadline discovery for one I/O timer list

The optional deadline scan increased throughput **2.45% [+1.74%, +3.16%]** over the previous empty-notification optimization on the Cortex-M4 guest with 1 ms timer interrupts. Selecting the algorithm at identical native addresses isolated **+0.90% [+0.42%, +1.38%]**. Directly comparing both timer options together against both disabled measured **+3.60% [+3.10%, +4.10%]**. The ArduCopter five-waypoint comparison is registered separately. [Original timer study](2026-12-03-icount-aio-deadlines.md) · [Block measurements](2026-12-03-icount-scan-blocks.csv)

## What changed

At an expired instruction-count deadline, the earlier implementation walks the registered virtual timer lists to find the earliest deadline and walks them again to notify their owners. On the profiled board, the I/O context's list immediately precedes the main virtual-clock list. During I/O context construction, QEMU now marks a list if it directly precedes the permanent main tail. QEMU only adds lists at the head. When a new context or custom list becomes the head, it takes the general path. Removing it can expose the previously marked head again. A list that acquires eligible neighbors later can conservatively keep the general path. The dispatcher reads the live head. The mark holds no pointer to another list.

Between guest runs, the icount vCPU holds the big QEMU lock and has accounted for clock warp. With the marked head, it tests the main timer directly. If the main timer is due, it checks for active I/O timers under their existing mutex. If the main timer is still in the future, finding an expired I/O timer establishes both the deadline and the need to notify its owner. Notification order remains I/O first, main second. A disabled clock, additional registered owners, the unmarked startup layout, and record/replay retain their respective behavior. The pass adds no instructions to translated TBs or next-TB lookup. [QEMU implementation](../../../third_party/common/qemu/util/qemu-timer.c)

In the 1 ms guest, 2,114 of 4,232 deadline-handler calls found an expired main timer. The other 2,118 had nothing due. With an extra IOThread present, all 4,232 used the general scan. On four consecutive calls at identical native addresses, instruction stepping measured **607 to 538 host instructions** when the main timer was due and **303 to 281** when nothing was due. These counts cover the deadline test and its notifications up to return to the caller. They exclude subsequent timer callback execution.

## Timing and attribution

| Guest | Final option vs empty-notification option | Algorithm at identical addresses | Both timer options vs both disabled |
|---|---:|---:|---:|
| 1 ms SysTick | **+2.45% [+1.74%, +3.16%]** | **+0.90% [+0.42%, +1.38%]** | **+3.60% [+3.10%, +4.10%]** |
| 100 µs SysTick | +1.57% [+1.26%, +1.88%] | +0.54% [+0.23%, +0.85%] | +17.21% [+16.48%, +17.95%] |
| Timer-free foreground | +0.25% [−0.77%, +1.28%] | −0.46% [−1.72%, +0.82%] | −0.14% [−1.18%, +0.91%] |

The larger source-build gain has two measured contributions. Forcing the new executable to use the old algorithm still gave **+1.54% [+1.13%, +1.94%]** over the separately linked previous implementation at 1 ms. That comparison retains differences in native placement and the compiled entry path. Switching just the algorithm in the new executable then gave the **+0.90%** above. The three comparisons use independent pairs. The timer-free guest made two handler calls over its whole run, both with no deadline due. Its final intervals span zero.

The first prototype checked the full list topology at every invocation. It gained +0.67% across builds at 1 ms, while the controlled same-address result was −0.30% [−0.79%, +0.21%]. Computing the topology when lists changed improved the controlled result to +0.94%. Marking the individual list at creation removed the global mutable topology flag and retained the improvement. The final study used 16 balanced blocks per guest, matched guest work, and the earlier study's vCPU, I/O CPU, sibling activity, memory-pressure and observation gates. All 1 ms blocks qualified. The combined 100 µs comparison retained 14 blocks and both across-build timer-free comparisons retained 15. All first attempts and retries are in the data. [Measurements and quality fields](2026-12-03-icount-scan-blocks.csv)

## First-timer registration experiment

A separate prototype published a permanent bit at initialization of the first virtual timer on an I/O list. At a deadline, an atomic compare-and-exchange could prove that a list had never had a timer and avoid its mutex. A diagnostic exercised that path at all 2,114 normal deadlines and all 4,162 high-frequency deadlines. The 1 ms guest changed **+0.06% [−0.43%, +0.56%]** across builds and **+0.07% [−0.26%, +0.40%]** when selecting between the atomic and the original mutex path inside the same executable. Both paths already avoided the event-notifier syscall. The substitution still executed a locked host atomic at every eligible deadline and its measured saving at 1 ms was unresolved. The prototype stayed out of the release. [Per-block comparison](2026-12-03-icount-scan-blocks.csv)

## Configuration and verification

Configure QEMU with `--enable-tcg-icount-aio-scan` or `-Dtcg_icount_aio_scan=true`. The switch also enables empty I/O notification filtering. Both switches default off. A fresh ARM system configuration using the scan switch alone defined both options and compiled the affected runtime and unit-test objects. The disabled, filter-only and scan-enabled builds passed 27, 30 and 31 AIO tests respectively. The scan tests exercised main-only, future I/O, due external I/O, simultaneous deadlines, extra/custom list insertion and removal, and clock disable. A separate diagnostic verified the actual path in each topology. All three full-system builds returned identical work on the three fixtures, and each replayed the 1 ms recording from every build. A live QMP test also removed an IOThread while guest interrupts were being serviced. [Unit tests](../../../third_party/common/qemu/tests/unit/test-aio.c) · [Full-system fixture](../experiments/icount_deadlines/fixture.py)

```sh
python3 tools/trebuchet/experiments/icount_deadlines/fixture.py \
    --record-replay --iothread-removal /path/to/filter/qemu-system-arm /path/to/scan/qemu-system-arm
```

QEMU source commit `142640275eb93932528fdbbf230fe18c2d617bbe` contains the public option. The component comparison used the filter-only release `288d95ed…` and scan-enabled release `27459cae…`. The independent eight-pair mission design uses the original filter-only O4 release `7463b4db…` with its own qualified cache as the reference and a fresh cache on `27459cae…`. The generic lookup helper remains at the same native address across those mission builds. The 99 generated helpers move by 336 bytes and the 32 typed lookup wrappers move by −16 bytes. Mission timing therefore measures the full deployment, including those placement differences.
