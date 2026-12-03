# QEMU software-TLB primary occupancy

In the full O4 ArduCopter mission, the historical runtime reported a 64-bit unsigned occupancy equivalent to −1,949 at the first observation and −2,553 at the last, in a table containing only 256 primary slots. The full, partial and elided flush totals stayed constant over those observations. QEMU's adaptive sizing logic reads the occupancy statistic when it flushes an MMU mode. The absence of a flush meant it did not resize during this window. [Mission evidence and separate capacity measurement](2026-12-03-software-tlb-capacity.md)

An independent Cortex-M4 guest reproduces the underflow with ordinary instructions alone. It alternates 4,096 checked reads from RAM at `0x2040ec00` and the read-only ARM CPUID register at `0xe000ed00`. The two guest pages map to one TLB slot. The maintained guest began with two occupied primary slots. After the loop it still had two, while QEMU reported unsigned `18446744073709547522` (−4,094). The corrected runtime reported two at both boundaries. Both recorded exactly 4,096 new victim insertions, unchanged flush totals and a valid guest result. A version using a semihosting input handshake occupied one additional page and reproduced the same drift. [Guest assembly](../../scopt/tests/qemu/softtlb_cpuid.S) · [Passive boundary check](../../scopt/tests/qemu/softtlb_cpuid_gdb.py)

The RAM page can return from the victim array normally. The device page carries a QEMU MMIO flag, so its read uses the slow path on reentry. That refill invalidates its former victim copy. Decrementing primary occupancy for the victim removal accounts for one lost count per iteration in this guest. The ArduCopter observations established that its counter wrapped; they did not trace every access responsible.

A small Cortex-M4 test entered the real vCPU at its first semihosting boundary and used QEMU's native TLB install, invalidation and victim lookup routines on ordinary RAM pages. At each step it inspected every primary entry's read, write and execute tags, and compared that occupancy with `n_used_entries`. Two distinct pages A and B mapped to the same primary slot. The historical runtime diverged from the primary scan in 11 of 16 observations. The separate corrected runtime agreed on all 16. The number of resident victims and the victim-insertion counter agreed across the two builds at every step.

| Operation | Valid primary slots | Original reported occupancy (signed view) | Corrected |
|---|---:|---:|---:|
| Initial | 0 | 0 | 0 |
| Set A | 1 | 1 | 1 |
| Set B with same slot | 1 | 1 | 1 |
| Refill A from former victim | 1 | 0 | 1 |
| Refill B from former victim | 1 | -1 | 1 |
| Refill A again | 1 | -2 | 1 |
| Overwrite resident A | 1 | -1 | 1 |
| Overwrite resident A twice | 1 | 0 | 1 |
| Overwrite resident A three times | 1 | 1 | 1 |
| Invalidate victim B | 1 | 0 | 1 |
| Invalidate primary A | 0 | -1 | 0 |
| Primary flushed while A remains in victim | 0 | -1 | 0 |
| Promote A from victim into empty main | 1 | -1 | 1 |
| Replace an occupied slot with no access permission | 0 | 0 | 0 |
| Replace an empty slot with no access permission | 0 | 1 | 0 |
| Restore ordinary page permission | 1 | 2 | 1 |

The adaptive utilization rate divides by the number of primary slots, and replacing a primary entry with a different valid translation keeps that number occupied even when it populates an empty victim slot. Clearing an entry in the victim array used to decrement primary occupancy even though its insertion into that array had already been accounted for. Reinstalling an occupied primary entry incremented the statistic, and promoting a victim into an empty main slot missed the increment. The correction updates occupancy when the primary slot changes between empty and occupied, including a replacement with no access permissions. It leaves victim-only removal outside the primary count. [Separate QEMU correction](../../scopt/patches/qemu-softtlb-occupancy.patch)

The baseline release was `5829863d`; the separate corrected runtime was `64313597194e7a7f0170476c54f987c20b6950d92e0b909e6a114392e57bac8d`. A maintained GDB test uses QEMU's DWARF types to calculate the CPU and TLB layout, then scans the actual tags at every step. Run GDB with `-nx -batch -x tools/scopt/tests/qemu/softtlb_occupancy_gdb.py --args` and the ordinary non-sealed Cortex-M4 semihosting command for the checked `alternating-2` guest. Use a debug-enabled x86-64 ARM-system QEMU with the correction to require agreement. [Regression test](../../scopt/tests/qemu/softtlb_occupancy_gdb.py) · [Guest builder](../experiments/firmware_index/fixture.py)

The full-O4 capacity trial measures only the initial-size change. The occupancy correction has received a functional test; its effect on mission throughput remains unmeasured.
