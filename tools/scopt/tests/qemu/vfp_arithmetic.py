#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare native ARM single-precision squares or fused arithmetic and complete FPSCR state."""
import argparse
import hashlib
import itertools
from pathlib import Path
import random
import struct
import subprocess
from tempfile import TemporaryDirectory

from softfloat_callees import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--operation", choices=("square", "fma"), required=True)
    args = parser.parse_args()
    symbols = subprocess.check_output(["nm", "--defined-only", args.candidate], text=True)
    required = "helper_vfp_muls_selected" if args.operation == "square" else "float32_muladd"
    assert any(line.split()[-1] == required for line in symbols.splitlines() if line)
    edge_cases = (0, 0x80000000, 1, 0x80000001, 0x007fffff, 0x00800000, 0x00800001,
                  0x80800000, 0x3f7fffff, 0x3f800000, 0x3f800001, 0xbf800000, 0x40000000,
                  0x7f7fffff, 0xff7fffff, 0x7f800000, 0xff800000, 0x7fc00001, 0x7fa00001,
                  0xffcfffab, 0xffa10123)
    width = 2 if args.operation == "square" else 3
    values = list(itertools.product(edge_cases, repeat=width))
    rng = random.Random(490431)
    values.extend(tuple(rng.getrandbits(32) for _ in range(width)) for _ in range(2048))
    if args.operation == "fma":
        values.append((0xbf800000, 0x3f800001, 0x3f7ffffe))
    modes = [sticky | rounding << 22 | flags << 24 for sticky in (0, 16, 0x9f)
             for rounding in range(4) for flags in range(4)]
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "inputs.bin").write_bytes(b"".join(struct.pack(f"<{width}I", *v) for v in values))
        (root / "modes.bin").write_bytes(struct.pack(f"<{len(modes)}I", *modes))
        kwargs = {"source": Path(__file__).with_suffix(".S"), "required_forms": set(),
                  "assembler_options": ("--defsym", "TEST_FMA=1") if width == 3 else ()}
        control = run(root, args.control.resolve(strict=True), "control", **kwargs)
        candidate = run(root, args.candidate.resolve(strict=True), "candidate", **kwargs)
    count = len(modes) * len(values) * (8 if width == 3 else 6)
    assert control == candidate and len(candidate[1]) == count * 8
    print(f"{count:,} {args.operation} result/FPSCR pairs matched, "
          f"SHA-256 {hashlib.sha256(candidate[1]).hexdigest()}")


if __name__ == "__main__":
    main()
