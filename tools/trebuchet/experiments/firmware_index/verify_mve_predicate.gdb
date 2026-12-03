set confirm off
break *helper_lookup_tb_ptr
continue
set $env = (CPUARMState *)$rdi
set $cpu = (struct ArchCPU *)((char *)$env - (unsigned long)&((struct ArchCPU *)0)->env)
python
import itertools
import json
import os
import gdb

fields = ("$cpu->isar.id_pfr1", "$cpu->isar.mvfr1", "$env->v7m.vpr", "$env->v7m.ltpsize")
initial_fields = [int(gdb.parse_and_eval(field)) for field in fields]

def write_fields(values):
    for field, value in zip(fields, values):
        gdb.execute(f"set variable {field} = {value}", to_string=True)

def key():
    call = "((TCGTBCPUState (*)(CPUState *))&arm_get_tb_cpu_state)((CPUState *)$cpu)"
    result = gdb.parse_and_eval(call)
    return [int(result[name]) for name in ("pc", "flags", "cflags", "cs_base")]

original = key()
rows = []
try:
    for profile, mve, vpr, ltpsize in itertools.product(
            (0, 1, 15), (0, 1, 2, 15), (0, 1, 0xffffffff), (0, 3, 4, 5, 0xffffffff)):
        write_fields(((initial_fields[0] & ~0xf00) | (profile << 8),
                      (initial_fields[1] & ~0xf00) | (mve << 8), vpr, ltpsize))
        live = key()
        expected = not (profile and mve) and vpr == 0 and ltpsize >= 4
        assert bool(live[3] & (1 << 5)) == expected, (profile, mve, vpr, ltpsize, live)
        rows.append(live)
finally:
    write_fields(initial_fields)
assert key() == original
with open(os.environ["PREDICATE_RESULT"], "w") as output:
    json.dump([initial_fields, original, rows], output)
end
disable breakpoints
continue
