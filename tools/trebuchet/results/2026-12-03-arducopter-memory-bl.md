# TB-chaining through guest memory operations on ArduCopter

Enabling `--chain-memory-bl` improved per-task throughput by **9.30%** on a fixed mix of ArduCopter flight tasks. The paired 95% interval was **+8.86% to +9.75%**, and all eight blocks favored the pass. An independent full-mission census measured **31.31% fewer successful next-TB lookups per scheduler tick**. The comparison uses the same FirmBOLT O4 firmware and sealed scopt O4 cache configuration in both arms. The extra option to relocate packed memoryless callers changed performance by **+0.29% [−0.17%, +0.75%]** when added to memory chaining. The follow-up baseline enables memory chaining and leaves packed relocation off.

## Per-task throughput

A task's rate is its completed invocations divided by the active host time attributed to that task, from mission start to landing. The largest two tasks account for 69.48% of control active time and each improved by about 9.6%.

| Task | Control active time | Control calls/s | Memory calls/s | Paired gain, 95% interval |
|---|---:|---:|---:|---:|
| `Copter::read_AHRS` | 41.00% | 2,882 | 3,158 | +9.58% [+9.05%, +10.10%] |
| `Copter::update_flight_mode` | 28.48% | 4,149 | 4,545 | +9.55% [+9.17%, +9.93%] |
| `Copter::motors_output` | 8.64% | 13,672 | 14,751 | +7.90% [+7.27%, +8.52%] |
| `GCS::update_send` | 3.65% | 22,683 | 24,217 | +6.78% [+5.77%, +7.80%] |
| `Copter::run_rate_controller` | 3.34% | 35,401 | 39,207 | +10.76% [+9.88%, +11.64%] |

The CSV includes all 83 scheduler entries, the count and calls per active second in each arm, the control time share, and all eight paired comparisons. A rate pools all qualified flights in an arm. A percentage pairs costs within each block before combining blocks, so it can differ from the ratio of pooled rates. The two rows without a paired estimate are `AP_Vehicle::send_watchdog_reset_statustext` and `AP_Filters::update`. The 81 fully matched tasks covered at least 99.9989% of active task time per flight. [All 83 task rows](2026-12-03-arducopter-memory-bl-per-task.csv)

## Passes and baseline

All four arms ran the same five-waypoint mission with sealed immutable firmware, interrupt handling and instruction counting. Each scopt O4 build used four WHOPR partitions and activated the same 14 private regions. Helper specialization was enabled and the native inliner accepted 17 call sites in 12 TBs. The control already applied direct-call chaining, including 1,864 multi-instruction callers under `--chain-multi-bl`, and reused proven lookup state at 2,142 callers under `--lookup-state-reuse`. An independent twelve-pair trial of `--chain-ram-bl` gave +1.40% [−0.81%, +3.66%], so that optional pass stayed off in every arm. Adding it after the broader memory pass produced zero more edits and byte-identical hot cache, runtime identity, bundle and profile. [Prior single-load comparison](2026-12-02-arducopter-ram-bl.md)

**Memory** enables `--chain-memory-bl`. It proves that a guest block ending in an immediate Thumb call can use the existing QEMU direct link after one or more scalar guest loads or stores. The proof covers TLB fast and returning slow paths and retains the original exceptional exits and destination icount prelude. On a warmed exit the host jumps directly to the complete callee entry. **Packed** enables `--relocate-packed-bl`. It moves other already-proven memoryless call sites whose replacement would exceed the original host slot. **Both** enables both options. [Pass configuration](../../scopt/docs/O4.md) and [memory-helper proof and runtime obligations](../../scopt/docs/closed-memory-helpers.md)

