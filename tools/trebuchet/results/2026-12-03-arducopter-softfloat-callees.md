# Caller-specific SoftFloat code for six Cortex-M4 floating-point helpers

The six most frequently executed eligible helper forms accounted for 3,653,423 calls across 394 native sites during ArduCopter training. A Cortex-M4 guest showed **17.5% to 46.8% higher throughput** on the six ordinary finite-input cases with the per-object QEMU candidate. The standard relocatable catalog confirmed gains of **17.23% to 49.46%** against a matching bundled control. Active-task samples from three separate flights put the opportunity in context. Only 93 of 21,974 samples (0.42%) unwound through a verified native call to one of these six forms. This experiment has no paired whole-mission throughput estimate.

### What scopt could specialize

The existing ARM helper wrappers substituted the constant argument and called the general SoftFloat routine. Reproducing the deployed catalog returned byte-identical objects for all 67 VFP forms. Importing the matched SoftFloat LLVM object exposed a further call to a file-private routine explicitly marked noinline. The ordinary exporter refused each compare, divide, add, subtract and multiply form whose private reference survived.

The compare experiment retained the private SoftFloat comparison body and its original call boundary. Its operands, literal references and exception paths were available for LLVM interprocedural optimization. The arithmetic slow routines include local format state and, for divide and subtract, architecture-specific assembly. Three normal-C-ABI forwarding functions call the original private implementations. The LLVM sidecar checks each forwarder and redirects only its matching direct call. The already-existing SoftFloat fast-path tests and all FPSCR updates remain part of the generated helper. No additional runtime test selects the variant.

### Component results

Each row compares the final linked QEMU against the original broad O4 QEMU on the same checked guest. Each of 16 counterbalanced paired blocks measured vCPU running time for 9.6 million operations after warm-up. Brackets give paired 95% intervals. The training weights come from the original public native call targets and per-site profile for the release QEMU. The O4 host inliner applied none of these six wrappers.

| Guest operation | Measured mission calls | Warm sites | Component throughput change |
|---|---:|---:|---:|
| Reciprocal, 1.0 / x | 833,320 | 66 | +46.8% [45.2%, 48.4%] |
| Subtract, 1.0 − x | 644,719 | 62 | +17.5% [15.8%, 19.4%] |
| Signaling comparison with zero | 633,526 | 67 | +46.2% [44.7%, 47.8%] |
| Signaling comparison with 1.0 | 598,056 | 42 | +43.3% [40.6%, 46.0%] |
| Quiet comparison with zero | 480,084 | 46 | +29.6% [28.4%, 30.9%] |
| Multiply by 0.5 | 463,718 | 111 | +26.8% [25.7%, 28.0%] |

The signaling and quiet comparisons with a quiet NaN gained 24.9% [21.3%, 28.6%] and 23.2% [20.7%, 25.7%]. Directed-rounding reciprocal measured −0.8% [−2.7%, 1.0%]. Directed rounding selects the original software division. Three unselected two-variable arithmetic operations had intervals crossing zero.

Two earlier 16-block experiments put the original and specialized wrapper at the same native address, then reversed the placements. The normal-input reciprocal gained 36.4% and 36.5%. The signaling comparison with 1.0 gained 57.2% and 55.5%. These experiments used the initial implementation of the cold arithmetic entry.

### Regression diagnosis and validation

The first prototype made three private routines externally visible. Unselected two-variable subtract regressed 9.2% [−10.2%, −8.2%]. A control containing only the ABI change regressed 8.4% [−9.4%, −7.3%]. The ordinary subtraction hot routine retained the same normalized instructions, moved 16 bytes within its instruction-cache line and gained new neighboring code. Making private functions visible also introduced new CET entry instructions. Moving the new forwarding entries into a separate section preserved every byte of the original SoftFloat object's 167,810-byte text section. The forwarding-only control retained all 19,777 pre-existing native function addresses. With the repaired candidate, the same unselected subtract measured −0.3% [−2.4%, 1.8%].

The guest compared 595,872 numerical-result/FPSCR pairs bit-for-bit with the deployed QEMU across 2,069 inputs and 48 FPSCR configurations, including signed zeros, infinities, subnormals, both NaN types, rounding modes and sticky flags. A separate native breakpoint run confirmed 42 calls to each selected entry per arm. A fresh cache fixture authenticated all 32 callable ARM lookup-state functions and rebound eight warm sites. The final build preserved the 99-entry helper catalog.

The six selected functions accounted for 36/7,306, 27/7,193 and 30/7,475 active samples in three qualified broad-O4 flights. The attribution required native unwind records and a decoded call to the selected function in the actual published cache. The same analysis attributed 1,884 samples to other VFP helpers. These counts motivate testing broader floating-point workloads independently of a whole-mission claim for this cohort.

The first packaged candidate used per-object linkage. The maintained `scopt helper-softfloat` command also produced an ordinary relocatable 99-entry registry with six replacement objects, using the configured native and LLVM sources. The QEMU linked with the resulting bundle (`3eb41ffeb27a`) and its matching bundled control (`bd116873cbb2`) passed the same 595,872 numerical checks. Against this bundled control, the six normal-case gains were **17.23% [15.82%, 18.66%]** for subtract, **26.93% [26.23%, 27.64%]** for multiply, **46.76% [45.67%, 47.86%]** for reciprocal, **49.46% [47.33%, 51.61%]** for signaling compare-zero, **45.46% [43.16%, 47.79%]** for signaling compare-one and **29.20% [27.60%, 30.83%]** for quiet compare-zero. Each normal case had 16 qualified pairs.

With directed rounding, the bundled candidate measured **−1.35% [−2.54%, −0.16%]** against its bundled control and **−0.61% [−1.94%, 0.73%]** against the original QEMU. This case always uses the original software divider through the new forwarding jump. A separate diagnostic changed only the relative displacement of that one jump, targeting the same native divider directly after checking the compiler emitted an ENDBR and an unconditional jump at the C forwarding entry. It regained **1.07% [0.05%, 2.10%]** in directed rounding across 16 matched pairs, and **−0.63% [−1.98%, 0.74%]** on the ordinary finite input. Both diagnostics matched the full numerical oracle. The maintained production catalog retains the C ABI boundary.

The release executable SHA-256 begins with `5829863d744b`, the rejected prototype with `832f6af7580d`, the forwarding-only control with `7243345c9796` and the final candidate with `f6c20f6bcc97`. The local study at `/workspace/softfloat-caller-study` retains all first attempts, replacements, independent native objects, fixture receipts and profile joins.
