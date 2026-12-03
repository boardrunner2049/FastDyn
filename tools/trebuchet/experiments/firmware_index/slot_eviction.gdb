set pagination off
set confirm off
set print thread-events off
python
import gdb

def reg(name):
    return int(gdb.parse_and_eval("$" + name))

def returned_to():
    return int(gdb.parse_and_eval("*(uintptr_t *)$rsp"))

class TargetLookup(gdb.Breakpoint):
    def __init__(self):
        super().__init__("*helper_lookup_tb_ptr", gdb.BP_HARDWARE_BREAKPOINT)
        self.visits = 0

    def stop(self):
        pc = int(gdb.parse_and_eval("((CPUARMState *)$rdi)->regs[15]"))
        if pc == reg("lookup_guest_pc"):
            self.visits += 1
            return self.visits >= 7
        return False

class HashLookup(gdb.Breakpoint):
    def __init__(self):
        # GCC may inline the hash routine into the scalar refill.
        try:
            address = gdb.parse_and_eval("(uintptr_t)&arm_fw_refill")
        except gdb.error:
            address = gdb.parse_and_eval("(uintptr_t)&tb_htable_lookup")
        super().__init__("*" + hex(int(address)), gdb.BP_HARDWARE_BREAKPOINT)
        self.visits = 0

    def stop(self):
        self.visits += 1
        return False

def run_to(address):
    bp = gdb.Breakpoint("*" + hex(address), gdb.BP_HARDWARE_BREAKPOINT, temporary=True)
    gdb.execute("continue")
    assert reg("rip") == address

target = TargetLookup()
gdb.execute("continue")
assert target.visits == 7
target.enabled = False
fallback = HashLookup()
run_to(returned_to())
warmed = reg("rax")
assert warmed and fallback.visits == 0

target.enabled = True
gdb.execute("continue")
assert target.visits == 8
target.delete()
caller = returned_to()
cpu = reg("rdi") - int(gdb.parse_and_eval("(uintptr_t)&((ARMCPU *)0)->env"))
if reg("stop_at_final_mask"):
    # Stops after the final mask is consumed. Uses a data watchpoint because
    # the generated helper can inline all live cflags operations.
    mask = gdb.Breakpoint("*(uint32_t *)&tcg_supercache_lookup_cflags_mask",
                          gdb.BP_WATCHPOINT, wp_class=gdb.WP_READ)
    gdb.execute("continue")
    assert mask.hit_count == 1
    mask.delete()
else:
    run_to(int(gdb.parse_and_eval("(uintptr_t)&curr_cflags")))
    assert reg("rdi") == cpu
assert int(gdb.parse_and_eval(f"((CPUState *){cpu})->breakpoints.tqh_first")) == 0
flush = int(gdb.parse_and_eval("(uintptr_t)&tcg_flush_jmp_cache"))
gdb.execute("set scheduler-locking on")
gdb.execute(f"call ((void (*)(void *)){flush})((void *){cpu})", to_string=True)
run_to(caller)
assert fallback.visits == 1 and reg("rax") == warmed
fallback.delete()
gdb.execute("set scheduler-locking off")
print("late slot refill verified")
end
continue