| Comparison | Fixed-mix throughput change, paired 95% interval | Positive blocks |
|---|---:|---:|
| Memory vs control | +9.30% [+8.86%, +9.75%] | 8/8 |
| Packed vs control | −0.18% [−0.68%, +0.32%] | 2/8 |
| Both vs control | +9.62% [+9.23%, +10.01%] | 8/8 |
| Both vs packed | +9.82% [+9.37%, +10.27%] | 8/8 |
| Both vs memory | +0.29% [−0.17%, +0.75%] | 6/8 |
| Memory, averaged over packed settings | +9.56% [+9.36%, +9.76%] | 8/8 |
| Packed, averaged over memory settings | +0.05% [−0.26%, +0.36%] | 5/8 |
| Interaction | +0.47% [−0.26%, +1.20%] | 6/8 |

The averaging rows use the geometric mean of the two conditional throughput ratios within each block. The interaction measures how much the ratio for memory chaining changes when packed relocation is enabled. The exact two-sided sign-flip p-value for the registered memory-vs-control comparison is 0.0078. The two observer cadences gave +9.33% [8.42%, 10.24%] at 3.5 µs and +9.28% [8.37%, 10.19%] at 7 µs.

## How many lookups disappeared

The training trace recorded 113,669,152 steady lookup-hit edges with an exact public source and destination. This gave the following opportunity estimate before the independent missions.

| Additional chains over control | Static sources | Sources used in training | Training lookup hits | Share |
|---|---:|---:|---:|---:|
| Memory | 10,871 | 5,022 | 34,224,243 | 30.11% |
| Packed | 326 | 157 | 779,370 | 0.69% |
| Both | 11,197 | 5,179 | 35,003,613 | 30.79% |

In a separate broad-memory mission, counters covered every newly emitted exit. From mission start to landing, **33,852,286 transfers took the installed link** and 1,001 took its reset path, across 33,853,287 completed transfers. The direct path accounted for **99.997%** of transfers at these sites. In total, 4,761 source sites used their warmed jump and their memory templates completed 337,643 slow operations during this window. A TB can contain several operations. The complete launch-to-landing census counted 73,847,698 warmed jumps and 9,991 reset exits. The diagnostic loaded all 14 private regions and installed 12,710 live links.

The global count used two additional missions, one with the control and one with memory chaining. QEMU's normal execution trace records both successful lookup exits and entries from its dispatcher. Subtracting `exec_tb` dispatcher events counts successes in the generic and state-specialized lookup helpers. QMP stopped the vCPU while switching the trace on at mission start and off at landing. Ordinary TB linking remained active. Both missions completed five waypoints with all 14 regions active. A small restored firmware independently exercised both helper forms with a known result of 97 execution records minus 17 dispatcher entries. Lookup misses and exceptional exits do not emit a success record.

| Independent traced mission | Execution trace records | Dispatcher entries | Successful lookups | Scheduler ticks | Lookups/tick |
|---|---:|---:|---:|---:|---:|
| Control | 114,161,610 | 5,788,513 | 108,373,097 | 8,226 | 13,174.46 |
| Memory | 80,379,720 | 5,797,611 | 74,582,109 | 8,242 | 9,049.03 |

The two full missions differed by 33,790,988 successful lookups in total. Dividing each count by its own scheduler ticks gives the **31.31% reduction** above. Mission lengths and task paths can differ between separately traced flights. The per-site count, training count and global reduction each have a different denominator. All throughput measurements used images without these diagnostic counters and ran without execution tracing.

## Which public lookup sites remain

The same unchained training trace contained 38,702,611 hits at the 12,735 public multi-instruction direct-call sites marked in the measured memory configuration, including 1,864 existing chains and 10,871 additional ones. Removing those sources from the original 113,669,152 exact, unflagged steady-phase public lookup hits leaves **74,966,541 training hits at 6,625 public source TBs**. The classification decodes the complete guest byte extent of each source in the bound firmware ELF and groups by its final Thumb instruction. The lookup-hit filter excludes already chained edge kinds, misses, incomplete matches and profile-only destinations. The public records can include members of private WHOPR regions.

