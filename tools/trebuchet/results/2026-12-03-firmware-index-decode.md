# Base address for compact firmware-index slots

Keeping the TCG code arena as the base for four-byte slots gave the highest throughput in the source comparison. An alternative used the address of the index array itself, which was already in a host register. That removed one host memory operand from successful lookups. It also made some firmware indices unable to represent any of their translated blocks.

## Eight-window ArduCopter replay

The same Cortex-M4 guest replayed 524,288 chronological destinations four times per run. Each QEMU build used its own sealed cache. The three source builds used the same slot width, zero sentinel, guest checks, QEMU options and single occupancy test. The baseline read the arena base from a process-global variable. The second build read an identical copy in the vCPU's jump cache. The third encoded every slot relative to the index allocation and reused its register as the decoder base.

| Comparison | Qualified blocks | Throughput change and paired 95% interval | First attempts |
|---|---:|---:|---:|
| Table-relative vs global arena base | 18 | −2.01% [−2.66%, −1.35%] | −2.08% |
| Per-vCPU vs global arena base | 18 | −1.66% [−2.22%, −1.11%] | −1.58% |
| Table-relative vs per-vCPU | 18 | −0.35% [−1.07%, +0.37%] | −0.50% |

## What caused the slowdown

Source recompilation changed native code outside the decoder. Several controls isolated the instructions at the ordinary and proven-state next-TB lookups. Each used identical branch addresses in both arms and exact output checks in the guest. Qualified estimates below use paired bootstrap intervals over vCPU time.

| Change within a linked executable | Qualified blocks | Throughput change and paired 95% interval | First attempts |
|---|---:|---:|---:|
| Read the global arena base in place of the vCPU copy, same seven-byte ADD | 18 | −0.03% [−0.46%, +0.42%] | −0.21% |
| Compute with the table register using LEA in place of a memory-source ADD, same instruction boundaries | 18 | −0.21% [−0.60%, +0.20%] | −0.25% |
| Use a plain register ADD, putting the four spare bytes in the index load's zero displacement | 18 | +0.31% [−0.37%, +1.03%] | +0.03% |

The first controlled comparison changed only the addressing mode and displacement of two existing ADDs. The two register experiments used the same single-vCPU table allocation for encoding and decoding in both arms. The register and memory versions produced exactly the same TB address. Removing the load showed no reproducible throughput improvement.

An independent four-build crossover reproduced the source-level table regression at −1.60% [−2.48%, −0.48%] in 15 of 16 blocks. Two builds with the same global arena encoding and hot decoder algorithm, compiled in different surrounding source layouts, differed by −1.56% [−2.18%, −0.73%]. This establishes sensitivity to code generation beyond the choice of memory operand. Changing only the cold initialization of the offset origin from the arena to the table gave −0.96% [−1.48%, −0.46%] on the qualified subset and +0.16% [−0.18%, +0.54%] on first attempts. The exact instruction or microarchitectural event responsible for the remaining difference is unresolved.

## Small-firmware fallback

At the first live slot fill, GDB placed the large replay's index 673,042,416 bytes below the start of the TCG arena, within a 32-bit offset. For a 3,080-byte firmware span the allocator put the index on the process heap, 46,912,261,060,304 bytes below the arena. The table-relative store consequently published zero and the next lookup had to take QEMU's ordinary hash path. With the arena encoding, increasing a checked guest loop from 24 to 88 iterations left the ordinary lookup count at 31. With table-relative encoding it rose from 112 to 240, exactly two additional hash lookups for each added iteration.

The experiment retained the arena-relative implementation. The packaged option's separate +1.56% ordered-replay result and mission design are recorded in the [compact-index report](2026-12-03-compact-firmware-index.md).
