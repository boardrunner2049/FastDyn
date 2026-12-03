"""Run the checked MMIO/SRAM guest unmodified and inspect QEMU's resident translations."""
import gdb

gdb.execute("set pagination off")
gdb.execute("set confirm off")
gdb.execute("break do_common_semihosting")
gdb.execute("run")


def read_primary():
    cpu = gdb.parse_and_eval("*(CPUState **) &cpus_queue").dereference()
    tlb = cpu["neg"]["tlb"]
    fast, desc = tlb["f"][1], tlb["d"][1]
    entry_bytes = gdb.lookup_type("CPUTLBEntry").sizeof
    tag_bytes = gdb.lookup_type("uintptr_t").sizeof * 3
    slots = 1 + int(fast["mask"]) // entry_bytes
    tags = gdb.selected_inferior().read_memory(int(fast["table"]), slots * entry_bytes).tobytes()
    occupied = sum(tags[i:i + tag_bytes] != b"\xff" * tag_bytes
                   for i in range(0, len(tags), entry_bytes))
    c = tlb["c"]
    return (int(desc["n_used_entries"]), occupied, int(desc["vindex"]),
            tuple(int(c[name]) for name in ("full_flush_count", "part_flush_count", "elide_flush_count")))


before = read_primary()
gdb.execute("continue")
after = read_primary()
gdb.execute("disable breakpoints")
gdb.execute("continue")
gdb.write(f"TLB occupancy before {before}, after {after}\n")
if after[0] != after[1] or after[2] - before[2] != 4096 or before[3] != after[3]:
    gdb.write("CPUID and SRAM loads did not produce correct main-slot accounting.\n")
    gdb.execute("quit 1")
