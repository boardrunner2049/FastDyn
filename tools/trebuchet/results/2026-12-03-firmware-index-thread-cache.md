# Caching the active firmware lookup table on the host thread

The Cortex-M4 firmware-index helper reads the vCPU’s jump-cache pointer, then reads the firmware slot-array pointer through it. We cached the latter in host thread-local storage on entry to TCG execution. The firmware hit then loads that pointer directly from the x86-64 thread segment. The prototype adds zero branches to the warm path. It applies on top of the firmware PC assertion on fill and by-reference lookup state. [Matched baseline](2026-12-03-lookup-key-copy.md)

## Checked guest throughput

Each comparison used 16 balanced paired blocks, the registered Cortex-M4 dynamic call/return fixtures, CPU affinity, and vCPU running time between guest markers. The two-target guest ran eight million iterations. The guests with 16 and 128 targets ran four million each and checked every selected target. Each cell gives the percentage change in operations per vCPU second with a paired 95% interval. [Fixture and driver](../experiments/firmware_index/compare.py)

| Guest | Separate source builds | Same executable layout |
|---|---:|---:|
| Two targets | +9.02% [+7.86%, +10.19%] | −0.24% [−1.11%, +0.63%] |
| 16 targets, 32 bytes apart | +4.40% [+3.68%, +5.13%] | −0.30% [−1.00%, +0.41%] |
| 128 targets, 64 bytes apart | +8.15% [+7.29%, +9.02%] | −0.60% [−1.48%, +0.28%] |
| 128 targets, 1,024 bytes apart | +7.73% [+6.94%, +8.52%] | −0.49% [−1.34%, +0.37%] |
| Two targets, firmware index disabled | +4.45% [+3.05%, +5.86%] | +1.07% [−2.03%, +4.28%] |

The reference rebuild reproduced the ID 16 executable digest `992cebda798a2481db3ffebd6eabfdb16155a53c0976253ffa8b0150e394ec4d`. The pointer-only candidate digest was `8ab38cf39e13e6e1703d346a6e2148db445a608d2f539db609ac3db6de8610b3`. Even with firmware indexing disabled, the separately linked candidate gained 4.45%. That guest takes the hashed path and never executes the changed firmware pointer load.

To isolate the load, a diagnostic control kept the candidate’s executable and thread-local setup. In each of the two generated-code lookup helpers the control loaded the old field through the jump-cache register. Two inert CS prefixes made that instruction the same length as the candidate’s thread-relative load. Every later instruction, branch and data address stayed in place. This test found no measurable benefit from choosing the alternate pointer. Both implementations still wait for the vCPU jump-cache load to compute the array index from the firmware base and check its bounds. The difference between the two full builds remains unattributed to any single change in instruction placement.

## Caching the firmware base and span

A second source build also cached the fixed firmware base and span at execution entry. Its generated helper issued three thread-relative memory operands for the subtraction, comparison and slot-pointer load. The ordinary CPU jump-cache pointer was still loaded for potential misses and the hashed path. A separate 16-block, four-configuration comparison changed the operands in place. Each helper could read the bounds, the pointer, both or neither from TLS. The diagnostic controls kept the addressing instructions the same length with a CS prefix and an index-free SIB encoding. All four executables shared the same entry setup, code and data placement.

| Guest | Full source build vs ID 16 | All three operands from TLS vs jump cache, same layout |
|---|---:|---:|
| Two targets | +2.35% [+0.80%, +3.93%] | −0.71% [−1.85%, +0.44%] |
| 16 targets, 32 bytes apart | +2.66% [+2.20%, +3.11%] | +0.12% [−0.58%, +0.84%] |
| 128 targets, 64 bytes apart | −0.85% [−2.09%, +0.42%] | −0.65% [−1.70%, +0.41%] |
| 128 targets, 1,024 bytes apart | +0.62% [−0.72%, +1.98%] | +0.73% [−1.22%, +2.72%] |
| Two targets, firmware index disabled | −2.67% [−4.49%, −0.81%] | +0.85% [−1.71%, +3.46%] |

Moving the bounds as well failed to produce a repeatable gain across the tested target sets. The separately built candidate slowed the hashed guest by 2.67%. That version places the bounds check on TLS even on the way to the hashed path. Holding the executable fixed gave +0.85% [−1.71%, +3.46%] for the same guest. The loaded values and paths matched in the correctness fixtures. The measured data do not identify a cost for a particular load that explains the source-build regression. We kept ID 16 as the reference for subsequent mission comparisons.

## Execution and correctness

The sole translated execution entry is reached from ordinary vCPU execution and the atomic single-step path. Both call `cpu_exec_enter` before executing generated code. The experiment refreshes the TLS pointer there for each active vCPU, including a null slot pointer when indexing is disabled. The ordinary dispatcher continues to load the jump cache directly. Its pre-execution lookup can run before `cpu_exec_enter` during an atomic step. The ARM board sets the executable span during kernel loading. QEMU flushes individual entries in place and frees the allocation when it unrealizes the CPU.

The reference, pointer-only and full-metadata prototypes agreed in both index modes on the invalid indirect target, MPU fault, remote breakpoint and single-step cases. All 122 guest trace rows matched. A separate cold capture and warm replay produced identical guest-keyed profiles in each mode, including 79 firmware-index or 80 hashed-index lookup hits. The pointer-caching design remains experimental.
