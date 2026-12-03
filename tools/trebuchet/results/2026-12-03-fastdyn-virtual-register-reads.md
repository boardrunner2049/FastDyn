# FastDyn virtual-callback register reads

The `-Dfast_register_reads=true` Meson option improves the shared register getter in FastDyn's plugin. The original full-O4 ArduCopter profiles put 127 of 21,974 scheduled-task samples in this read path (0.58%). The opportunity is small at mission scale. The registered per-callback timings below include the actual QEMU register API and callback bodies.

| Operation | FastDyn deployed build (-O0) | Compiler release build (-O3) | Qualified four-arm blocks |
|---|---:|---:|---:|
| 64-bit firmware clock | +21.02% [+19.86%, +22.23%] | +9.53% [+8.69%, +10.27%] | 10/12 |
| 32-bit firmware clock | +26.23% [+24.80%, +27.71%] | +9.49% [+8.27%, +10.85%] | 9/12 |
| Steady nonzero PWM write | +47.93% [+46.76%, +49.36%] | +13.08% [+12.34%, +13.82%] | 8/12 |
| Mixed general-register reads alone | +51.98% [+50.51%, +53.41%] | +15.48% [+14.55%, +16.39%] | 10/12 |

The option snapshots the existing thread-local buffer pointer for each read. After the original QEMU call fills the buffer, the plugin loads one little-endian 32-bit word using `memcpy` and the GLib endian conversion. This also handles unaligned data. The getter uses the same descriptor, QEMU entry point, read size check and register mapping in both modes. R0–R15, status, scalar FP and wider descriptors go through the original QEMU register provider. The upper half of an FP pair uses the original four-byte offset. A setter, including a callback changing the firmware PC, still runs its original GDB/QEMU operation. The setting defaults to off. [Build option](../../../docs/Building.md)

## Work exposed during the mission

The three existing sealed broad-O4 task sample files had 44/7,306, 40/7,193 and 43/7,475 FastDyn getter frames. Most getter samples came from the two firmware clock callbacks. Call-site recovery identified 61 from `hrt_micros64`, 42 from `write_channel`, eight from `micros32` and smaller contributions from GCS, UART and ADC. Saved register-argument slots were readable for 123 samples, comprising 74 LR, 25 R2, 17 R1, six R0 and one SP read. Another 35 samples contained the unmodified setter, including seven identifiable writes to PC. FastDyn installs the resolved virtual function pointer at translation/rehydration time. None of the 21,974 samples contained the callback-name lookup. Across the same sample set, 412 stacks contained some plugin frame and the instruction pointer itself was in the plugin for 130. At least 262 stacks resolved to a named virtual callback. The register byte buffer is already allocated once per calling thread. The active getter cost comes from buffer resizing/append, register dispatch, repeated TLS address resolution and byte reconstruction.

In a separate unchained steady training phase, the TB entry counts at the two registered clock hooks were 434,173 and 336,787. The servo hook started 165,740 TB entries. Their source bodies account for at least 1,102,440 register reads at those entries. These training counts and the profile’s runnable-vCPU samples have different denominators. Elapsed wall time includes periods when the guest has no runnable task.

## Measurement and verification

A small Cortex-M4 guest ran on QEMU `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f`. An instruction callback runs the real FastDyn virtuals registered from each module inside the vCPU. Each timer and servo arm completed 2,097,152 calls, with a separate warmup. Timers read the live virtual clock with the mission’s icount settings and returned to the guest’s Thumb LR. Guest time does not advance inside one metering callback. The fixture checked returned microseconds, destination PC, original LR, preserved PWM inputs and successful guest completion. PWM was held at a constant nonzero value after the first write. The previous PWM debug-setting optimization was off in every arm. The getter-only case performed 8,388,608 observed register reads with a checked checksum. Each counterbalanced block ran both configurations of both compiler modes. Throughput is completed operations per vCPU thread CPU second and intervals are paired 95% bootstrap intervals. The worker ran on logical CPU 17, sibling 1, with the controller on CPU 3. The historical comparison also waited for sibling activity below 8% over 0.7 seconds before starting each pair. Blocks required sibling activity at most 12%, imbalance at most 7 percentage points, and memory pressure at most 2% in each run.

The retained plugin from the profile has SHA-256 `d5a32613e99f286228cb344ff84828a758d401d5d925d6004c3203736643f008`. An initial independent 12-block check against that binary found a median 34.59 ns/read, versus 22.60 ns using the same QEMU API and the changed getter. A separate caller that kept prepared register handles and a byte buffer reached 18.28 ns. That caller is a diagnostic of residual cost. The production comparison uses four normal Meson builds. FastDyn’s `-Drelease=true` deliberately appends `-O0`. The separate compiler-release comparison sets `--buildtype=release -Drelease=false` so the actual core compile command uses `-O3`. Each off/on pair had identical flags except the tested feature.