| Final guest instruction class | Public source TBs | Training hits | Share of remaining hits |
|---|---:|---:|---:|
| Return (including PC restored from the stack) | 4,066 | 55,267,446 | 73.72% |
| Immediate call | 1,195 | 9,037,579 | 12.06% |
| Immediate branch | 636 | 5,049,754 | 6.74% |
| Other final instruction | 285 | 3,216,795 | 4.29% |
| Indirect call | 412 | 2,120,958 | 2.83% |
| Indirect branch or other PC write | 31 | 274,009 | 0.37% |

Return-ending blocks account for 73.72% of the remaining training hits. Of those, 43,556,362 hits originated at return sites with multiple observed destination PCs and 11,711,084 at sites with one observed destination PC. A single observed target still requires an offline proof before replacing the public lookup. Private continuations with a proved incoming caller can preserve the public return for other callers. This classification describes source instructions in the training trace. The **74,582,109** actual successful lookups in the separate broad-memory mission include generic and specialized runtime paths across the whole VM. [Private return proof and observed coverage](2026-12-02-arducopter-private-return-coverage.md)

The selection used training-profile SHA-256 `57125e9a7ce23b2978b5654f9981e670690f20223daaba5d511b1a0c6ca30540` and joined source/destination record identities with the linked memory artifact `9e3b02d45bbd0a6d170acb63e0fc99635a0cdefb28ec662640459300e4918c3d`. The measured memory arm’s pass receipts identify the already-marked source IDs. [SuperCache public-record layout and reader](../../scopt/scopt/formats/sc_records.py)

## Why packed relocation added little

Packed relocation removed a lookup that had already been specialized at each of its 326 sites. Those sites accounted for 0.69% of training lookups. Memory chaining eliminated the generic lookup at each of its 10,871 sites. The combined cache covered both disjoint sets. In independent qualification flights, 292 of the 326 packed sites and 9,984 of the 10,871 memory sites had installed links by landing. The placement change therefore worked, but exposed little additional lookup work on this mission.

Neither memory versus control nor both versus control showed a matched task whose nominal 95% interval lay wholly below zero. Packed versus control had three such tasks. The following checks use the flight's exact firmware, corrected training edges and linked native records. Per-task intervals are exploratory, and each nominal negative had a Holm-adjusted p-value of at least 0.63.

| Task and comparison | Paired change, nominal 95% interval | Observed exposure |
|---|---:|---|
| `AP_InertialSensor::update`, packed vs control | −1.80% [−2.67%, −0.91%] | The 67 public units of the callback kept the same code and placement. Two backend calls each executed 8,287 times. Relocating their caller moved incoming edges from 512 B and 54,976 B to about 26.6 MB, and their destructor destination from about 4.9 MB to 31.6 MB away. |
| `Copter::update_altitude`, packed vs control | −2.78% [−5.07%, −0.44%] | All 207 callback invocations returned. A call in `Log_Write_Control_Tuning` had 207 steady hits and moved 17,966,528 host bytes. Three other reachable packed sites also changed placement. |
| `AP_Generator::update`, packed vs control | −16.56% [−29.60%, −1.11%] | All 206 training invocations took the same null-backend return through two unchanged TBs. The task accounted for 0.00283% of reference active time, with 18–45 control samples per flight. |
| `Copter::motors_output`, both vs memory | −0.53% [−1.03%, −0.03%] | Across 8,287 callback entries, the trace reached 679 TBs including 129 broad-chain sites. Packed added zero reachable links and shifted or changed 54 existing TBs. |
| `Copter::check_vibration`, both vs memory | −4.57% [−7.87%, −1.14%] | All 207 observed calls returned. None of 68 reachable TBs acquired a packed chain. Ten existing broad-chain records in that graph moved by 106,880–120,960 host bytes, including six inside the callback. |

