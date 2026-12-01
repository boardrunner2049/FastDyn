# ArduCopter per-task throughput with direct-call TB-chaining and sealed replay

**With both passes enabled, throughput rose 4.08% over plain FastDyn** (95% paired interval +2.39% to +5.79%) and **2.81% over matched O4 with both options off** (+1.27% to +4.37%). The combined configuration beat plain FastDyn in each of five paired blocks.

The five-waypoint AUTO mission used FastDyn’s Cortex-M4 board, a 1 ms timer IRQ and shift-4 instruction counting. Plain FastDyn ran the original O0 firmware without SuperCache. It shared this runtime’s automatic firmware PC index with the optimized arms. Every optimized arm ran the same FirmBOLT O4 firmware, with a scopt O4-IRQ cache trained on the mission, helper inlining, four-partition WHOPR and immutable firmware restore. Throughput is completed callbacks per active host second while executing a scheduler task. [Mission and pass switches](../firmware/arducopter/README.md)

## Pass effects

| Configuration | Reference | Fixed-mix throughput change | Paired 95% interval |
|---|---|---:|---:|
| Ordinary PC-relative O4 | Plain FastDyn | **+0.92%** | +0.08% to +1.77% |
| Ordinary PC-relative O4 + direct-call TB-chaining | Ordinary PC-relative O4 | **−0.03%** | −1.18% to +1.13% |
| Ordinary PC-relative O4 + direct-call TB-chaining | Plain FastDyn | **+0.90%** | −0.39% to +2.20% |
| Open exact-PC O4 | Plain FastDyn | **+1.23%** | +0.72% to +1.74% |
| Open exact-PC O4 + direct-call TB-chaining | Open exact-PC O4 | **+0.56%** | −3.47% to +4.75% |
| Open exact-PC O4 + direct-call TB-chaining | Plain FastDyn | **+1.80%** | −2.39% to +6.16% |
| Sealed O4 | Open exact-PC O4 | **+1.78%** | −1.79% to +5.47% |
| Sealed O4 + direct-call TB-chaining | Sealed O4 | **+1.02%** | −2.50% to +4.66% |
| Sealed O4 + direct-call TB-chaining | Open exact-PC O4 + direct-call TB-chaining | **+2.24%** | −1.47% to +6.10% |
| Sealed O4 + direct-call TB-chaining | Open exact-PC O4 | **+2.81%** | +1.27% to +4.37% |
| Sealed O4 | Plain FastDyn | **+3.03%** | −0.27% to +6.45% |
| Sealed O4 + direct-call TB-chaining | Plain FastDyn | **+4.08%** | +2.39% to +5.79% |

The estimated change in the direct-call effect when switching to sealed replay was +0.46% (95% interval −4.61% to +5.79%). The ordinary PC-relative sensor callback lost 9.51% throughput, even though the mission-wide effect was close to zero. [Ordinary O4 per-task results and code audit](2026-12-01-arducopter-pcrel-direct.md)

The earlier +27.65% result compared full O4 before and after the firmware PC index was added. The reference here already has that index. [Firmware-index measurements](2026-12-01-arducopter-firmware-index.md)

The ordinary PC-relative comparison uses a separate executable for its three arms. The five-arm comparison uses the deadline-corrected executable for its four optimized arms and its plain FastDyn reference. The ordinary exact-PC arm in that comparison uses the same hot native bytes as its corresponding sealed arm. A different direct-call setting changes the generated code and cache signature, so each setting has its own matched training and replay artifacts. The direct-pass estimate includes any change in the regions the compiler subsequently selected. [Fixed-mix comparisons by flight block](2026-12-01-arducopter-runtime-comparisons.csv) · [All callbacks and paired intervals](2026-12-01-arducopter-runtime-per-task.csv)

| Scheduler callback | Direct-call TB-chaining in open exact-PC O4 | Sealed vs open exact-PC O4, direct calls off | Sealed O4 with direct calls vs plain FastDyn |
|---|---:|---:|---:|
| `Copter::read_AHRS` | +0.48% | +1.27% | +2.27% |
| `Copter::update_flight_mode` | +1.57% | +2.44% | +3.49% |
| `Copter::motors_output` | −0.56% | +0.80% | +7.42% |
| `Copter::run_rate_controller` | −0.43% | −0.39% | +0.95% |
| `AP_InertialSensor::update` | −1.14% | +0.52% | +5.16% |

