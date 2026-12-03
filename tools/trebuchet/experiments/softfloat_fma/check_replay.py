"""Check cold FMA helper binding and sealed-cache compatibility in one FastDyn ELF."""
import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from differential import HERE, qemu_args, qemu_environment


def resolver_branch(qemu):
    disasm = subprocess.check_output(
        ["objdump", "-d", "--disassemble=resolve_arm_muladd", qemu], text=True)
    start = re.search(r"([0-9a-f]+) <resolve_arm_muladd>:", disasm)
    test = re.search(r"testb\s+\$0x40,0xd\(%rax\)\s*\n\s*([0-9a-f]+):"
                     r"\s+74 [0-9a-f]{2}\s+je\s+([0-9a-f]+)", disasm)
    if not start or not test or not re.search(
            rf"^\s*{test[2]}:.*<float32_muladd_unflagged_generic>", disasm, re.MULTILINE):
        raise ValueError("inspect this compiler's resolver before forcing its generic choice")
    return int(test[1], 16) - int(start[1], 16)


def exercise(qemu, folder, guest, offset, producer, choice, restore):
    cache = folder / f"{producer}.sc"
    args = qemu_args(qemu, guest)[1:]
    i = args.index("-accel") + 1
    args[i] += f",supercache={cache}"
    env = qemu_environment()
    if restore:
        env.update(QEMU_SC_SEALED="icount", QEMU_SC_IMMUTABLE_FIRMWARE="1")
    else:
        env.update(QEMU_SCOPT_SEALED_RANGES="8004008-800400a",
                   QEMU_SCOPT_SEALED_TRACE=str(folder / f"{producer}.trace"))
    force = "set $eflags = $eflags | 0x40" if choice == "generic" else ""
    commands = f"""set pagination off
set confirm off
set disable-randomization on
set $resolved=0
set $native=0
set $generic=0
break *resolve_arm_muladd+{offset}
commands
silent
set $resolved=$resolved+1
{force}
continue
end
"""
    for symbol, counter in (("fma", "native"), ("generic", "generic")):
        commands += f"""break *float32_muladd_unflagged_{symbol}
commands
silent
set ${counter}=${counter}+1
continue
end
"""
    commands += f"run {shlex.join(list(map(str, args)))} < {shlex.quote(str(folder / 'input'))}\n"
    commands += 'printf "COUNTS %u %u %u\\n", $resolved, $native, $generic\n'
    script = folder / "binding.gdb"
    script.write_text(commands)
    result = subprocess.run(["gdb", "-nx", "-batch", "-x", script, qemu], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45, check=True)
    log = result.stdout
    match = re.search(rb"COUNTS (\d+) (\d+) (\d+)", log)
    if not match or int(match[1]) == 0:
        raise RuntimeError(f"resolver did not run: {log[-500:]!r}")
    hits = (int(match[2]), int(match[3]))
    if restore and producer != choice:
        if hits != (0, 0) or b"runtime signature" not in log or b"LOOP-DONE" in log:
            raise RuntimeError(f"sealed cache admitted a different binding: {hits}")
    elif hits != ((96, 0) if choice == "native" else (0, 96)) or b"LOOP-DONE" not in log:
        raise RuntimeError(f"unexpected live helper: {hits}. This check requires an FMA-capable host")
    return {"producer": producer, "live_binding": choice, "restore": restore,
            "native_hits": hits[0], "generic_hits": hits[1], "guest_completed": b"LOOP-DONE" in log}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    qemu = parser.parse_args().qemu.resolve()
    offset = resolver_branch(qemu)
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        (folder / "input").write_bytes(b"xxx")
        subprocess.run(["arm-none-eabi-as", "--defsym", "iterations=2", "--defsym", "warmup=1",
                        HERE / "loop.S", "-o", "guest.o"], cwd=folder, check=True)
        guest = folder / "guest.elf"
        subprocess.run(["arm-none-eabi-ld", "-Ttext=0x08004000", "-e", "reset", "guest.o", "-o", guest],
                       cwd=folder, check=True)
        for producer in ("native", "generic"):
            for choice, restore in ((producer, False), (producer, True),
                                    ("generic" if producer == "native" else "native", True)):
                print(json.dumps(exercise(qemu, folder, guest, offset, producer, choice, restore)))


if __name__ == "__main__":
    main()
