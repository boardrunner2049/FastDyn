"""Compare the QEMU primary software-TLB occupancy count to its live tags."""
import gdb

gdb.execute("set pagination off")
gdb.execute("set confirm off")
gdb.execute("break do_common_semihosting")
gdb.execute("run")

# The semihosting breakpoint runs in the vCPU thread outside the soft-MMU lock.
inferior = gdb.selected_inferior()
cpu_address = int(gdb.parse_and_eval("*(unsigned long *)&cpus_queue"))
cpu_type = gdb.lookup_type("CPUState").pointer()
cpu = gdb.Value(cpu_address).cast(cpu_type).dereference()
mmu_index = 7
page_bits = int(gdb.parse_and_eval("target_page.bits"))
entry_size = gdb.lookup_type("CPUTLBEntry").sizeof
page_size = 1 << page_bits
first_page = 0x20403000
fast = cpu["neg"]["tlb"]["f"][mmu_index]
slots = 1 + int(fast["mask"]) // entry_size
other_page = first_page + slots * page_size
assert page_bits == 10 and other_page < 0x22000000


def check(label):
    # Fetch anew after each QEMU call. A previously evaluated GDB Value can cache bytes.
    tlb = gdb.Value(cpu_address).cast(cpu_type).dereference()["neg"]["tlb"]
    table = tlb["f"][mmu_index]["table"]
    tags = inferior.read_memory(int(table), slots * entry_size).tobytes()
    tag_width = 3 * gdb.lookup_type("uintptr_t").sizeof
    occupied = sum(tags[i:i + tag_width] != b"\xff" * tag_width
                   for i in range(0, len(tags), entry_size))
    recorded = int(tlb["d"][mmu_index]["n_used_entries"])
    if recorded != occupied:
        gdb.write(f"{label}: counted {recorded}, scanned {occupied} primary entries\n")
        gdb.execute("quit 1")


def install(addr, permissions=7):
    fn = "(void (*)(void *, unsigned long, unsigned long, int, int, unsigned long))tlb_set_page"
    gdb.execute(f"call ({fn})((void *){cpu_address},{addr},{addr},{permissions},{mmu_index},{page_size})")
    check("install or replace a page")


def invalidate(addr):
    fn = "(void (*)(void *, unsigned long, unsigned short))tlb_flush_page_by_mmuidx"
    gdb.execute(f"call ({fn})((void *){cpu_address},{addr},{1 << mmu_index})")
    check("invalidate a primary or victim page")


check("initial empty mode")
install(first_page)
install(other_page)
install(first_page)
install(other_page)
install(first_page)
install(first_page)
invalidate(other_page)
invalidate(first_page)
install(first_page)
install(other_page)
invalidate(other_page)
index = (first_page >> page_bits) & (slots - 1)
victim = "(int (*)(void *, unsigned long, unsigned long, int, unsigned long))victim_tlb_hit"
hit = gdb.parse_and_eval(f"({victim})((void *){cpu_address},{mmu_index},{index},0,{first_page})")
assert int(hit) & 1
check("promote a victim into an empty primary slot")
install(first_page, 0)
install(first_page, 0)
install(first_page)
gdb.write("Primary software-TLB occupancy agrees with the live tag scan.\n")
