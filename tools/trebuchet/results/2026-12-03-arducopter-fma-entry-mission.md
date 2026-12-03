# ArduCopter O4 with hardware FMA at the ARM helper entry

Binding the ARM helper entry to a hardware FMA implementation changed per-task throughput by **−4.81% [−12.46%, +3.52%]** across 8 qualified pairs. The estimate uses the control invocation mix for 82 of 83 callbacks. The matched callbacks account for at least 100.000% of the sampled active time. [All callback rates and signed contributions](2026-12-03-arducopter-fma-entry-mission-per-task.csv)

## What executed

Both arms use the same FirmBOLT guest, plugin and board. Each uses its own QEMU-bound SuperCache, matched profile procedure, full O4 IRQ configuration, four WHOPR partitions, helper specialization and native inlining, broad memory-call TB chaining, multi-instruction TB chaining and lookup state reuse. The WHOPR regions, native inliner sites and exact guest identity overlap are listed below.

| Quantity | Control | Candidate |
| --- | ---: | ---: |
| WHOPR regions loaded | 14 | 14 |
| WHOPR regions activated | 14 | 14 |
| Region members loaded | 32 | 32 |
| Separate training flight, calls through captured scalar VFP muladd helpers | 28,866,165 | 29,708,851 |
| All counted helper calls in that training flight | 396,582,184 | 410,391,956 |
| Scalar FMA fraction of counted helper traffic | 7.279% | 7.239% |

The control whole-training-run census observed 28,158,142 ordinary ARM helper entries and 708,023 existing constant-argument helper wrapper entries.

The candidate whole-training-run census observed 28,965,738 ordinary ARM helper entries and 743,113 existing constant-argument helper wrapper entries.

The cold-bound entry applies when translated code calls the ordinary ARM helper. The audited constant-argument wrappers call the general-purpose float32_muladd directly. Their call counts therefore have separate rows in the retained census.

| Literal guest/code contexts | Control | Candidate | In both | Control only | Candidate only |
| --- | ---: | ---: | ---: | ---: | ---: |
| all_hot | 53,215 | 52,765 | 44,789 | 8,426 | 7,976 |
| chain_multi_bl | 1,864 | 1,843 | 1,613 | 251 | 230 |
| chain_memory_bl | 10,871 | 10,831 | 10,145 | 726 | 686 |
| lookup_state_reuse | 2,142 | 2,146 | 1,855 | 287 | 291 |
| host_inline_units | 12 | 12 | 12 | 0 | 0 |
| host_inline_sites | 17 | 17 | 17 | 0 | 0 |

| Independent steady training window | Control bound entries | Candidate bound entries | Shared normalized guest-entry mass |
| --- | ---: | ---: | ---: |
| All bound TBs | 1,084,883,693 | 1,080,956,938 | 99.958% |
| Sources promoted by each broad-call build | 34,226,503 | 34,159,290 | 99.913% |

Normalized overlap sums the smaller of the two per-context frequencies after dividing each arm by its own total. Contexts include literal guest instruction addresses, bytes, translation key and both guest pages. The counts exclude profile-only transient TBs.

In three independently sampled missions on the control deployment, 429 of 21,974 active guest-callback samples hit the original float32_muladd function or its resolved libm FMA instruction sequence (1.95%). Removing that complete exclusive cost would imply 1.99% throughput gain under a fixed workload and unchanged cost elsewhere. The observed function samples cover more work than the instruction substitution. The separately counted helper training flights also include startup and were excluded from timing. A read of the actual guest emulator’s ELF resolver slots confirmed the expected FMA target before each measured candidate mission.

## Paired measurements

| Block | First arm | Polling cadence | Control / candidate mean sibling busy | Throughput change |
| ---: | --- | ---: | ---: | ---: |
| 1 | control | 3.0 µs | 9.03% / 13.76% | −3.14% |
| 2 | candidate | 3.5 µs | 3.24% / 6.28% | −1.80% |
| 3 | candidate | 3.0 µs | 2.92% / 2.15% | +1.24% |
| 4 | control | 3.5 µs | 2.67% / 2.22% | −2.88% |
| 5 | control | 3.0 µs | 14.19% / 12.27% | +4.85% |
| 6 | candidate | 3.5 µs | 26.41% / 50.80% | −12.72% |
| 7 | candidate | 3.0 µs | 31.47% / 29.40% | −22.71% |
| 8 | control | 3.5 µs | 2.42% / 1.65% | +1.94% |

