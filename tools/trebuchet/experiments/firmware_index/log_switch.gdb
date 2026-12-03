set pagination off
set confirm off
set print thread-events off
python
import gdb
import json
import os
from pathlib import Path

def register(name):
    return int(gdb.parse_and_eval("$" + name))

def pointed_int(symbol):
    return int(gdb.parse_and_eval("*(int *)&" + symbol))

class AtTarget(gdb.Breakpoint):
    def __init__(self, visit):
        super().__init__("*helper_lookup_tb_ptr", gdb.BP_HARDWARE_BREAKPOINT)
        self.remaining = visit

    def stop(self):
        pc = int(gdb.parse_and_eval("((CPUARMState *)$rdi)->regs[15]"))
        if pc == register("lookup_guest_pc"):
            self.remaining -= 1
            return self.remaining == 0
        return False

def run_to_return():
    vm = gdb.selected_inferior()
    caller = int.from_bytes(vm.read_memory(register("rsp"), 8).tobytes(), "little")
    gdb.Breakpoint("*" + hex(caller), gdb.BP_HARDWARE_BREAKPOINT, temporary=True)
    gdb.execute("continue")
    assert register("rip") == caller
    return caller, register("rax")

reference = AtTarget(7)
gdb.execute("continue")
assert reference.remaining == 0
reference.delete()
vcpu = gdb.selected_thread()
assert vcpu.name.startswith("CPU ") and "TCG" in vcpu.name, vcpu.name
_, warm_entry = run_to_return()
epilogue = int(gdb.parse_and_eval("*(uintptr_t *)&tcg_code_gen_epilogue"))
assert warm_entry and warm_entry != epilogue

before = pointed_int("qemu_loglevel")
watch = gdb.Breakpoint("*(int *)&qemu_loglevel", gdb.BP_WATCHPOINT)
directory = Path(os.environ["FASTDYN_LOG_SWITCH_DIR"])
(directory / "send-command").touch()
gdb.execute("continue")

assert gdb.selected_thread().num != vcpu.num and watch.hit_count == 1
frame = gdb.selected_frame()
frames = []
while frame is not None:
    frames.append(frame.name() or "")
    frame = frame.older()
assert any("qemu_set_log" in name for name in frames), frames
writer_pc = register("rip")
current = pointed_int("qemu_loglevel")
assert current ^ before == 0x20
try:
    gate = pointed_int("scp_lookup_observers")
except gdb.error:
    gate = None
watch.delete()

# The QMP writer stays at the actual mask store. Only the MTTCG vCPU runs.
gdb.execute("set scheduler-locking on")
vcpu.switch()
hit = AtTarget(1)
gdb.execute("continue")
assert hit.remaining == 0
hit.delete()
log_path = directory / "guest.log"
offset = log_path.stat().st_size
caller, destination = run_to_return()
assert destination == warm_entry
with log_path.open("rb") as log:
    log.seek(offset)
    new_log = log.read(4096)
    assert not log.read(1)
receipt = {
    "guest_pc": register("lookup_guest_pc"),
    "vcpu": vcpu.name,
    "warm_host_entry": hex(warm_entry),
    "native_return_address": hex(caller),
    "canonical_before": before,
    "canonical_at_hit": current,
    "writer_frames": frames,
    "writer_pc": hex(writer_pc),
    "observer_word_at_hit": gate,
    "lookup_log": new_log.decode(),
}
(directory / "transition.json").write_text(json.dumps(receipt))
gdb.execute("set scheduler-locking off")
end
continue
