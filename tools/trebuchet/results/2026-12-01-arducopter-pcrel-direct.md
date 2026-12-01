# ArduCopter per-task throughput with direct-call TB-chaining

On the five-waypoint AUTO mission, enabling cross-page TB-chaining for direct Thumb calls changed ordinary O4 throughput by **−0.03%**. The paired 95% interval was **−1.18% to +1.13%**. Both O4 configurations averaged about 0.9% more throughput than plain FastDyn. Keep the direct-call option off by default for this workload.

| Candidate | Reference | Fixed-mix throughput change | Paired 95% t interval |
|---|---|---:|---:|
| O4, direct calls on | O4, direct calls off | −0.03% | −1.18% to +1.13% |
| O4, direct calls off | Plain FastDyn | +0.92% | +0.08% to +1.77% |
| O4, direct calls on | Plain FastDyn | +0.90% | −0.39% to +2.20% |

## What ran

Plain FastDyn ran the original O0 ArduCopter image through the ordinary JIT, with SuperCache and direct-call optimization disabled. The Trebuchet arms used the same FirmBOLT guest and separate scopt O4 caches trained with `QEMU_TB_DIRECT_BL=off` or `on`. Both published at O4-IRQ with steady edge profiles, helper-site profiles, four WHOPR partitions and immutable firmware restore. Both preserved instruction counting and interrupts. Every public cache record was PC-relative.

| Arm | Public TBs | WHOPR regions / members / internal edges | Direct-call activity |
|---|---:|---:|---|
| Plain FastDyn | — | — | Off |
| O4, direct calls off | 52,733 | 17 / 38 / 22 | Zero marked TBs or installed direct-call links |
| O4, direct calls on | 53,046 | 19 / 51 / 34 | 1,206 marked TBs at 1,202 guest PCs. Each timed flight installed 967–978 links and excluded two private regions containing marked sources. |

During ON training, eligible sources produced **1,503,825 slot-0 transfers out of 1,076,958,023 steady transfers (0.140%)**. The edge profiler disables native links while counting transfers. The installation counts above come from the timed flights and count newly installed links. These measures capture different aspects of the pass.

## Effects on individual tasks

| Scheduler callback | Share of OFF callback active time | ON vs OFF | Paired 95% t interval |
|---|---:|---:|---:|
| `Copter::read_AHRS` | 40.71% | −0.01% | −1.05% to +1.05% |
| `Copter::update_flight_mode` | 28.31% | +0.35% | −0.20% to +0.89% |
| `Copter::motors_output` | 9.06% | +0.41% | −0.85% to +1.68% |
| `AP_InertialSensor::update` | 1.24% | −9.51% | −11.00% to −8.00% |

The inertial-sensor callback lost throughput in all four blocks. Its pooled active time per invocation rose from 11.09 to 12.25 µs. The callback and its five observed first-level callees contained zero selected WHOPR members or host-helper inlines in either artifact. Among the 58 steady public TBs in the callback, 57 had identical native code after masking recorded relocation fields. The change was the call at `0x0808d0ea` to `AP_HAL::micros()`, whose entry runs the `micros32 *` virtual. Its public TB grew from 72 to 80 native bytes. The ON profile recorded 8,234 slot-0 transfers there in 8,234 invocations.

The guest stores the returned timestamp in `_last_update_usec`. The following conditional tests the temperature-calibration flag and took the same path on every profiled invocation in both arms. The callback body averaged 71.421 TB entries per invocation OFF and 71.414 ON. Its eight busiest loop blocks each ran three times per invocation in both arms. The training profiles narrow the local change to one source edge. The timed samples measure the whole callback, including nested callees. Attributing the extra microsecond to that edge would require a site-specific measurement.

## Measurement and identities

Four predeclared three-arm blocks yielded 12 valid flights. Every flight landed after waypoint five. The measurements used the same STM32F427 mission, plugin, 1 ms timer interrupt, shift-4 instruction counting, host CPU set and observer core. Each pair used the same sampling seed and interval. Throughput is invocations per active callback second. Each block weights the 83 callbacks by their reference invocation counts, and the reported change is the geometric mean of block ratios. Coverage was 100% of sampled callback active time, minimum scheduler-tick retention was 99.77%, and maximum vCPU run-queue wait was 0.12% of observed wall time. The four-block intervals quantify uncertainty across flights. Individual callback intervals are unadjusted for multiple comparisons. [Per-task rates and intervals](2026-12-01-arducopter-pcrel-direct-tasks.csv) · [Fixed-mix block ratios](2026-12-01-arducopter-pcrel-direct-blocks.csv)

| Input or artifact | SHA-256 |
|---|---|
| QEMU for all three arms | `73570475f265f604b06bbacac0e52634716a53352c0aea35daa24815fccd7352` |
| FastDyn plugin for all three arms | `d5a32613e99f286228cb344ff84828a758d401d5d925d6004c3203736643f008` |
| Original guest | `635b710899575a3c2508b7ef867d9a148a2910d6a11140da20540e126613b1ba` |
| FirmBOLT guest | `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079` |
| O4 artifact ID, direct calls off | `9c5fc903507f796858fea936ec366a4c3381477cc72104a8dc5bb69fbfc923f4` |
| O4 artifact ID, direct calls on | `6001a8cdd0993984bba20df57ddbeb66343badc9c40ea23a7e578739602590ba` |