These records identify relocation exposure for two packed-only callbacks and a sparse, unchanged path for the third. The paired timing cannot establish which host cache effect caused an individual difference. Enabling both options moved existing broad-chain code as well as the newly packed callers. An earlier nominal packed slowdown for `AP_GyroFFT::update` disappeared in the final packed-versus-control comparison. All 8,287 observed calls tested whether FFT analysis was enabled and returned through the unchanged early-exit path. The nominal negative interactions for battery/compass updates and the vehicle’s 1 Hz update both had adjusted p = 1.0. Their reachable code included four and two packed sites, respectively, as well as shared logging and existing broad-chain code. Shared callee hits cannot be assigned exclusively to one task. The 1 Hz callback had only 20 training invocations. Vibration’s negative interaction also had adjusted p = 1.0. The memory option added the same 14 reachable links to that callback with either packed setting.

## Qualification and reproducibility

The registered design used eight complete four-flight blocks with order balanced across configuration and position. Each block used the same seed and observation cadence for its four flights. Timing used CPUs 8–11 and the sampler used CPU 12. For each task and arm we calculated active nanoseconds per call and multiplied by that block's control call count. Summing across the 81 common tasks fixes the work mix. The averages and two-sided t intervals use eight paired log throughput ratios. The CSV's Holm p-values use exact paired sign-flip tests adjusted across the 81 tasks within each contrast.

Every selected flight reached waypoint five, landed, restored immutable code with zero guest hash checks, and retained at least 99.01% of scheduler ticks. The largest vCPU runnable-queue wait share was 0.16%. Qualification required 99% retained ticks, 28 seconds with memory pressure below 2% and less than 8 MiB swap-out before launch, followed by at most 1% cumulative memory stall time, a peak ten-second pressure average below 5%, less than 64 MiB swap-out and at least 85% pressure-sample coverage during the task window. The same fixed paths and previously hashed disposable regular files served each arm with normal cache locking and restore behavior.

The 32 original flights yielded +9.18% [8.55%, 9.81%] for memory versus control. Blocks 2, 4 and 6 required six, five and one complete four-arm replacement attempts, respectively, using their original order, seed and cadence. The study retained all 80 timed flights. Block 2 encountered host memory pressure. At the slower observation cadence, missing sweep-end samples also pushed blocks 4 and 6 below tick retention. The estimator needs two adjacent complete sweeps to attribute task time and can drop more than one tick per missing end marker. On 80 tasks common to all attempts, weighting each original block equally and pooling its attempts yields +9.23% [8.80%, 9.67%] for memory and −0.16% [−0.64%, +0.32%] for packed.

The build used scopt snapshot `b6d8f841`, firmware SHA-256 `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`, and QEMU SHA-256 `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f`. The runtime installs cold links using the vCPU's active memory dispatch. A fresh capture bound to that binary contained 53,215 public TBs. The four builds used an identical verified native helper stage and WHOPR plan. The native IR reconstruction checked edited and unedited records against the unrestricted CLI receipt. One compilation had timed out during whole-program return specialization and committed zero partial edits. The successful retry increased only that offline watchdog from 600 to 1,800 seconds. The pass completed in 424.11 seconds. A separately published control reproduced the hot cache, runtime identity, profiles and bundle byte for byte. All 14 private region bodies matched across arms.

| Timed sealed cache | SHA-256 |
|---|---|
| Control | `2527d466d8a3e05da37146428d7b86183b12bb6885bde0d4b73d44d6e8cc6aaf` |
| Memory | `aefb3d0dea8d92f7ff832f426ac2148aebf0da18519d799a308a9863975eaf62` |
| Packed | `e61fc07f9ae8d6655b3036f4953ba4f631f2cc8d66af0dda45ba6c1e70219ba0` |
| Both | `98e62ca760a6b07ae4fe2933b1971f4a38b42f6c7d36c6c7280d3a13d00b8df8` |
