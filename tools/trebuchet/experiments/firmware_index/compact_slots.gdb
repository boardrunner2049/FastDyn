set pagination off
python
import gdb

# The caller stopped at the first cpu_exec, before the guest populated the index.
address = int(gdb.parse_and_eval("(uintptr_t)&tcg_firmware_slot_bias"))
bias = gdb.Value(address).cast(gdb.lookup_type("uintptr_t").pointer()).dereference()
if int(bias) <= 0xffffffff:
    raise ValueError("This test requires a TCG arena above 4 GiB")
if int(gdb.parse_and_eval("$force_miss")):
    gdb.execute(f"set {{uintptr_t}} {address} = 0")

class Refills(gdb.Breakpoint):
    def __init__(self):
        super().__init__("*tb_htable_lookup")
        self.count = 0

    def stop(self):
        self.count += 1
        return False

refills = Refills()
end
disable 1
continue
python print("COLD-REFILLS", refills.count)
