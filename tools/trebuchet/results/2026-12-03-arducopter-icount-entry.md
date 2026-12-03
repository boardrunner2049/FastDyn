# ArduCopter's translated TB entry

A 32-bit load of the instruction budget and interrupt request at the start of a translated TB accounted for **3,127 of 21,974 active callback samples (14.23%)** in three full O4 ArduCopter flights. The previous TB stores only the low 16 bits. Two separate 16-bit reads allow the x86 host to forward the previous budget store and preserve the live asynchronous exit request. A single signed comparison covers both exit conditions. Its impact on the full ArduCopter mission is pending.

## Active translated instructions

All flights used the five-waypoint mission, broad memory-call TB chaining, four WHOPR partitions, helper specialization and the immutable sealed-icount cache. Of 9,091 samples in translated code, 9,021 mapped to a unique checksummed public record and a decodable native instruction. The 70 remaining samples are outside that attribution. Counts are samples on the vCPU while a measured callback was running. A sample at a load can also reflect front-end or branch costs.

| Host instruction or operation | Flight 1 | Flight 2 | Flight 3 | Total |
|---|---:|---:|---:|---:|
| First TB instruction, load combined budget/exit word | 994 | 1,060 | 1,073 | 3,127 |
| Load TLB RAM addend | 276 | 269 | 275 | 820 |
| Store guest ARM integer register | 209 | 198 | 221 | 628 |
| Store guest VFP register | 90 | 103 | 100 | 293 |
| Store MMIO permission for this instruction | 66 | 75 | 68 | 209 |
| All host stack-frame memory operands | 1 | 1 | 1 | 3 |

The two common instructions were `mov ebx,[rbp-8]` at TB entry and `mov rdi,[rdi+0x18]` in the software TLB path. The latter was sampled on loads, stores and multi-register guest operations including PUSH. The guest-to-host search rows place the entry before the first guest instruction. For example, many such entries lead into `mov r3,r0` and `push {lr}`. Their samples belong to bookkeeping at TB entry. The cache was SHA-256 `aefb3d0dea8d92f7ff832f426ac2148aebf0da18519d799a308a9863975eaf62`. [Three original O4 profiles](2026-12-03-arducopter-post-memory-profile.md)

## Component measurements

The original three Cortex-M4 guests each executed 9.6 million blocks. A separate SRAM guest executed 96 million blocks. Each summed an independently checked sequence and ran with `icount shift=4`. Each row reports the change in completed blocks per vCPU second against the byte-reproduced release QEMU. The study used 16 counterbalanced blocks per workload, with all four arms measured in every block. All 16 qualified in the single-compare comparison. QEMU continued checking the budget and asynchronous exit on every block.

| Guest loop | One signed compare | One OR and sign test | Two separate branches at translation |
|---|---:|---:|---:|
| 32 short, directly chained arithmetic blocks | **2.061×** [2.058, 2.065] | +96.51% [95.92, 97.10] | 2.064× [2.060, 2.068] |
| 32 directly chained blocks loading and adding a word from guest flash | **2.531×** [2.526, 2.536] | 2.355× [2.352, 2.358] | 2.522× [2.515, 2.528] |
| 32 directly chained blocks loading and adding a word from guest SRAM | **2.521×** [2.512, 2.530] | 2.357× [2.350, 2.363] | 2.527× [2.518, 2.535] |
| 32 guest targets 256 bytes apart, including cross-page exits | **+33.46%** [32.21, 34.72] | +26.50% [25.34, 27.68] | +24.16% [19.79, 28.69] |

The flash guest links its table into the read-only firmware image. The SRAM guest initializes 32 words at `0x20000100` before warmup and reads that table for the timed loop. Its 16 first attempts gave 2.514× [2.506, 2.523]. All 16 blocks qualified under the sibling, run-queue, fault and memory-pressure gates with a quiet preflight. Two earlier SRAM series admitted zero matched four-arm blocks. The first shared the vCPU core with its observer. In the second, sibling traffic or memory pressure exceeded the thresholds. Their unfiltered point estimates were 2.475× and 2.332×.