The following counts distinguish diagnostic flight activity from successful link installations in the timed flights. All four exact-PC O4 arms activated 14 regions and shared a compiler configuration with 17 host-helper edits. The sealed rows had zero additional JIT translations in every timed flight.

| Replay arm | WHOPR regions activated | New public TBs in diagnostic flight | Deadline singleton fallbacks in diagnostic flight | Direct-call link installations per timed flight |
|---|---:|---:|---:|---:|
| open-off | 14 | 4,778 | 0 | 0 |
| open-on | 14 | 4,502 | 0 | 942–999 |
| sealed-off | 14 | 0 | 7,413 | 0 |
| sealed-on | 14 | 0 | 6,997 | 1,174–1,235 |

## Which calls TB-chaining eliminated

The direct-call pass, enabled by `QEMU_TB_DIRECT_BL=on`, replaces lookup on eligible standalone direct Thumb calls across a QEMU guest page. The first trip through ordinary dispatch validates the mapping and installs the link. Subsequent transfers jump to the callee’s full TB entry. Existing invalidation removes a link after a relevant mapping or debug change. The emitted direct transfer adds no per-call guard. [Runtime implementation](https://github.com/boardrunner2049/qemu/blob/86be4f24f3bdbc8011655145a97a6e290bcda228/accel/tcg/cpu-exec.c) · [Callback and MPU regression cases](https://github.com/boardrunner2049/qemu/blob/86be4f24f3bdbc8011655145a97a6e290bcda228/tests/tcg/arm/test-direct-bl.py)

In the two attribution flights, the helper accounted for 35.9% of active callback samples. Of 6,315 samples attributed to public calls to `helper_lookup_tb_ptr`, 2,708 came from direct off-page Thumb calls and 3,013 from returns. Of the 2,708 calls, 2,618 ended a multi-instruction source TB. Only 90 had a one-instruction source, and three of those crossed a second source page. The remaining 87 accounted for 1.38% of the attributed helper samples and 0.49% of all 17,815 active callback samples. In ordinary PC-relative training, eligible sources accounted for 1,503,825 of 1,076,958,023 steady transfers (0.140%). The four timed ON flights installed 967–978 direct links each. The existing WHOPR regions also had little leverage on this particular lookup. All 22 admitted transfers in a separate same-artifact control already used ordinary direct jump slots. Enabling those 17 regions changed throughput by +0.18% (95% paired interval −1.97% to +2.37%). [Callback audit](2026-12-01-arducopter-callback-audit.csv) · [WHOPR pass ablation](2026-12-01-arducopter-whopr-ablation.md)

A leading `*` in the argument field of `virtuals.txt` marks a PC-changing FastDyn callback. The plugin supplies `QEMU_PLUGIN_CB_RW_CFI` and QEMU exits the TB immediately after the callback. Unmarked callbacks retain their normal fallthrough semantics. A callback that changes other translation state, such as instruction-fetch permissions, requires separate treatment when installing a direct edge. The ArduCopter model has 18 starred and eight unstarred virtuals and 47 independent writes to R15 in `modifiers.txt`. No source callback or inline R15 write appeared before any of the 2,708 sampled calls. Eleven calls landed on starred callees and seven landed on R15 modifiers, which still execute at the full destination entry. [FastDyn registration](../../../core/core.c) · [QEMU callback code generation](https://github.com/boardrunner2049/qemu/blob/86be4f24f3bdbc8011655145a97a6e290bcda228/accel/tcg/plugin-gen.c) · [Per-trace counts](2026-12-01-arducopter-callback-audit.csv)

An offline screen that allowed a prefix of selected integer-register instructions reached 393 sampled calls across 222 source TB identities, including the 87 above. That corresponds to 2.21% of active callback samples observed inside the helper. The wider rule would require a proof for every preceding instruction and plugin effect. This study measured the shipped one-instruction pass. [Source eligibility audit](2026-12-01-arducopter-callback-audit.csv)

## Sealed instruction deadlines and hot code

Sealed replay uses `QEMU_SC_SEALED=icount` with an independently verified coverage cache and the original instruction-count and IRQ entry logic. On the corrected executable the two producers verified all 1,887,191 executable halfword addresses in the canonical context, 12,414 sparse Thumb IT-state entries and 31,959 entries on pages captured in additional modes. The corrected training snapshots matched every hot record to a sidecar entry, 53,062 with direct calls off and 53,201 with them on. Those matched records covered over 99.9996% of steady training dispatches. A missing key stops execution. The measurement retained QEMU's guest-state recovery and kept both optimized caches on immutable-firmware restore. [Capture and replay contract](../../scopt/docs/qemu.md) · [Training, switches and reproduction](../firmware/arducopter/README.md)

The initial implementation let a one-instruction deadline TB occupy the ordinary dispatch key. At the same address a short deadline could return seven instructions, a later lookup could return a TB without a host-PC recovery interval, or an ordinary lookup could keep returning a singleton in place of optimized code. The correction registers the fallback for precise host recovery, leaves ordinary guest dispatch available to the longer TB or WHOPR region and keeps the one-shot deadline outside link installation. The regression fixture exercises both activation orders, repeated deadlines, individual invalidation and full cache flush. The earlier estimate of −4.93% describes the superseded runtime. [Diagnosis and controlled measurements](2026-12-01-arducopter-sealed-deadline.md) · [Runtime correction](https://github.com/boardrunner2049/qemu/commit/5f3b9a2237ceb88fc7fcca8083d7ae98be96107b) · [Release regression fixture](https://github.com/boardrunner2049/qemu/blob/86be4f24f3bdbc8011655145a97a6e290bcda228/tests/tcg/arm/test-sealed-icount-deadline.py)

After the correction, the sealed flight with direct-call chaining off spent 2 of 8,432 active callback samples (0.024%) in coverage singletons, compared with 449 of 9,400 (4.78%) on the earlier runtime. Samples in singletons sharing their key with a longer hot TB fell from 189 to one. The corrected sealed flight still spent 3,137 samples (37.20%) in `helper_lookup_tb_ptr`. Each native-code profile comes from one instrumented flight and measures where time went. The paired flight blocks above provide the throughput estimates. [Corrected and superseded native-code profiles](2026-12-01-arducopter-sealed-deadline.md#corrected-deadline-behavior)

## Measurement and identities

Five position-balanced blocks comprised 25 timed flights on the corrected executable. The separate ordinary PC-relative study comprised four three-arm blocks and 12 timed flights. Every timed flight reached waypoint five and landed. Each task rate is its number of completed invocations divided by its active host time. Within a block the reference’s invocation counts fix the callback mix. The headline estimates use the geometric mean of paired throughput ratios with a two-sided Student’s t interval on log ratios. Per-task intervals are unadjusted for multiple comparisons. Minimum tick retention in the five-arm study was 99.59%, matched callbacks covered at least 99.9997% of observed active callback time, and maximum vCPU runnable-queue wait was 0.16% of the timing window. The first block included two unusually long open-flight wall times. Omitting that whole block as a sensitivity check gives +3.87% for sealed O4 with direct calls versus plain FastDyn and +2.48% versus open exact-PC O4 with direct calls off. Every block contributes to the reported estimates. [Per-task rates and intervals](2026-12-01-arducopter-runtime-per-task.csv) · [Block-wise gains and coverage](2026-12-01-arducopter-runtime-comparisons.csv)

| Input | Identity |
|---|---|
| Corrected QEMU executable | `4e21c9bb42732616be07b580f92cc7bb1015c7852ac41007586711365083b390` |
| FastDyn plugin | `d5a32613e99f286228cb344ff84828a758d401d5d925d6004c3203736643f008` |
| FirmBOLT optimized guest | `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079` |
| Original FastDyn guest | `635b710899575a3c2508b7ef867d9a148a2910d6a11140da20540e126613b1ba` |
| Hot scopt artifact with direct calls off | `sha256:99239dbc64a8bf2ec1a652f59f0413e14c5397b86e024266834f79cc70d567d5` |
| Hot scopt artifact with direct calls on | `sha256:cac64497fdfbf053be8cfbcee45642cb30a3e66cee6dd3a36e6124d5e4725201` |

The task CSV uses a trailing `*` on the names of fast scheduler callbacks counted once per accepted tick. In `virtuals.txt`, the PC-changing marker appears at the start of the callback’s separate argument field.
