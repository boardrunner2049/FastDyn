# ArduCopter O4 with hardware FMA at the inner function

Binding the inner function to a hardware FMA implementation changed per-task throughput by **+1.16% [−0.99%, +3.36%]** across 8 qualified pairs. The estimate uses the control invocation mix for 82 of 83 callbacks. The matched callbacks account for at least 99.9997% of the sampled active time. [All callback rates and signed contributions](2026-12-03-arducopter-fma-mission-per-task.csv)

## What executed

Both arms use the same FirmBOLT guest, plugin and board. Each uses its own QEMU-bound SuperCache, matched profile procedure, full O4 IRQ configuration, four WHOPR partitions, helper specialization and native inlining, broad memory-call TB chaining, multi-instruction TB chaining and lookup state reuse. The WHOPR regions, native inliner sites and exact guest identity overlap are listed below.

| Quantity | Control | Candidate |
| --- | ---: | ---: |
| WHOPR regions loaded | 14 | 14 |
| WHOPR regions activated | 14 | 14 |
| Region members loaded | 32 | 32 |
| Separate training flight, calls through captured scalar VFP muladd helpers | 28,866,165 | 30,798,270 |
| All counted helper calls in that training flight | 396,582,184 | 425,410,768 |
| Scalar FMA fraction of counted helper traffic | 7.279% | 7.240% |

The control whole-training-run census observed 28,158,142 ordinary ARM helper entries and 708,023 existing constant-argument helper wrapper entries.

The candidate whole-training-run census observed 30,016,162 ordinary ARM helper entries and 782,108 existing constant-argument helper wrapper entries.

| Literal guest/code contexts | Control | Candidate | In both | Control only | Candidate only |
| --- | ---: | ---: | ---: | ---: | ---: |
| all_hot | 53,215 | 53,155 | 44,815 | 8,400 | 8,340 |
| chain_multi_bl | 1,864 | 1,859 | 1,606 | 258 | 253 |
| chain_memory_bl | 10,871 | 10,852 | 10,136 | 735 | 716 |
| lookup_state_reuse | 2,142 | 2,162 | 1,855 | 287 | 307 |
| host_inline_units | 12 | 12 | 12 | 0 | 0 |
| host_inline_sites | 17 | 17 | 17 | 0 | 0 |

| Independent steady training window | Control bound entries | Candidate bound entries | Shared normalized guest-entry mass |
| --- | ---: | ---: | ---: |
| All bound TBs | 1,084,883,693 | 1,090,358,325 | 99.973% |
| Sources promoted by each broad-call build | 34,226,503 | 34,417,164 | 99.896% |

Normalized overlap sums the smaller of the two per-context frequencies after dividing each arm by its own total. Contexts include literal guest instruction addresses, bytes, translation key and both guest pages. The counts exclude profile-only transient TBs.

In three independently sampled missions on the control deployment, 429 of 21,974 active guest-callback samples hit the original float32_muladd function or its resolved libm FMA instruction sequence (1.95%). Removing that complete exclusive cost would imply 1.99% throughput gain under a fixed workload and unchanged cost elsewhere. The observed function samples cover more work than the instruction substitution. The separately counted helper training flights also include startup and were excluded from timing. A read of the actual guest emulator’s ELF resolver slots confirmed the expected FMA target before each measured candidate mission.

## Paired measurements

| Block | First arm | Polling cadence | Control / candidate mean sibling busy | Throughput change |
| ---: | --- | ---: | ---: | ---: |
| 1 | control | 3.0 µs | 1.78% / 1.46% | +0.86% |
| 2 | candidate | 3.5 µs | 4.38% / 1.64% | −1.75% |
| 3 | candidate | 3.0 µs | 3.86% / 1.56% | +2.73% |
| 4 | control | 3.5 µs | 2.29% / 2.37% | +6.36% |
| 5 | control | 3.0 µs | 2.20% / 3.54% | −1.43% |
| 6 | candidate | 3.5 µs | 8.72% / 8.89% | +1.42% |
| 7 | candidate | 3.0 µs | 2.64% / 3.23% | −0.56% |
| 8 | control | 3.5 µs | 3.09% / 3.30% | +1.89% |

