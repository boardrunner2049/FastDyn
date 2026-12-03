# Keeping the live ARM lookup key in registers

On the sealed Cortex-M4 replay of ArduCopter lookup destinations, the packaged scalar hit path improved throughput by **2.42%** over the full lookup release (paired 95% interval **+1.15% to +3.70%**). Adding the same option to the packaged per-vCPU compilation-flag optimization improved throughput by **3.35%** (**+2.20% to +4.53%**) over that stronger baseline. Each comparison completed 16 qualifying matched blocks. These measurements cover the lookup component. Five-waypoint per-task throughput for this option remains unmeasured. [All timing attempts](2026-12-03-scalar-firmware-index-hit-blocks.csv)

## Work removed on a real warm hit

ID 16 removed a second copy of the 24-byte TB lookup key. The first key still had its address taken by breakpoint and lookup routines. The release zeroed its stack storage, wrote the completed fields, reloaded them for the comparisons, and checked a stack canary. GCC now keeps those fields in registers on an ordinary indexed hit. Out-of-line code builds a full key for firmware-index refill, the ordinary hash path and breakpoint handling. [By-reference experiment](2026-12-03-lookup-key-copy.md)

A hardware breakpoint stopped at the eighth generic lookup for guest PC `0x08004800`. Host single-step continued through any calls to the original generated-code return address. All four builds returned the same translated entry `0x7ffff4c00380` in this address-stable fixture. Counts include the entire native helper.

| Executed work | Full lookup | Scalar | Per-vCPU flags | Per-vCPU flags + scalar |
|---|---:|---:|---:|---:|
| Host instructions | 124 | 111 | 110 | 88 |
| Explicit memory read operands | 36 | 30 | 34 | 28 |
| Explicit memory write operands | 8 | 1 | 9 | 1 |
| Explicit references through RSP | 11 | 0 | 12 | 0 |
| Canary accesses through thread-local storage | 2 | 0 | 2 | 0 |
| Register saves / restores | 5 / 5 | 6 / 6 | 5 / 5 | 3 / 3 |
| Native calls | 1 | 1 | 0 | 0 |

The remaining explicit write sets `can_do_io`. In the full baseline, one extra register save and restore helps preserve the scalar state across `curr_cflags`. The per-vCPU flags variant avoids that call and saves two fewer registers with the scalar option. Both builds retained GCC’s `-fstack-protector-strong`, `-ftrivial-auto-var-init=zero` and `-fzero-call-used-regs=used-gpr`. GCC no longer emitted a canary for a warm helper that had no address-taken local object.

## Timing and placement

| Baseline and executable comparison | Change in guest operations per vCPU second | Paired 95% interval | Eligible / attempted pairs |
|---|---:|---:|---:|
| Full lookup, prototype source | +2.29% | +1.22% to +3.37% | 16 / 20 |
| Full lookup, common entry, control body first | +3.96% | +3.41% to +4.52% | 16 / 20 |
| Full lookup, common entry, scalar body first | +4.58% | +3.37% to +5.81% | 16 / 18 |
| Full lookup, final package | **+2.42%** | **+1.15% to +3.70%** | 16 / 21 |
| Per-vCPU flags, prototype source | +3.19% | +2.33% to +4.05% | 16 / 20 |
| Per-vCPU flags, common entry, control body first | +3.46% | +2.88% to +4.04% | 16 / 19 |
| Per-vCPU flags, common entry, scalar body first | +3.18% | +2.62% to +3.74% | 16 / 20 |
| Per-vCPU flags, final package | **+3.35%** | **+2.20% to +4.53%** | 16 / 19 |

Each common-entry pair shared one executable image. Only the relative displacement leading to the selected helper body differed between variants. Reversing the bodies changed their addresses. Fresh, independently sealed caches passed the same guest checks for both body orders. The repeated positive effect supports a contribution from the code change across placements. The size depends on the executable layout.

The guest replayed eight 65,536-target windows taken from the ArduCopter mission. It warmed the sequence, then traversed all 524,288 destinations **four times** in the timed interval. The primary endpoint used the vCPU thread’s scheduled time. On the final package, the mean time saved per recorded destination was 0.51 ns on the full release and 0.69 ns with per-vCPU flags. The first scratch registration described the total lookup count incorrectly. The executable’s `movs r3, #4`, its 2,097,152-byte input and the guest’s stack and input checks establish 2,097,152 recorded destinations traversed, plus sweep bookkeeping. All throughput ratios use measured durations and fixed guest work. The sealed guest ELF SHA-256 was `290fc0228ff08f5999e351ca6dbc7910f6231c895a3b290cc0a84ea5c48f4a7e`.

