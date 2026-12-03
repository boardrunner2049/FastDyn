set pagination off
python
import gdb

def read_word(name):
    return int(gdb.parse_and_eval(f"*(uintptr_t *)&{name}"))

def signed(value):
    bits = 8 * gdb.lookup_type("uintptr_t").sizeof
    return (value + (1 << (bits-1))) % (1 << bits) - (1 << (bits-1))

# The initial cpu_exec breakpoint precedes the first guest lookup.
bias = read_word("tcg_firmware_slot_bias")
entry = read_word("tcg_firmware_entry_bias")
aliases = read_word("tcg_splitwx_diff")
print("ENTRY-DISPLACEMENT", signed(entry - bias), signed(aliases))
assert bias > 0xffffffff
if int(gdb.parse_and_eval("$force_fallback")):
    # An unrepresentable arena offset must use a real TB pointer in the small cache.
    addr = int(gdb.parse_and_eval("(uintptr_t)&tcg_firmware_slot_bias"))
    gdb.execute(f"set {{uintptr_t}} {addr} = 0")

class Counter(gdb.Breakpoint):
    def __init__(self, symbol):
        super().__init__("*" + symbol)
        self.calls = 0

    def stop(self):
        self.calls += 1
        return False

full = Counter("tb_htable_lookup")
flat_miss = Counter("tb_fw_miss")
end
disable 1
continue
python print("INDEX-COUNTS", full.calls, flat_miss.calls)
