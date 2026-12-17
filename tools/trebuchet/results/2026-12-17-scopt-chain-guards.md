# What SCOPT adds to an ordinary warm cache

On the full FreeRTOS Compute workload, offline chaining alone saved **12.36%** vCPU time against ordinary warm. Default O4 saved **13.37%**. The incremental improvement from the other O4 passes together was **1.05%** against the chaining-only build. The two arms used the same original cache, QEMU, FastDyn plugin and held-out inputs.

## Removing passes from O4

| Paired vCPU time change, 95% interval | Original Compute | 64-frame Compute |
|---|---:|---:|
| Chaining alone vs ordinary warm | −12.36% [−12.75%, −12.12%] | −7.38% [−8.48%, −5.57%] |
| Full O4 vs ordinary warm | −13.37% [−13.72%, −13.17%] | −8.05% [−8.68%, −7.53%] |
| Full O4 vs chaining alone | −1.05% [−1.38%, −0.68%] | −1.16% [−1.77%, +0.42%] |
| O4 with native helper inlining disabled vs full O4 | +0.39% [−0.03%, +0.60%] | +2.08% [+0.53%, +2.79%] |
| O4 with helper specialization disabled vs full O4 | +0.22% [−0.11%, +0.55%] | +0.29% [−0.57%, +0.98%] |

The chaining-only compiler ran the static and return chaining passes. Each of the final two rows removes one pass while the others remain active. Passes can interact. Ordinary warm contains 1,099 generic TBs. Each launch began from a fresh private copy of its assigned cache.

O4's training receipt identified one native inline site with 34,731 counted calls. For 215 nominated sites the inliner could not prove a supported lowering of the helper body, and 247 others lacked supported recovery. The 28 specialized helper call sites came from a separate linker pass. Training counts include lookup calls that subsequent chaining can bypass.

## Where the optimized workload spends time

Across three independent full-length held-out inputs, the share of samples directly inside `helper_lookup_tb_ptr` fell from 239/1,587 (15.1%) on raw to 58/1,390 (4.2%) on O4. In a further 12 diagnostic O4 launches, 4,308/5,777 samples (74.6%) mapped to the executable bytes of published public TBs. A single x86 instruction form, a load of the TLB addend, accounted for 576/5,777 samples (10.0%). In the hottest sampled TB this load followed the TLB tag check and supplied the host address for the guest load. The sampling evidence identifies where to investigate. It does not assign an exact stall cost to an instruction or establish how much of this work can be removed safely.

These samples came from the interrupted vCPU thread at randomized intervals of on-CPU execution between the firmware markers. They were collected separately from the scored launches. Symbol counts describe the instruction pointer and exclude time attributed to callees.

## Generic chain-guard change

SCOPT aligns the mutable jump field of each guarded chain. Previously, a successful conditional branch landed at the start of the alignment padding. The linker now targets the jump instruction directly. The emitted guard still checks the same conditions. Existing compact guards enter by fallthrough. The validator accepts both the original padding start and the jump, verifies the padding and alignment, and rejects a branch into the middle of the padding or the jump.

An independent comparison of the rebuilt artifacts checked every public record and body. The only changed public machine-code bytes were conditional branch displacements. In Compute, 225 branches skipped one NOP and 28 skipped three. In Libbench, the counts were 82 and eight. All jump fields kept their addresses and all guard failures kept their original destinations.

| New guard vs original O4 guard | Paired vCPU time change | 95% interval |
|---|---:|---:|
| Original Compute, 72 pairs | −0.01% | −0.11% to +0.36% |
| Short Compute, 72 pairs | +0.49% | −0.85% to +1.39% |
| Libbench, 96 pairs | −0.48% | −0.68% to −0.09% |
| Libbench, independent single-worker repeat, 72 pairs | −0.48% | −0.81% to −0.22% |

A separate experiment shortened branches in single-target guards and used a shorter PC-field displacement when encodable. Relative to rebuilt O4 it changed full Compute by +0.10% [−0.45%, +1.54%], short Compute by +1.16% [−1.83%, +1.67%] and Libbench by −1.47% [−2.35%, +0.77%]. Only the change to the taken branch destination shipped.

## Measurements

Compute used the original 2,400-frame, 14-pass inputs and the short 64-frame, one-pass inputs on the same 25 MHz Cortex-M3/32-IRQ fixture as the original regression test. It used the host thread CPU clock at the firmware markers. Libbench used the CPU runtime from the same vCPU thread's Linux schedstat at the semihosted START and DONE markers. Each firmware used the same QEMU executable and capture across its comparison arms. Every scored launch checked its full expected output. Each interval resampled within core and input using 20,000 paired bootstrap resamples of the median log ratio.

The CSV contains 1,968 scored launches. The six-arm ablation and four-arm comparison balance execution position. The two-arm studies balance order within input and core. In the CSV, Compute seeds are numbered 201–203 and Libbench inputs 1–3. [Timing data](2026-12-17-scopt-chain-guards-vcpu.csv) · [Prior O4 versus warm comparison and marker clock](2026-12-16-sparse-unsealed-compute.md#scopt-o4-versus-ordinary-warm)