The deployed-mode getter shrinks from 133 native instructions to 97 and from eight static TLS-resolver call sites to two. At `-O3` the compiler already eliminates repeated address calculations. The remaining four byte loads and the shifts used to assemble a word reduce to one native word load in that build. A source-level getter-only saving of approximately 35% times the sampled read share of 0.58% suggests roughly 0.20% as an illustrative whole-task estimate for the deployed mode. It assumes proportional cost and unchanged task mix. The experiment measured individual callbacks. Whole-mission throughput requires a paired mission comparison.

Across all four plugin builds a second guest initialized its GPRs and FP register pairs to distinct patterns and checked 58 getter IDs and aliases against the original QEMU descriptor bytes, including SP, PC, status and S0–S31. All returned value streams matched byte for byte. A separate register provider checked opaque handle identity, four- and eight-byte reads plus forced growth to 128 bytes, both FP half selections, thread-local reuse across repeated calls, and original abort behavior on a failed read, a zero-byte read and three-/seven-byte short reads. [Runnable provider tests](../../../tests/integration/register_reads/check.py)

## Exact historical plugin comparison

The original release plugin was rebuilt and relinked byte for byte. The second entrant recompiled only its core module and relinked it with the original remaining release objects. It has SHA-256 `af73e838c9ca1bfe4b1ec817ac0d89482585cc5a91823b9a93704ef55b043853`. This independent comparison used the same vCPU, real callbacks, checked Cortex-M4 guest and quality gates as the four public-build arms.

| Operation on the historical runtime | Original median ns | New median ns | Throughput change | Qualified pairs |
|---|---:|---:|---:|---:|
| 64-bit firmware clock | 70.46 | 57.82 | +21.18% [+19.72%, +22.70%] | 8/8 |
| 32-bit firmware clock | 60.51 | 47.94 | +24.89% [+22.54%, +27.12%] | 8/8 |
| Steady nonzero PWM write | 75.62 | 50.28 | +48.32% [+46.55%, +50.36%] | 7/8 |
| Mixed general-register reads alone | 34.53 | 22.49 | +54.46% [+52.70%, +56.12%] | 8/8 |

The original shift/or expression and the byte copy followed by little-endian conversion implement the same 32-bit value for every sequence of four bytes, independently of host byte order and alignment. Four Z3 counterexample checks were unsatisfiable for arbitrary register bytes on little- and big-endian hosts, at offsets zero and four. Only the buffer header pointer is cached during the call. The code fetches its data pointer after QEMU returns, so a provider can resize the buffer. Reads continue to use QEMU’s descriptor for the guest architecture and still validate the returned byte count before decoding. The plugin uses the existing QEMU ABI. The build with both this option and the PWM debug option enabled passed both feature tests. The general build without physics support passed the register tests too. Across the repository unit suite, 368 of 373 tests passed. The same five tests failed on the preceding build with the CMSIS SVD catalogue and Clang unavailable.

The first-attempt sensitivity uses every scheduled block, including those that failed a host-quality gate. Percentages below are descriptive.

| Operation | Current -O0 | Current -O3 | Historical release |
|---|---:|---:|---:|
| 64-bit firmware clock | +21.50% | +8.48% | +21.22% |
| 32-bit firmware clock | +24.62% | +10.79% | +24.89% |
| Steady nonzero PWM write | +46.46% | +12.44% | +48.77% |
| Mixed general-register reads alone | +52.57% | +15.96% | +54.26% |

The four-arm trials exhausted their quality-retry cap for these blocks, 64-bit firmware clock 9, 10, 32-bit firmware clock 5, 9, 10, Steady nonzero PWM write 9, 10, 11, 12, Mixed general-register reads alone 9, 10. All measured arms remain in the block file. Concurrent CPU1 compiler work was directly observed during block 9. The gate used measured sibling use and pressure independent of the timing result.

The historical trial reached the retry limit for Steady nonzero PWM write 1. The separate first-attempt table includes those blocks.

| Host quality across attempted blocks | Failed any gate | Sibling activity above 12% | Sibling imbalance above 7 pp | Memory stall time above 2% |
|---|---:|---:|---:|---:|
| Public four-build series | 57 | 43 | 48 | 14 |
| Historical plugin pair | 10 | 2 | 4 | 7 |

A block could fail more than one gate.

The study retained 94 attempted blocks and 37 qualified blocks across four workloads in the four-arm study. The exact historical two-arm series retained 41 attempted blocks and 31 qualified pairs. [All block measurements and quality checks](2026-12-03-fastdyn-virtual-register-reads-blocks.csv)
