# LLVM helper specialization in scopt O4

Each result is the incremental throughput change from enabling `--helper-spec` against `--no-helper-spec` in the same O4 configuration. Both arms used the same QEMU binary, FirmBOLT O4 firmware, four-partition scopt WHOPR, and verified immutable caches. A positive value means the callbacks ran faster during sampled active time on ArduCopter, or the FreeRTOS workload completed its timed region faster. The paired 95% intervals apply to each workload individually and to these frozen builds and inputs.

| Workload | Throughput change | Paired 95% interval | Observations |
|---|---:|---:|---:|
| ArduCopter | +2.17% | −0.73% to +5.16% | 6 mission pairs |
| compute | +1.84% | +0.05% to +3.66% | 24 input pairs |
| kernbench | +1.19% | +0.15% to +2.23% | 24 input pairs |
| libbench | −0.69% | −1.65% to +0.27% | 24 input pairs |

## ArduCopter

The five-waypoint Cortex-M4 mission used a 1 ms timer IRQ, shift-4 instruction counting, exact-PC pretranslation, strict sealed replay, and direct-call TB chaining. The independently trained caches passed a mission qualification before timing. We timed six balanced pairs with matching observer cadence and seed. All twelve missions landed after completing all five waypoints. The fixed callback mix includes 81 of 83 tasks and covers at least 99.9990% of observed active callback time. The metric weights callback costs by the control's invocation mix within each pair. The interval uses the six paired log ratios. The observer retained at least 99.47% of scheduler ticks per flight. The highest vCPU runnable wait was 0.11% of wall time. [Per-task throughput](2026-12-01-o4-helper-spec-arducopter-tasks.csv)

These three callbacks account for 78.42% of control active time. The intervals apply to each callback individually.

| ArduCopter callback | Control active time | Throughput change | Paired 95% interval |
|---|---:|---:|---:|
| `Copter::read_AHRS` | 41.06% | +1.29% | −1.44% to +4.10% |
| `Copter::update_flight_mode` | 28.51% | +2.79% | +0.07% to +5.59% |
| `Copter::motors_output` | 8.86% | +3.42% | +0.89% to +6.01% |

In order, the six pairs gained +1.57%, +0.84%, +0.88%, +1.29%, +0.63%, +8.02%. The median pair gained 1.08%. In the final pair the control took 913,886 active nanoseconds per scheduler tick, up from 851,305–856,678 in its previous five flights. The specialized run stayed within its earlier range. Both flights passed the timing and mission checks. The cause of the slower control is unresolved, and all six pairs are included.

The diagnostic helper profile attributed 31,898,073 invocations to 1,755 native call sites targeting specialized helpers. The control had zero such call sites. The largest group was 22,435,073 calls to `helper_cpsr_write` with mask `0xf0000000`. LLVM reduced the general register update to the four condition flags and retained QEMU’s call to `arm_rebuild_hflags`. All specialized variants combined accounted for 7.97% of profiled helper invocations. Call counts do not give their share of CPU time. These diagnostic counts cover the training mission. The timed flights collected scheduler observations without helper counters.

The new symbols remained eligible for native inlining. Three constant-shift sites and one add-and-set-Q site were inlined, covering 88,663 profiled calls. For the hottest condition-flag variant, scopt kept the call at 248 hot sites (22,172,243 calls) because the specialized body still calls `arm_rebuild_hflags`. The generic control also retained the helper call at hot sites.

Each mode inlined 17 native helper sites and activated all 14 WHOPR regions. The control installed 1,138 direct-call TB links and the treatment installed 1,213. We trained one artifact independently per mode and repeated flights with those artifacts fixed. The estimate includes differences in the code and links produced by those training runs.

## FreeRTOS

Compute, kernbench and libbench ran their existing Cortex-M3 FirmBOLT images and three final inputs. Eight counterbalanced blocks per firmware ran both modes on each input, pinned to the same physical core. Throughput uses host monotonic elapsed time between receipt of the guest START and DONE markers. Every execution returned all 16 expected result words. Each interval uses eight paired block log ratios with equal weight for the three inputs. [Paired active times](2026-12-01-o4-helper-spec-freertos.csv)

| Workload | Specialized native call sites | Specialized calls in helper profiling | Total profiled helper calls |
|---|---:|---:|---:|
| compute | 562 | 1,341,575 | 28,132,928 |
| kernbench | 532 | 3,529,361 | 23,150,968 |
| libbench | 372 | 276,374 | 26,714,318 |

In libbench, 240,000 of its 276,374 specialized training calls fixed the numerator of unsigned division to 0xffffffff. The divisor stayed dynamic and LLVM retained the host divide instruction. In compute and kernbench, writes to the Cortex-M BASEPRI register dominated specialized calls. Fixing the register selector lets LLVM remove most of the general register-write dispatch. These counts describe the helper-profile input. They do not measure exclusive helper CPU time.

