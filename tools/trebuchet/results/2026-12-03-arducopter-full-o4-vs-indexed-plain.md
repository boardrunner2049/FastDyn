# Full Trebuchet O4 against plain FastDyn with the automatic firmware index

Full FirmBOLT and scopt O4 improved ArduCopter throughput by **+16.29% [+15.10%, +17.50%]** over plain FastDyn with the automatic firmware index. 7 of eight registered paired blocks qualified. The primary estimate held the control task mix fixed across 81 of 83 callbacks and covered at least 99.998% of measured active time.

Both configurations flew the same five-waypoint mission. Plain ran the O0 image with SuperCache disabled. O4 used the FirmBOLT O4 guest, a sealed immutable cache, four WHOPR partitions, helper inlining and specialization, and broad direct-call TB chaining. The metric is completed callbacks per host-active second. Guest idle time is excluded.

[Original and qualified throughput for all 83 callbacks](2026-12-03-arducopter-full-o4-vs-indexed-plain-per-task.csv)

## Original and qualifying runs

| Cohort | Paired missions | Fixed-mix gain, 95% paired t interval |
|---|---:|---:|
| Both arms qualified | 7 | +16.29% [+15.10%, +17.50%] |
| Original first attempts | 8 | +15.61% [+14.09%, +17.16%] |
| All complete attempts, weighted equally within each original block | 21 | +15.59% [+14.33%, +16.87%] |

| Block | Cadence | First arm | Attempts | First-attempt gain | Qualified gain |
|---:|---:|---|---:|---:|---:|
| 1 | 3.5 µs | plain | 1 | +13.70% | +13.70% |
| 2 | 7 µs | broad | 1 | +15.82% | +15.82% |
| 3 | 3.5 µs | broad | 1 | +16.32% | +16.32% |
| 4 | 7 µs | plain | 8 | +16.20% | Cap reached |
| 5 | 3.5 µs | broad | 1 | +17.14% | +17.14% |
| 6 | 7 µs | plain | 5 | +17.18% | +17.68% |
| 7 | 3.5 µs | plain | 3 | +12.03% | +16.83% |
| 8 | 7 µs | broad | 1 | +16.61% | +16.61% |

Both arms had to reach waypoint five and retain at least 99% of scheduler ticks. Runnable vCPU wait could use at most 1% of wall time, mean memory PSI at most 1%, peak 10-second memory PSI below 5%, and swapout below 64 MiB. After a failed gate both arms repeated with their registered seed, cadence and order. Accepted flights retained at least 99.021% of ticks.

| Cadence | First-attempt pairs | First-attempt gain | Qualified pairs | Qualified gain |
|---:|---:|---:|---:|---:|
| 3.5 µs | 4 | +14.78% [+11.08%, +18.60%] | 4 | +15.99% [+13.51%, +18.53%] |
| 7 µs | 4 | +16.45% [+15.54%, +17.38%] | 3 | +16.70% [+14.42%, +19.03%] |

Block 4 reached the original eight-attempt cap. The broad arm missed tick_retention on 8 attempts. Its retention ranged from 98.218% to 98.897%. The meter recorded 470 missing end-of-sweep snapshots, 6 gap-tagged intervals, 0 inconsistent task observations, and 0 skipped scheduler tick IDs. It uses consecutive snapshots to identify which tasks completed. One absent snapshot can invalidate two adjacent intervals.

## Host CPU sharing

The flight harness allowed QEMU to run on logical CPUs 6 and 7 and pinned the callback observer to CPU 4. CPUs 22 and 23 share the physical cores of CPUs 6 and 7, respectively. Linux CPU-time counters from mission start to landing show that both siblings were lightly loaded through the seven qualified pairs.

| Sibling | Mean busy time, plain | Mean busy time, O4 | Range of paired O4 minus plain | Correlation with throughput gain |
|---|---:|---:|---:|---:|
| CPU 22 | 1.47% | 1.90% | −0.28 to +1.56 percentage points | +0.23 |
| CPU 23 | 2.17% | 1.59% | −2.72 to +1.02 percentage points | −0.45 |

Every qualified pair gained at least 13.70%. Averaging the signed occupancy differences of the two siblings gave a correlation of −0.34 with per-pair throughput gain. The harness recorded the two-CPU affinity mask without a per-thread history of which CPU ran the vCPU at each instant. [All 21 paired occupancy measurements](2026-12-03-arducopter-indexed-smt-by-pair.csv)

## Task-level results

0 tasks had an unadjusted 95% interval entirely below zero. 0 remained below zero after the paired log-t tests were adjusted for 81 matched tasks using Holm’s method. The CSV includes both cohorts’ active time, calls, sample counts, calls per active second, signed changes, intervals and fixed-mix cost contributions.

| Largest plain CPU-time shares | Plain share | Plain calls/s | O4 calls/s | Qualified gain, 95% interval |
|---|---:|---:|---:|---:|
| Copter::read_AHRS* | 40.75% | 2,844 | 3,285 | +15.48% [+14.52%, +16.46%] |
| Copter::update_flight_mode* | 28.36% | 4,086 | 4,701 | +15.04% [+14.06%, +16.03%] |
| Copter::motors_output* | 9.10% | 12,735 | 15,295 | +20.10% [+19.36%, +20.85%] |
| GCS::update_send | 3.58% | 22,553 | 26,492 | +17.55% [+12.91%, +22.37%] |
| Copter::run_rate_controller* | 3.26% | 35,519 | 41,333 | +16.36% [+14.45%, +18.31%] |
| Copter::update_land_and_crash_detectors* | 2.76% | 41,984 | 51,239 | +22.06% [+19.70%, +24.46%] |
| GCS::update_receive | 1.63% | 63,771 | 73,845 | +15.80% [+11.34%, +20.44%] |

## Inputs

| Identity | Plain | Full O4 |
|---|---|---|
| Guest firmware | 635b710899575a3c… | 650b343feb396c14… |
| Native QEMU | 1b5db2721618b78a… | 5829863d744b0219… |
| FastDyn plugin | d5a32613e99f2862… | d5a32613e99f2862… |

The scopt artifact was sha256:9e3b02d45bbd0a6d170acb63e0fc99635a0cdefb28ec662640459300e4918c3d. The published historical 27.65% comparison measured the change between two full pipelines across the firmware-index update. [Historical comparisons](2026-12-01-arducopter-firmware-index.md)