There were 6 rejected or incomplete attempts across the eight registered blocks. The analysis used blocks 1, 2, 3, 4, 5, 6, 7, 8. Minimum tick retention was 99.817% and maximum native vCPU runnable wait was 0.474%. Both arms landed after five waypoints. Every pair used the same sampling cadence and seed, with counter-free immutable restores and positive TB links. The vCPU, plant and observer ran on physical cores 6, 7 and 4. The shared mission lock covered each pair, and each arm independently passed the quiet-host and in-mission checks.

The isolated guest arithmetic results, differential output/FPSCR checks and cold-binding tests are recorded in the [host FMA component study](2026-12-03-arducopter-fma.md).

| Rejection reason | Pairs |
| --- | ---: |
| host pressure or missing telemetry | 6 |

## Callback changes

27 callbacks had an unadjusted paired 95% interval below zero. 4 retained a Holm-adjusted log-t p value below 0.05 across the 82 matched callbacks. The full table includes signed cost contributions, coverage and adjusted p values. The entry and helper execution counts come from separate missions, and do not determine a causal cycle count for a specific callback.

| Largest control time share | Control share | Throughput change, 95% interval | Contribution to fixed-mix cost |
| --- | ---: | ---: | ---: |
| `Copter::read_AHRS*` | 40.93% | −4.18% [−12.12%, +4.47%] | +1.993 pp |
| `Copter::update_flight_mode*` | 28.20% | −4.80% [−12.35%, +3.41%] | +1.534 pp |
| `Copter::motors_output*` | 8.78% | −5.75% [−14.01%, +3.31%] | +0.576 pp |
| `GCS::update_send` | 3.68% | −6.08% [−12.14%, +0.39%] | +0.255 pp |
| `Copter::run_rate_controller*` | 3.28% | −4.55% [−14.58%, +6.65%] | +0.181 pp |
| `Copter::update_land_and_crash_detectors*` | 2.59% | −3.38% [−11.00%, +4.90%] | +0.100 pp |
| `GCS::update_receive` | 1.73% | −7.56% [−13.57%, −1.13%] | +0.152 pp |

| Callback below zero, nominal interval | Control active-time share | Throughput change, 95% interval | Adjusted p value | FMA / all previous control samples |
| --- | ---: | ---: | ---: | ---: |
| `Copter::update_home_from_EKF*` | 0.071% | −26.39% [−32.61%, −19.60%] | 0.0062 | 0 / 12 |
| `Copter::Log_Video_Stabilisation*` | 0.271% | −9.94% [−15.38%, −4.14%] | 0.3957 | 0 / 61 |
| `AP_GyroFFT::sample_gyros*` | 0.091% | −24.15% [−31.61%, −15.88%] | 0.0314 | 0 / 20 |
| `Copter::throttle_loop` | 0.377% | −7.67% [−14.51%, −0.28%] | 1.0000 | 0 / 75 |
| `Copter::fence_check` | 0.044% | −11.41% [−20.53%, −1.24%] | 1.0000 | 0 / 13 |
| `AP_GPS::update` | 0.572% | −9.77% [−15.95%, −3.13%] | 0.7651 | 0 / 96 |
| `Copter::update_batt_compass` | 0.213% | −9.12% [−15.53%, −2.23%] | 1.0000 | 0 / 33 |
| `RC_Channels::read_aux_all` | 0.013% | −10.51% [−16.90%, −3.63%] | 0.6596 | 0 / 1 |
| `Copter::arm_motors_check` | 0.007% | −27.07% [−32.98%, −20.65%] | 0.0039 | 0 / 1 |
| `Copter::auto_trim` | 0.002% | −35.00% [−42.52%, −26.50%] | 0.0059 | 0 / 0 |
| `Copter::read_rangefinder` | 0.311% | −7.62% [−14.01%, −0.75%] | 1.0000 | 0 / 66 |
| `AP_Airspeed::update` | 0.005% | −19.80% [−31.32%, −6.33%] | 0.8206 | 0 / 1 |
| `Copter::update_altitude` | 0.122% | −11.98% [−20.97%, −1.98%] | 1.0000 | 0 / 28 |
| `Copter::update_precland` | 0.100% | −14.44% [−21.67%, −6.55%] | 0.3057 | 0 / 22 |
| `Copter::loop_rate_logging` | 0.151% | −12.78% [−22.54%, −1.79%] | 1.0000 | 0 / 28 |
| `Compass::cal_update` | 0.025% | −7.08% [−13.21%, −0.51%] | 1.0000 | 0 / 3 |
| `Copter::one_hz_loop` | 0.022% | −8.88% [−16.61%, −0.44%] | 1.0000 | 0 / 7 |
| `Copter::ekf_check` | 0.058% | −8.05% [−15.28%, −0.19%] | 1.0000 | 0 / 10 |
| `Copter::check_vibration` | 0.028% | −12.08% [−19.00%, −4.57%] | 0.5343 | 0 / 10 |
| `Copter::landinggear_update` | 0.005% | −16.54% [−28.20%, −2.98%] | 1.0000 | 0 / 3 |
| `GCS::update_receive` | 1.735% | −7.56% [−13.57%, −1.13%] | 1.0000 | 0 / 383 |
| `Copter::twentyfive_hz_logging` | 0.175% | −11.31% [−17.10%, −5.11%] | 0.3014 | 0 / 41 |
| `AP_Logger::periodic_tasks` | 0.329% | −14.65% [−21.45%, −7.26%] | 0.2098 | 0 / 61 |
| `AP_RPM::update` | 0.014% | −13.93% [−22.82%, −4.02%] | 0.9364 | 0 / 4 |
| `Copter::avoidance_adsb_update` | 0.050% | −11.64% [−18.27%, −4.48%] | 0.5114 | 0 / 10 |
| `Copter::terrain_update` | 0.151% | −8.54% [−15.46%, −1.05%] | 1.0000 | 0 / 31 |
| `AP_Vehicle::publish_osd_info` | 0.006% | −12.44% [−17.96%, −6.54%] | 0.1478 | 0 / 1 |