The emulator ran on logical CPU 17 and the controller on CPU 3. The 16 randomized blocks reversed each adjacent pair’s order. Each arm required zero major vCPU faults, runnable wait at most 5% of wall time, memory-pressure stall at most 1% and sibling CPU 1 busy at most 20%. Within-pair sibling utilization could differ by at most five percentage points. The first qualifying attempt per original block entered the equal-weight log-paired Student interval. All attempts, including rejected ones, are in the CSV. The source cache digests matched after timing.

## Enablement and correctness

Apply the patch after the ordered ARM firmware-slot-prefetch patch and enable `--enable-tcg-arm-scalar-fw-hit`. QEMU configure requires `--enable-tcg-arm-fw-slot-prefetch` for this option. The option works with the ordinary live cflags calculation and with the per-vCPU flags package. Its default is off. Building the patch with the option off reproduced the complete full-lookup ELF and the shipped per-vCPU flags ELF byte-for-byte. [QEMU source patch](../../scopt/patches/qemu-arm-scalar-fw-hit.patch)

| Build | Disabled ELF SHA-256 | Enabled ELF SHA-256 |
|---|---|---|
| Full lookup | `9b66f77a14a44009a68b06f420abc69313f6125cfd7ef2b2b844ea14e5b66464` | `47b242a529618860f04161f8ef689cc3750c87e1552aff4dd47515021c7fa60e` |
| Shipped per-vCPU flags | `3b4cbbe32ff1dcf5acff3250fd3ad591f48bb57303a437078f8853faf5b47f7d` | `7e7bc462b6b7c6d2c9776991481f9c740ebf7db59da9cfa5f14a8810708f465f` |

The source prefetches the slot address, finishes the live ARM translation key, applies the read barrier, then loads the slot once and checks the TB’s cs_base, flags and atomic cflags. A debugger regression cleared the warmed index **after** a hardware read watchpoint observed the final compilation-flag mask. Each of the four packaged binaries performed exactly one refill and returned the original TB. This exercises the ordering guarantee even when the cflags computation inlines completely. [Eviction regression](../experiments/firmware_index/check_slot_eviction.py)

All 180 perturbed keys and the restored key matched on Cortex-M4 and Cortex-M55. The packaged binaries matched all 68 guest/TB observations for startup flags, live logging and one-instruction switches, and debugger stepping. A separate fixture matched 108 SysTick interrupts, a stacked-PC checksum of `0x5d7cc1be`, the write watchpoint at `0x08004404`, MPU and MMIO behavior, and 3,195 guest register-trace rows. On the two-target lookup guest, the standalone prototype also matched ordered dispatch/trace rows for ordinary, ranges and sealed icount replay. There were 115 rows with the firmware index enabled and 114 with it disabled. The corresponding profile-capable modes matched 28 edges and 79 or 80 successful lookups respectively.


## Generated-code calling convention

A follow-up single-stepped from the eighth hit through entry to the next generic lookup. The combined packaged helper executed 88 instructions. The following generated leg executed 30, beginning with `jmp rax` and ending with `mov rdi,rbp` followed by the pooled indirect `call`. The full observed period was 118 native instructions. RBP held the CPU environment on both sides. The stack pointer was 8 modulo 16 at C entry and 0 modulo 16 after returning to TCG.

A shared dispatcher retaining this lookup payload still needs a transfer to the shared code and a jump to the chosen TB. Replacing the existing argument move, call, return and destination jump could remove at most two instructions on this leg. Passing the original translated call-site PC explicitly would consume one of those two. Reusing TCG scratch registers could also remove at most the three push/pop pairs observed in the helper. That requires a separate register convention, correct cold-path C stack alignment and a defined way to return the original native source site to profiling. Instruction counts alone do not establish a speedup. The QEMU ELF advertises CET indirect-branch tracking and shadow-stack support. Rewriting a C return slot to branch to a translated destination would violate this host ABI.

The memory-key experiment kept an ordinary call to the selected helper, the live-flags experiment changed a call internal to the helper, and folding helper trampolines changed pooled targets. None removed this outer call boundary. The existing generated exit already omits the lookup when `CF_NO_GOTO_PTR` applies, and runs plugin cleanup before entering the normal lookup. A future custom dispatcher would also have to preserve misses to the TCG epilogue, live-key validation, partial-TB exception restoration, the original profiling edge, and capture metadata for both the call and indirect jump. The audit stopped before implementation or timing. [Prior helper-boundary control](2026-12-03-lookup-live-cflags.md) [Memory-key experiment](2026-12-02-memory-lookup-specialization.md)