There were 2 rejected or incomplete attempts across the eight registered blocks. The analysis used blocks 1, 2, 3, 4, 5, 6, 7, 8. Minimum tick retention was 99.672% and maximum native vCPU runnable wait was 1.030%. Both arms landed after five waypoints. Every pair used the same sampling cadence and seed, with counter-free immutable restores and positive TB links. The vCPU, plant and observer ran on physical cores 6, 7 and 4. The shared mission lock covered each pair, and each arm independently passed the quiet-host and in-mission checks.

Across the eight original first attempts, the measured change was −0.13% [−1.99%, +1.77%] on the same 82 callbacks. The sole block requiring a repeat had 3.14% average memory pressure in its original control flight. Its second candidate launch failed the native runtime signature before the mission. Both arms were repeated in their original order. The qualified and first-attempt estimates both span zero.

The isolated guest arithmetic results, differential output/FPSCR checks and cold-binding tests are recorded in the [host FMA component study](2026-12-03-arducopter-fma.md).

| Rejection reason | Pairs |
| --- | ---: |
| host pressure or missing telemetry | 1 |
| pre-mission startup failure | 1 |

## Callback changes

6 callbacks had an unadjusted paired 95% interval below zero. 0 retained a Holm-adjusted log-t p value below 0.05 across the 82 matched callbacks. The full table includes signed cost contributions, coverage and adjusted p values. All six nominally slower callbacks have zero exclusive FMA samples in the independent control profiles, with just 1–75 total samples per callback. These observations and the six paired intervals resolve no callback-specific FMA penalty. The two deployments also used separately trained native caches, with exact guest overlap reported above.

| Largest control time share | Control share | Throughput change, 95% interval | Contribution to fixed-mix cost |
| --- | ---: | ---: | ---: |
| `Copter::read_AHRS*` | 40.92% | +0.93% [−1.29%, +3.19%] | -0.364 pp |
| `Copter::update_flight_mode*` | 28.49% | +1.46% [−0.49%, +3.45%] | -0.404 pp |
| `Copter::motors_output*` | 8.83% | +0.88% [−1.07%, +2.86%] | -0.074 pp |
| `GCS::update_send` | 3.60% | −0.03% [−3.22%, +3.26%] | +0.004 pp |
| `Copter::run_rate_controller*` | 3.28% | +2.76% [+0.17%, +5.43%] | -0.087 pp |
| `Copter::update_land_and_crash_detectors*` | 2.60% | +0.82% [−1.47%, +3.16%] | -0.021 pp |
| `GCS::update_receive` | 1.66% | −1.53% [−3.98%, +0.99%] | +0.027 pp |

| Callback below zero, nominal interval | Control active-time share | Throughput change, 95% interval | Adjusted p value | FMA / all previous control samples |
| --- | ---: | ---: | ---: | ---: |
| `Copter::Log_Video_Stabilisation*` | 0.268% | −8.01% [−15.08%, −0.35%] | 1.0000 | 0 / 61 |
| `Copter::throttle_loop` | 0.331% | −5.34% [−9.41%, −1.08%] | 1.0000 | 0 / 75 |
| `AP_Airspeed::update` | 0.004% | −16.14% [−27.85%, −2.53%] | 1.0000 | 0 / 1 |
| `Copter::run_nav_updates` | 0.012% | −11.47% [−18.50%, −3.83%] | 0.7698 | 0 / 5 |
| `Copter::loop_rate_logging` | 0.151% | −5.28% [−7.98%, −2.50%] | 0.2360 | 0 / 28 |
| `Copter::gpsglitch_check` | 0.003% | −20.97% [−35.57%, −3.06%] | 1.0000 | 0 / 1 |

## Artifact identities

| Arm | QEMU SHA-256 | Compiled hot artifact | Sealed image SHA-256 |
| --- | --- | --- | --- |
| control | `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f` | `sha256:9e3b02d45bbd0a6d170acb63e0fc99635a0cdefb28ec662640459300e4918c3d` | `sha256:aefb3d0dea8d92f7ff832f426ac2148aebf0da18519d799a308a9863975eaf62` |
| candidate | `1164f5b0031416a4014b0dc8fb5202caa7bf93f3283dc406c727ce239a7812bf` | `sha256:fe7f7ba05b6a221ad18b1dd3c8ce18735345c695bae653a66dfdc817dd834622` | `sha256:8359b70e9414f67ac8cfa6bba62b44f9f218fb843af5f7de874b2ab7301bf564` |