A same-address native control isolated the cost of overlapping a narrow store with the following wide load. Each of 32 blocks changed just one instruction prefix, converting a 16-bit store to a 32-bit store. The next block still loaded 32 bits from that address. At 256-byte spacing this diagnostic delivered 5.935× [5.800, 6.073] on 13 of 16 eligible blocks, against 5.651× [5.299, 6.026] over all 16 first attempts. The deployable split reads delivered 2.828× [2.813, 2.843] in those 13 blocks. The diagnostic has a single writer and starts with its exit halfword zero. A real vCPU must preserve the concurrent exit request, which requires retaining the 16-bit budget store.

The maintained assembly reproduces all executed instructions and guest target addresses for these four tests. Its wide-stride build explicitly zero-fills the unreachable alignment gaps. The other three builds reproduce the complete original text section. [Cortex-M4 loop source](../experiments/icount_entry/entry_loop.S)

The two-branch column uses the historical predicate emitted directly in TCG. scopt's older offline encoder uses the same two exit tests, grows each published prefix by 16 bytes, and rewrites only eligible records. It previously gained 7.3% on the separate compute benchmark. ArduCopter's O4 policy inherited a sealed-icount-off exclusion. Its measured firmware uses a sealed *icount-enabled* runtime, and its captured public records retain the original combined load. The offline pass is now a separate opt-in for O4-irq. [Public options and historical result](../../scopt/docs/passes.md)

## Correctness and scope

Let `remaining = zero_extend(low) - N`, where `1 <= N <= 512` is the TB's actual number of guest instructions. `remaining` is in [−512,65534]. QEMU's exit writers store 65535 in the upper halfword and the CPU execution loop clears it to zero. Therefore the signed comparison `remaining < zero_extend(high)` exits on every pending request, and otherwise exactly on budget underflow. Only the owning vCPU updates the low half during execution. A request concurrent with the prefix is observed at the high-half load, before the branch. The store continues to write only the low half. Interrupt-suppressed TBs and icount-off entries retain their original code. CPU reset zeroes the whole union before execution. The replay and timer migration state carries its clocks and counters independently of this transient execution word.

On capture and warm replay all four prototypes and the control delivered 24 SysTicks with the identical rolling stacked-PC checksum 1,423,904,572. The Cortex-M4 guest also checked the callee was prevented from executing after MPU XN, precise fault PC and caller LR. The public offline linker independently rewrote 38 entries in the same fixture and preserved the same exception results. Standard scopt bound six constant-Thumb and two live-Thumb lookup calls on the single-compare executable and replayed the guest successfully.

The packaged option emitted byte-for-byte identical entry prefixes to its corresponding timing executable for all 46 eligible records in the interrupt fixture. Four QMP stops per executable interrupted the live SRAM guest and validated its PC, remaining count and partial sum before resuming. The 1 ms and 100 µs SysTick guests and the timer-free guest all completed the reference number of foreground iterations. The original and candidate QEMUs replayed each other’s 1 ms recordings and both completed a live IOThread removal. [Asynchronous stop fixture](../experiments/icount_entry/check_kicks.py) and [timer and replay fixture](../experiments/icount_deadlines/fixture.py).

The historical offline pass rewrote 30,661 of 53,215 training records. It retained 10,871 memory-call chains, 1,864 other direct-call chains, 2,142 lookup rebindings and all 17 native helper inlines. The remaining records comprised 14,889 previously transformed records, 7,385 without enough space, 245 without an applicable icount poll, 30 private or otherwise owned records, and five unsupported prefixes. Comparing the resulting sealed entry bytes to the three existing sample files identifies 500/994, 537/1,060 and 545/1,073 sampled wide loads covered by the offline rewrite. Together those are 1,582/3,127 (50.59%). An independent build from the final source reproduced the same 30,661 edits and sampled coverage. Both the hot cache (SHA-256 prefix `076e5079a95d`) and the sealed firmware cache (`acbe37b7f035`) matched the first build byte for byte.

The full mission comparison was registered on December 3 at 16:14 UTC. It compares the existing broad-memory O4, the historical offline rewrite on the same QEMU and O4 input, and the separate single-compare QEMU using a fresh capture of the same firmware. The single-compare executable completed its first five-waypoint capture and verified all 1,887,191 fallback halfwords. Twelve ordered triples cover every arm order at both sample cadences. The endpoint is fixed-mix completed callbacks per active host second. Both new arms must retain all 14 WHOPR region activations, the helper catalog and nonzero direct-call and lookup-state-reuse passes. The candidates remain opt-in.
