"""Check that a warm lookup observes a mapping-only eviction during flag evaluation."""
import argparse
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory

from compare import lookup_command, lookup_environment
from fixture import assemble_guest


def check(qemu, output, at_mask):
    elf = output / "loop.elf"
    assemble_guest(elf, "alternating-2", 20)
    symbols = subprocess.check_output(["arm-none-eabi-nm", elf], text=True)
    guest_pc, = [int(words[0], 16) & ~1 for line in symbols.splitlines()
                 if (words := line.split()) and words[-1] == "target"]
    stdin = output / "stdin"
    stdin.write_bytes(b"xxx")
    command = lookup_command(qemu.resolve(strict=True), elf)
    script = Path(__file__).with_name("slot_eviction.gdb")
    args = ["gdb", "-nx", "-q", "-batch",
            "-ex", f"set $lookup_guest_pc = {guest_pc}",
            "-ex", f"set $stop_at_final_mask = {int(at_mask)}",
            "-ex", "break main",
            "-ex", f"run {shlex.join(map(str, command[1:]))} < {shlex.quote(str(stdin))}",
            "-x", str(script), "--args", str(command[0])]
    run = subprocess.run(args, env=lookup_environment("on"), capture_output=True,
                         text=True, timeout=45)
    if run.returncode or "LOOP-DONE" not in run.stdout + run.stderr or "late slot refill verified" not in run.stdout:
        raise RuntimeError(run.stdout + run.stderr)
    print(f"{qemu.name} observed the evicted target and completed the guest checksum")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path, nargs="+", help="x86-64 FastDyn Cortex-M QEMU with symbols")
    parser.add_argument("--at-cflags-mask", action="store_true",
                        help="evict after the live compilation-flag mask read in mask-enabled builds")
    args = parser.parse_args()
    for binary in args.qemu:
        with TemporaryDirectory() as temp:
            check(binary, Path(temp), args.at_cflags_mask)
