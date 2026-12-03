"""Verify that an unrepresentable TB falls back to ordinary lookup in a live guest."""
import argparse
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

from compare import lookup_command, lookup_environment
from fixture import assemble_guest


def count_refills(qemu, elf, stdin_path, force_miss):
    command = lookup_command(qemu, elf)
    script = Path(__file__).with_name("compact_slots.gdb")
    run = "run " + shlex.join(map(str, command[1:])) + " < " + shlex.quote(str(stdin_path))
    gdb = ["gdb", "-nx", "-q", "-batch", "-ex", "set confirm off",
           "-ex", f"set $force_miss={int(force_miss)}", "-ex", "break cpu_exec",
           "-ex", run, "-x", str(script), "--args", str(qemu)]
    environment = lookup_environment("on", {"QEMU_TCG_HELPER_SPECIALIZE": "off"})
    completed = subprocess.run(gdb, env=environment, capture_output=True,
                               text=True, timeout=60)
    output = completed.stdout + completed.stderr
    match = re.search(r"^COLD-REFILLS (\d+)$", output, re.MULTILINE)
    if (completed.returncode or not match or "LOOP-DONE" not in output or
            "exited normally" not in output or "Traceback" in output):
        raise RuntimeError(output)
    return int(match.group(1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path, help="64-bit Linux build with compact firmware slots")
    qemu = parser.parse_args().qemu.resolve(strict=True)
    iterations = (24, 88)
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        stdin_path = directory / "guest-input"
        stdin_path.write_bytes(b"xxx")
        counts = {False: [], True: []}
        for n in iterations:
            elf = directory / f"lookup-{n}.elf"
            assemble_guest(elf, "alternating-2", n)
            for force_miss, observed in counts.items():
                observed.append(count_refills(qemu, elf, stdin_path, force_miss))

    warm, forced = counts[False], counts[True]
    # The repeated guest loop performs two dynamic transfers per iteration.
    expected = 2 * (iterations[1] - iterations[0])
    if warm[1] != warm[0] or forced[1] - forced[0] != expected:
        raise ValueError(f"Unexpected lookup counts: warm {warm}, forced misses {forced}")
    print(f"Warm hash lookups {warm}. Forced hash lookups {forced}.")


if __name__ == "__main__":
    main()