Of 1,480 specialized sites across the three firmware snapshots, scopt’s existing inliner excluded 1,473 outside the observed loops and five below its 1,000-call threshold. It inlined the specialized shift helper at the same compute call site as the original helper. The remaining libbench divide site reached the same return-address-dependent fault path in either mode, and scopt kept both forms as calls.

### Full O4 compared with stock QEMU

**Historical comparison with different board settings.** The corrected
three-workload campaign uses the stock board’s processor clock and external
interrupt count throughout training and timing. [Corrected FreeRTOS results](2026-12-02-freertos-stock-matched.md)

On these three FreeRTOS workloads, stock ran the original O0 firmware on the standard Cortex-M3 `mps2-an385` board. The optimized arm ran FirmBOLT O4 firmware on FastDyn’s `cortexm` board with the same scopt O4 artifacts as the helper specialization study, including four-partition WHOPR, sealed immutable replay and `--helper-spec`. The reference was the Trebuchet suite’s stock Ubuntu QEMU 8.2.2 executable, `/usr/bin/qemu-system-arm`. The comparison includes the firmware, emulator and board changes together.

| Workload | Stock window, ms | Full O4 window, ms | Throughput change | Paired 95% interval |
|---|---:|---:|---:|---:|
| compute | 1,190.8 | 1,112.0 | **+7.08%** | +4.86% to +9.35% |
| kernbench | 1,165.1 | 1,327.3 | **−12.22%** | −13.27% to −11.16% |
| libbench | 826.3 | 565.9 | **+46.02%** | +44.28% to +47.78% |
| Three-workload geometric mean | 1,046.6 | 941.8 | **+11.13%** | +10.25% to +12.02% |

The kernbench loss came from the board’s interrupt configuration. FastDyn modeled 240 external interrupt lines and a 168 MHz clock. Stock modeled 32 lines and the firmware’s expected 25 MHz clock. A follow-up held the O4 executable, guest and cache fixed and changed each setting separately. The default configuration reproduced the loss at −12.49%. Matching both settings gave +16.20% throughput versus stock (paired 95% interval +13.64% to +18.81%). [Root cause and controlled measurements](2026-12-01-kernbench-interrupt-cost.md)

Each of eight blocks ran stock and O4 on all three final inputs per firmware, giving 72 pairs. Each firmware/input combination ran stock first four times and O4 first four times. The timed window runs from host receipt of the guest START marker to receipt of DONE, with startup, cache loading and offline optimization excluded. Both runtimes used single-threaded TCG, a 32 MiB TB cache, instruction counting disabled and host CPU 14. The 144 timed executions each returned all 16 expected result words.

Window times are geometric means. Throughput change is stock time divided by O4 time, minus one. Intervals use eight paired block log ratios with equal input weights. The three-workload estimate gives each firmware equal weight within each block. [All 72 paired measurements](2026-12-01-freertos-o4-stock-pairs.csv)

Stock executable SHA-256 was `e5dc5f9ef15a3f39d65666ae0ff8facc3ae08c97cf642dfa1164531aa91bfdfb`. The optimized executable SHA-256 was `1b5db2721618b78a5c8c350c4ada7d689dbbd26742896fd59f64cae00b599b81`.

## Pass and build

The catalog was compiled with LLVM 20.1.2 at O3. The four firmware training captures supplied 109 different constant argument combinations. The linker retained 99 variants across 23 helpers. The ten excluded combinations retained references to private QEMU functions. The original helper remains available for every call. TCG selects a variant while translating a call with proven integer constants. The emitted native call has no extra argument check. The cache identity includes the specialization setting. [Pass options and preparation](../../scopt/docs/O4.md)

QEMU SHA-256 was `1b5db2721618b78a5c8c350c4ada7d689dbbd26742896fd59f64cae00b599b81`. The ArduCopter control artifact was `sha256:ef71eaf80abc5a7f66078e7ab79851464d8aaaac857c432c76b81adaa31b341a` and the specialized artifact was `sha256:6612991e22ebf7495a3dcf64cc275360c2eebdba9b593dd76385af4761cf6702`.

## Validation

On the timed QEMU binary, 16 condition-flag inputs and 48 shift calls produced matching results and CPU-state changes with the pass on and off. A runtime-loaded shift amount used the ordinary helper. Both modes restored all nine cache-test records with zero new emissions and rejected a cache from the opposite mode. The FreeRTOS compute artifact also replayed with the mode selected from its published sidecar.

The Trebuchet suite passed all 114 tests. The broader scopt unit run passed 2,018 tests, skipped 495 and reported 26 failures. All 26 failing cases reproduced on the unmodified parent revision `29ed4191`.
