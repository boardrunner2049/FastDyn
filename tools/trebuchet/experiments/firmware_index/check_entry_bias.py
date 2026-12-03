"""Check flat-index and hashed fallback behavior in a live Cortex-M4 guest."""
import argparse
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from compare import lookup_command, lookup_environment
from fixture import assemble_guest


def lookup_counts(qemu, image, stdin, split_wx, force_fallback):
    command = lookup_command(qemu, image)
    command[command.index("-accel") + 1] += f",split-wx={split_wx}"
    run = f"run {shlex.join(map(str, command[1:]))} < {shlex.quote(str(stdin))}"
    script = Path(__file__).with_name("entry_bias.gdb")
    args = ["gdb", "-nx", "-q", "-batch", "-ex", "set confirm off",
            "-ex", f"set $force_fallback={int(force_fallback)}",
            "-ex", "break cpu_exec", "-ex", run, "-x", script, "--args", qemu]
    env = lookup_environment("on", {"QEMU_TCG_HELPER_SPECIALIZE": "off"})
    result = subprocess.run(args, capture_output=True, text=True, env=env, timeout=60)
    log = result.stdout + result.stderr
    counts = re.search(r"^INDEX-COUNTS (\d+) (\d+)$", log, re.MULTILINE)
    layout = re.search(r"^ENTRY-DISPLACEMENT (-?\d+) (-?\d+)$", log, re.MULTILINE)
    if (result.returncode or not counts or not layout or "exited normally" not in log
            or "LOOP-DONE" not in log or "Traceback" in log):
        raise RuntimeError(log)
    displacement, aliases = map(int, layout.groups())
    if bool(aliases) != (split_wx == "on") or displacement - aliases <= 0:
        raise ValueError(f"Unexpected executable mapping {layout.groups()} for split-wx={split_wx}")
    return tuple(map(int, counts.groups()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path,
                        help="symbolized 64-bit Linux FastDyn QEMU built with compact "
                             "firmware index and firmware entry bias enabled")
    qemu = parser.parse_args().qemu.resolve(strict=True)
    iterations = (24, 88)
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        stdin = directory / "stdin"
        stdin.write_bytes(b"xxx")
        images = [directory / f"loop-{n}.elf" for n in iterations]
        for image, n in zip(images, iterations):
            assemble_guest(image, "alternating-2", n)
        for split_wx in ("off", "on"):
            for forced in (False, True):
                small, large = (lookup_counts(qemu, image, stdin, split_wx, forced)
                                for image in images)
                # The guest performs two dynamic transfers per additional iteration.
                expected = 2 * (iterations[1] - iterations[0]) if forced else 0
                if large[0] != small[0] or large[1] - small[1] != expected:
                    raise ValueError(f"Unexpected QHT/flat-miss counts {small}, {large}")
                print(f"split-wx={split_wx} forced={forced}: {small} and {large} "
                      "full lookups/flat misses")


if __name__ == "__main__":
    main()
