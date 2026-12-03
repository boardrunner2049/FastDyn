# Calling through jump-only TCG helper wrappers

On the broad-memory ArduCopter O4 cache, 12,376 native calls still target a helper whose entire body forwards to another function. The whole-run training profile recorded 65,027,255 calls at those sites, 16.40% of 396,582,184 helper calls. The opt-in pass reached all 12,376 sites in the published candidate. It changed 5,629 pool words across 3,921 public records. Six qualifying five-waypoint mission pairs measured **+2.35% [−1.92%, +6.81%]** in fixed-mix task throughput.

## What O4 left in the cache

The census matched the captured helper name and address to the exact x86-64 QEMU ELF, decoded the wrapper, then checked both the native call and the pool value in the published O4 cache at the captured unit and offset. Of 28 candidate wrappers in that executable, nine occurred in the capture. One original multiply site with 6,160 visits disappeared under O4. The figures below are exposure in surviving calls before applying this pass. A separate three-flight active-task profile attributed 390 of 21,974 exclusive samples to these nine wrapper functions.

| Wrapper operation | Whole-training calls at surviving sites |
|---|---:|
| Multiply | 31,417,720 |
| Add | 15,991,436 |
| Subtract | 8,053,252 |
| Divide | 4,941,539 |
| Signed integer to float | 3,188,251 |
| Square root | 933,383 |
| Read or write FPSCR | 338,060 |
| Unsigned integer to float | 163,614 |

Capture ID `191db8b4fc8d2c887fc587b055e755910bbc651d214c3c7fa283b54ef41992eb`, control hot artifact `9e3b02d45bbd0a6d170acb63e0fc99635a0cdefb28ec662640459300e4918c3d`, QEMU SHA-256 `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f`.

## Checked Cortex-M4 runs

The standalone scopt CLI also published a capture-matched artifact with 67 retargeted calls and five changed pool words. Its manifest verified and the sealed guest ran to completion. Both timing arms use the same captured guest and QEMU, sealed replay, immutable firmware and helper specialization. The compiler edits only the absolute target in a constant-pool word. With two calls sharing one word, it verifies both native instructions and both captured pool references. The ordinary multiply fixture changed five words for 67 sites including three FPSCR sites. The mixed fixture changed 11 words for 131 sites. In the fused-multiply-add control, only the three FPSCR sites qualified. The fused helper also prepares arguments, so its arithmetic call path stayed identical. All guests checked the arithmetic result and FPSCR at the end of each phase.

In a separate short multiply run, hardware execution breakpoints observed all 96 calls entering the wrapper and then the destination under the control. The folded version entered the destination 96 times with zero wrapper entries. The histogram of native return addresses matched exactly across the 64 call sites. Each return followed the original six-byte indirect call, and its pool word named the expected function for that arm.

| Timed guest loop | Qualified pairs of 16 | Qualified throughput change, paired 95% interval | All 16 first attempts |
|---|---:|---:|---:|
| Mixed add, multiply, divide and subtract | 7 | **+1.48% [+0.81%, +2.16%]** | +1.97% [+1.45%, +2.49%] |
| Multiply | 9 | **+16.65% [+14.95%, +18.38%]** | +17.45% [+16.46%, +18.45%] |
| Fused multiply-add control | 9 | −0.04% [−1.12%, +1.06%] | −1.11% [−2.58%, +0.38%] |

Each arm ran 600,000 iterations. The mixed loop executed 64 arithmetic operations per iteration, and the other loops executed 32. The timer measured vCPU running nanoseconds across guest semihosting markers. Order was counterbalanced over 16 blocks. The registered quality limits were zero major faults, at most 1% host memory pressure, 5% vCPU runnable wait, 20% sibling activity and a five-percentage-point difference in sibling activity between arms. Each pair had up to six attempts. Run-queue delay and sibling activity exhausted the cap in some blocks. Both analyses use paired log ratios and Student-t intervals. The fused control's interval spans zero. Its two FPSCR writes and one read occur outside the repeated arithmetic, and the short timing differences vary in sign. [Individual blocks and vCPU times](2026-12-03-helper-tail-blocks.csv)

