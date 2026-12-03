"""Check live QMP stops at Cortex-M4 TB boundaries and the resumed checksum."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "firmware_index"))
from check_cflags_settings import connect, qmp
from compare import lookup_command, lookup_environment, phase, release_read


ROUNDS = 3_000_000


def assemble(directory):
    obj, elf = directory / "loop.o", directory / "loop.elf"
    subprocess.run(["arm-none-eabi-as", "--defsym", f"rounds={ROUNDS}", "--defsym", "stride=4",
                    "--defsym", "guest_load=1", "--defsym", "guest_sram=1",
                    Path(__file__).with_name("entry_loop.S"), "-o", obj], check=True)
    subprocess.run(["arm-none-eabi-ld", "-Ttext=0x08004000", "-e", "reset", obj, "-o", elf], check=True)
    symbols = subprocess.check_output(["arm-none-eabi-nm", "-n", elf], text=True)
    blocks = {int(index): int(addr, 16) for addr, index in re.findall(r"(?m)^(\w+) [tT] block(\d+)$", symbols)}
    assert len(blocks) == 32
    return elf, blocks


def check_registers(dump, blocks):
    regs = {int(index): int(value, 16) for index, value in re.findall(r"R(\d\d)=([0-9a-fA-F]+)", dump)}
    pc = regs[15]
    which = max((i for i, addr in blocks.items() if addr <= pc), default=-1)
    assert 0 <= which <= 31 and 0 < regs[7] < ROUNDS, dump
    offset = pc - blocks[which]
    assert offset in ((0, 4, 8, 10) if which == 31 else (0, 4, 8)), dump
    # Each block loads and adds its word. The final block debits R7 before branching.
    rounds = ROUNDS - regs[7] - int(which == 31 and offset >= 10)
    expected = rounds * 528 + which * (which + 1) // 2 + ((which + 1) if offset >= 8 else 0)
    assert regs[0] == expected % 2**32, dump
    return {"pc": hex(pc), "remaining_rounds": regs[7], "partial_sum": regs[0]}


def check(qemu, directory, elf, blocks):
    path = directory / "qmp.sock"
    path.unlink(missing_ok=True)
    cmd = lookup_command(qemu, elf) + ["-qmp", f"unix:{path},server=on,wait=off"]
    with subprocess.Popen(cmd, env=lookup_environment("on"), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        try:
            phase(proc, b"TABLE-INIT")
            release_read(proc)
            phase(proc, b"LOOP-READY")
            states = []
            with connect(path, proc) as sock, sock.makefile("rwb", buffering=0) as monitor:
                assert "QMP" in json.loads(monitor.readline())
                # A semihost SYS_READ can own QEMU's I/O lock until the byte arrives.
                release_read(proc)
                qmp(monitor, "qmp_capabilities")
                for _ in range(4):
                    time.sleep(.012)
                    qmp(monitor, "stop")
                    assert qmp(monitor, "query-status")["status"] == "paused"
                    dump = qmp(monitor, "human-monitor-command", **{"command-line": "info registers"})
                    states.append(check_registers(dump, blocks))
                    qmp(monitor, "cont")
                    assert qmp(monitor, "query-status")["running"]
            phase(proc, b"LOOP-DONE")
            release_read(proc)
            assert proc.wait(timeout=5) == 0
            return states
        finally:
            if proc.poll() is None:
                proc.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", nargs="+", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        elf, blocks = assemble(directory)
        for executable in args.qemu:
            print(json.dumps({"qemu": str(executable), "pauses": check(executable.resolve(), directory, elf, blocks)}))


if __name__ == "__main__":
    main()
