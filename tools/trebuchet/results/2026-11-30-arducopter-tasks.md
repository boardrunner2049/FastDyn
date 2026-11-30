# ArduCopter per-task throughput

FirmBOLT O4 plus scopt O4 WHOPR changed throughput by **+0.98%** for the plain FastDyn task mix (paired 95% bootstrap interval +0.42% to +1.53%). All 32 timed AUTO flights reached all five waypoints and landed. The observer counted 6,863,866 completed callbacks across the four configurations.

A four-flight follow-up traced which guest function bodies and scopt call sites the two busiest callbacks reached. [Why the speedup was small](2026-11-30-arducopter-coverage.md).

| Configuration | Fixed-mix throughput vs. plain FastDyn | Paired 95% interval |
|---|---:|---:|
| Plain FastDyn, original O0 firmware, cache off | baseline | — |
| FirmBOLT O4, cache off | +0.21% | -0.46% to +0.94% |
| FirmBOLT O4, ordinary warm cache | +0.75% | -0.05% to +1.58% |
| FirmBOLT O4, scopt O4 WHOPR cache | +0.98% | +0.42% to +1.53% |

Adding scopt to the ordinary warm cache changed fixed-mix throughput by +0.23% (interval -0.54% to +0.91%).

## Largest consumers of active task time

Rates are medians across eight flights in completed callbacks per active host second. Percentage changes use within-block pairs. This can give a different result from dividing the displayed medians. The share is the fraction of plain FastDyn application callback time.

| Scheduler callback | Baseline share | Plain FastDyn | Full O4 | Paired change | 95% interval |
|---|---:|---:|---:|---:|---:|
| `Copter::read_AHRS` | 40.8% | 2,317 | 2,338 | +0.81% | +0.59% to +1.03% |
| `Copter::update_flight_mode` | 28.6% | 3,306 | 3,337 | +0.97% | +0.61% to +1.31% |
| `Copter::motors_output` | 8.8% | 10,780 | 10,820 | +0.47% | -0.13% to +1.09% |
| `Copter::run_rate_controller` | 3.4% | 27,891 | 27,775 | -0.43% | -1.13% to +0.36% |
| `GCS::update_send` | 3.1% | 19,668 | 25,049 | +6.67% | -6.98% to +20.10% |
| `Copter::update_land_and_crash_detectors` | 2.8% | 33,666 | 34,974 | +3.96% | +2.83% to +4.75% |
| `GCS::update_receive` | 1.6% | 53,574 | 53,081 | -0.21% | -2.40% to +2.10% |
| `Copter::read_inertia` | 1.5% | 63,355 | 63,111 | +0.20% | -1.10% to +1.62% |
| `AP_InertialSensor::update` | 1.4% | 68,043 | 68,274 | -1.82% | -3.40% to -0.24% |
| `Copter::rc_loop` | 1.0% | 92,364 | 89,910 | -2.73% | -5.18% to +0.30% |

The CSV contains all 83 callbacks, per-arm median and pooled throughput, paired comparisons, completion and sample counts, and the coverage flag. [Download all per-task measurements](2026-11-30-arducopter-tasks.csv).

## What the rate measures

The numerator is a returned application callback in the flight-control thread. ArduCopter writes its scheduler task ID before each dispatch and stamps the task’s last-run tick after the callback returns. The observer starts on the AUTO mission-start message and stops at confirmed landing. It counts a complete scheduler sweep by reading the stamped array while the scheduler waits for INS, or before the next sweep finishes its first callback. Every one of the 13 unconditional fast tasks completed exactly once per retained sweep in every flight.

The denominator is the host time attributed to that callback while ChibiOS selected the main thread, the Cortex-M was outside exception handling, and the Linux vCPU thread was runnable. It excludes time waiting for the next scheduler tick, blocked host execution, interrupts, and other ChibiOS threads. An independent process on physical core 6 sampled the existing shared RAM and the read-only state of its mission QEMU. The flight ran on physical cores 2–5. The observer added no guest instructions or TCG callbacks. The Linux runnable state includes run-queue delay. The kernel measured that delay separately.

The four arms ran in 8 paired blocks with rotating order. Each task’s percentage is the geometric mean of its within-block throughput ratios. For the fixed-mix result, each arm is charged for the same per-task invocation counts observed on plain FastDyn in that block. Each charge is the baseline count multiplied by the measured active time per completion. 82 tasks supplied matched rates (99.99988% of measured baseline callback time). Plain FastDyn completed 26.05 callbacks per retained sweep and full O4 completed 26.06. Individual invocations can still process different sensor data or MAVLink message batches.

Tick coverage ranged from 99.88% to 100.00%. The maximum absolute difference between sampled and kernel-accounted runnable fractions was 0.28 percentage points. Linux run-queue delay ranged from 0.04% to 0.08% of the observation window. The paired fixed-mix results at the two randomized polling settings were +1.50% (3.5 µs target) and +0.47% (7 µs target).

Intervals resample whole paired blocks 10,000 times. The per-task intervals are descriptive and do not adjust for comparisons across the table. The CSV flags 30 tasks with limited observations. Its well-sampled flag requires a matched rate in every block and at least 200 completions and 1,000 active observations per arm. The watchdog-reset status callback ran only twice per flight, accumulating 12–13 active observations per arm across all eight flights. Its pooled rates are available in the CSV, with insufficient coverage for a paired speedup. Individual rates for short, infrequent callbacks have greater sampling uncertainty.

The workload used ArduCopter 4.6.2 scheduler semantics in the Courbet simulation, the same release-mode FastDyn executable and plugin, periodic IRQ 66 at 1 ms, and icount shift 4 in every arm. The deployed scopt artifact was `sha256:9de95fe48807fad017e0680f6900d1c970e1ef43d8dc5f57fb2b85fb225df523`. Each warm launch verified translation restores. [Firmware and cache identities](2026-11-30-arducopter.md). [Reproduce the task measurement](../firmware/arducopter/README.md#per-task-service-throughput).