## Artifact identities

| Arm | QEMU SHA-256 | Compiled hot artifact | Sealed image SHA-256 |
| --- | --- | --- | --- |
| control | `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f` | `sha256:9e3b02d45bbd0a6d170acb63e0fc99635a0cdefb28ec662640459300e4918c3d` | `sha256:aefb3d0dea8d92f7ff832f426ac2148aebf0da18519d799a308a9863975eaf62` |
| candidate | `86956527350e894bb3fa2237d55b6b96acca444cd44c99dde79214b08b3a95af` | `sha256:506008ab7ead3e3c71d020c68d7dd174d2211b948991d9383d795fb51d9fd083` | `sha256:e86a0230bac9f00eaeb527899fac487f6555a6f8dc797c8c7880f14061a89a30` |

## Shared physical-core occupancy

The native vCPU ran on logical CPU 6 in every qualified mission. Its SMT sibling, CPU 22, averaged 10.41% busy during control missions and 20.61% during candidate missions. Higher candidate-minus-control sibling occupancy correlated with lower candidate throughput (Pearson r = -0.988). Occupancy comes from Linux CPU-time counters between mission start and landing and excludes idle and I/O wait.

| Qualified block | Core 22 busy, control | Core 22 busy, candidate | Signed difference | Fixed-mix gain |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 11.78% | 21.42% | +9.64 pp | −3.14% |
| 2 | 4.02% | 5.66% | +1.64 pp | −1.80% |
| 3 | 3.38% | 2.58% | -0.79 pp | +1.24% |
| 4 | 1.92% | 3.08% | +1.16 pp | −2.88% |
| 5 | 27.95% | 14.64% | -13.31 pp | +4.85% |
| 6 | 27.37% | 55.64% | +28.27 pp | −12.72% |
| 7 | 3.85% | 59.07% | +55.22 pp | −22.71% |
| 8 | 3.04% | 2.80% | -0.24 pp | +1.94% |

The two largest adverse occupancy imbalances occurred in blocks 6 and 7. The candidate spent 55.6% and 59.1% of those windows sharing its vCPU core. Block 5 had the opposite imbalance. A descriptive linear fit gives −0.20% at zero occupancy difference, estimated after inspecting the pairs. The primary estimate above includes every original qualified pair. A separate eight-pair trial was registered with measured limits on all three SMT siblings and fresh seeds. [All complete paired occupancy measurements](2026-12-03-arducopter-fma-entry-mission-smt-by-pair.csv)
