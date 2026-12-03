"""Assemble checked Cortex-M4 lookup guests for the firmware-index experiments."""
import argparse
from pathlib import Path
import subprocess
import tempfile


# The two-target guest alternates between adjacent Thumb entry points in a register.
# Table guests load a target from memory and check its index in the callee.
LAYOUTS = {
    "alternating-2": None,
    "table-16x32": (16, 32),
    "table-128x64": (128, 64),
    "table-128x1024": (128, 1024),
}


def assemble_guest(output, layout, iterations=None, *, mov_pc=False):
    table = LAYOUTS[layout]
    if iterations is None:
        iterations = 4_000_000 if table else 8_000_000
    if not 1 <= iterations <= 0x7fffffff:
        raise ValueError("iterations must be between 1 and 2147483647")
    definitions = ["--defsym", f"iter={iterations}"]
    if mov_pc:
        definitions.extend(["--defsym", "lookup_mov_pc=1"])
    if table:
        targets, stride = table
        definitions.extend(["--defsym", f"table_targets={targets}", "--defsym", f"table_stride={stride}"])
    with tempfile.TemporaryDirectory() as tmp:
        obj = Path(tmp) / "lookup.o"
        subprocess.run(["arm-none-eabi-as", *definitions, Path(__file__).with_name("lookup_loop.S"),
                        "-o", obj], check=True)
        subprocess.run(["arm-none-eabi-ld", "-Ttext=0x08004000", "-e", "reset", obj, "-o", output],
                       check=True)
    return iterations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--layout", required=True, choices=LAYOUTS)
    parser.add_argument("--iterations", type=int)
    parser.add_argument("--mov-pc", action="store_true",
                        help="use MOV to PC for indirect transfers to exercise Cortex-M55 generic TB lookup")
    args = parser.parse_args()
    try:
        assemble_guest(args.output, args.layout, args.iterations, mov_pc=args.mov_pc)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
