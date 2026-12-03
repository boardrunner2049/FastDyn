#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare six caller-bound Cortex-M4 single-precision operations and their FPSCR bits."""
import argparse
import hashlib
import json
from pathlib import Path
import random
import struct
import subprocess
from tempfile import TemporaryDirectory

from multi_bl import setup_guest


FORMS = {
    "vfp_divs_a0_i32_3f800000", "vfp_subs_a0_i32_3f800000", "vfp_muls_a1_i32_3f000000",
    "vfp_cmpes_a1_i32_0", "vfp_cmpes_a1_i32_3f800000", "vfp_cmps_a1_i32_0",
}


def run(root, qemu, label, *, source=Path(__file__).with_suffix(".S"), required_forms=FORMS,
        assembler_options=()):
    guest, _, command, env = setup_guest(root, source, qemu,
                                         assembler_options=("-I", root, *assembler_options))
    env = {k: v for k, v in env.items() if not k.startswith(("QEMU_SC", "QEMU_TCG_HELPER"))}
    stats = root / f"{label}.json"
    args = command(root / "unused.sc")
    args[-1] = args[-1].partition(",supercache=")[0]
    env.update(QEMU_TCG_HELPER_SPECIALIZE="on", QEMU_TCG_HELPER_SPECIALIZE_STATS=str(stats))
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            check=True, timeout=40)
    if required_forms:
        active = {row["symbol"] for row in json.loads(stats.read_bytes())["variants"] if row["emitted"]}
        assert {"scopt_spec_helper_" + form for form in required_forms} <= active, active
    start, end = b"Current CPU type: cortex-m4-arm-cpu\n", b"FPA-END\n"
    assert result.stdout.startswith(start) and result.stdout.endswith(end), result.stdout[-160:]
    return hashlib.sha256(guest.read_bytes()).hexdigest(), result.stdout[len(start):-len(end)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    args = parser.parse_args()
    operands = [0, 0x80000000, 1, 0x80000001, 0x007fffff, 0x807fffff, 0x00800000, 0x80800000,
                0x3f800000, 0xbf800000, 0x40000000, 0x7f7fffff, 0xff7fffff, 0x7f800000,
                0xff800000, 0x7fc00001, 0x7fa00001, 0xffcfffab, 0xffa10123, 0x3f7fffff, 0x3f800001]
    rng = random.Random(404233)
    operands.extend(rng.getrandbits(32) for _ in range(2048))
    modes = [sticky | rounding << 22 | policy << 24 for sticky in (0, 16, 0x9f)
             for rounding in range(4) for policy in range(4)]
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for name, values in (("inputs", operands), ("modes", modes)):
            (root / f"{name}.bin").write_bytes(struct.pack(f"<{len(values)}I", *values))
        before = run(root, args.control.resolve(strict=True), "control")
        after = run(root, args.candidate.resolve(strict=True), "candidate")
    expected = len(operands) * len(modes) * len(FORMS)
    assert len(before[1]) == expected * 8 and before == after
    print(f"{expected:,} result/FPSCR pairs matched across {len(modes)} modes and six native forms.")
    print(f"Guest SHA-256 {before[0]}")
    print(f"Result SHA-256 {hashlib.sha256(before[1]).hexdigest()}")


if __name__ == "__main__":
    main()