## Mission comparison

The registered comparison uses eight counterbalanced pairs on the five-waypoint mission. The reference is the selected IRQ-preserving O4 cache with WHOPR, helper inlining and specialization, and broad memory-call TB chaining. The candidate adds `--fold-helper-tails`. Both arms use the same guest, QEMU, training profile and sealed producer. The primary measure is completed callbacks per active host second at the same task mix. Both the first attempts and pairs meeting the host-quality and 99% tick-retention thresholds are retained. The candidate hot artifact is `b0457f4665b021a676a4ec5690e1f737a470eff92a90d09bfd08646e95bf5f0d`. An independent comparison checked all 53,215 public records and all 14 WHOPR regions. Every changed byte belonged to an expected target word, the prior TB-chaining and lookup-state edit digests matched, and the accepted native helper-inlining prefix reproduced byte for byte. The sealed candidate completed all five waypoints, landed and exited cleanly in an untimed qualification. All 14 WHOPR regions activated, zero live guest hashes ran and 12,634 direct-call links installed. The eight-pair throughput comparison uses separate flights. [Pass option and eligibility](../../scopt/docs/O4.md#fold-calls-through-jump-only-helper-wrappers)

In block 4, two candidate flights at the same 7 µs observer cadence and seed illustrate two independent causes of data loss. A candidate run with passive host telemetry on the observer CPU had 122 sample gaps over 100 µs. After the passive collectors moved to separate CPUs, the next candidate run had one such gap. The observer still missed 45 short end-of-sweep windows and retained 8,103 of 8,194 ticks (98.89%). The meter requires both the current and preceding guest timestamp sweep to attribute callbacks. The original 99% paired qualification rule therefore excluded that attempt. [Scheduling and task-count receipts](2026-12-03-observer-scheduling.json)


## All eight original mission pairs

Folding the helper wrappers changed fixed-mix throughput by **+0.90%** (paired 95% interval **−2.00% to +3.88%**, two-sided exact sign-flip p = 0.695). All 16 first-attempt flights reached waypoint five and landed. Eighty tasks had measurements in every pair, covering at least 99.998% of matched active time. The smallest first-attempt tick retention was 96.91%. No task had a wholly negative unadjusted 95% interval. [All original per-task results](2026-12-03-arducopter-helper-tails-original-tasks.csv)

### Qualified ArduCopter outcome

Six of the eight counterbalanced blocks met the registered host-pressure and observer gates. The fixed-mix throughput change was **+2.35% [−1.92%, +6.81%]**, with exact two-sided sign-flip p = 0.313. Blocks 3–8 qualified on attempts 2, 5, 1, 1, 1 and 5, respectively. All 32 arms in the capped attempts for blocks 1 and 2 fell below the 99% observer tick-retention gate. The qualifying cohort covered 82 of 83 tasks and at least 99.9997% of matched active time. Minimum retention was 99.0011%, and maximum vCPU runnable wait was 0.50%. No task had a wholly negative unadjusted interval in either cohort. The four nominally positive qualified task intervals all had Holm-adjusted p = 1. [Qualified results for all 83 tasks](2026-12-03-arducopter-helper-tails-qualified-tasks.csv)

With six qualified pairs, the smallest possible two-sided exact sign-flip p-value for a task is 2/64 = 0.03125. The first Holm threshold for the 82-task family is 0.05/82 = 0.00061. The adjusted tests therefore had insufficient resolution to establish an individual task gain or regression.

The 65 million training calls count entries into the nine forwarding wrappers. Each rewrite saves one forwarding jump and retains the call, return and floating-point operation. In three separate broad-O4 baseline missions, 390 of 21,974 active-task vCPU instruction-pointer samples (1.77%) landed inside an affected wrapper. `Copter::read_AHRS` accounted for 167 of those samples, `Copter::update_flight_mode` for 148, `Copter::motors_output` for 30 and `Copter::run_rate_controller` for 24. Those observations explain why a multiply loop that repeatedly exercises the same wrapper can benefit more than a mixed firmware mission. They do not measure the exact cycles saved by a resolved jump. The qualified mission interval leaves the throughput gain unresolved.
