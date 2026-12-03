#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check ordinary Cortex-M4F exception and function returns against the offline model."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

from prove import Guest, run

TOOLS = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(TOOLS / "scopt" / "tests" / "qemu"))
from multi_bl import setup_guest

FIELDS = (
    "done thread_sp_before handler_sp_before exc_return fpccr_before fpcar "
    "stacked_pc_before stacked_xpsr stacked_lr_before fp_slot_before fpscr_slot_before "
    "fpccr_after handler_sp_after scalar_lr handler_s1 handler_fpscr "
    "saved_s0 saved_s1 saved_fpscr stacked_pc_after stacked_lr_after thread_sp_after "
    "thread_s0 thread_s1 thread_fpscr thread_control ipsr fpccr_after_first"
).split()


def check(root, qemu):
    elf, syms, command, _ = setup_guest(root, Path(__file__).with_suffix(".S"), qemu)
    guest = Guest(elf)
    proof = {mode: run(guest, syms["scalar_before_spill"], m4_fp=mode)
             for mode in ("clear-entry", "unknown-entry")}
    assert all(row["status"] == "proved" for row in proof.values()), proof
    original = run(guest, syms["scalar_before_spill"])
    assert original["reason"] == "VFP context may write memory", original
    env = {k: v for k, v in os.environ.items() if not k.startswith("QEMU_")}
    # No debugger, plugin, CPU-state writes, or seeded translation cache.
    p = subprocess.run(command(root / "guest.sc"), cwd=root, env=env, capture_output=True, timeout=20)
    if p.returncode:
        raise RuntimeError((p.stdout + p.stderr).decode(errors="replace"))
    data = (root / "lazy-frames.bin").read_bytes()
    assert len(data) == 256
    rows = [dict(zip(FIELDS, struct.unpack_from(f"<{len(FIELDS)}I", data, offset), strict=True))
            for offset in (0, 128)]
    for row, extended, continuation in zip(rows, (False, True), ("after_cold", "after_lazy"), strict=True):
        assert row["done"] == 1 and row["ipsr"] == 15
        assert row["thread_control"] & 4 == (4 if extended else 0)
        assert row["exc_return"] == (0xffffffe9 if extended else 0xfffffff9)
        assert row["thread_sp_before"] == row["thread_sp_after"] == 0x20002000
        assert row["handler_sp_before"] == row["handler_sp_after"] == 0x20002000 - (0x68 if extended else 0x20)
        assert row["stacked_pc_before"] == row["stacked_pc_after"] == syms["thread_resume"]
        assert row["stacked_lr_before"] == row["stacked_lr_after"] == syms[continuation] | 1
        assert row["stacked_xpsr"] & 0x010001ff == 0x01000000
        assert row["scalar_lr"] == syms["after_scalar"] | 1
        assert row["fpccr_before"] & 0xc0000001 == (0xc0000001 if extended else 0xc0000000)
        assert row["fpccr_after_first"] == row["fpccr_after"] == row["fpccr_before"] & ~1
        assert row["handler_s1"] == 0x41100000 and row["handler_fpscr"] == 0
    cold, lazy = rows
    assert cold["fpcar"] == 0
    assert lazy["fpcar"] == lazy["handler_sp_before"] + 0x20
    assert lazy["fp_slot_before"] == lazy["fpscr_slot_before"] == 0xdeadbeef
    for reg, value in (("s0", 0x3fa00000), ("s1", 0xc0200000), ("fpscr", 0x00400010)):
        assert lazy["saved_" + reg] == lazy["thread_" + reg] == value
    return {
        "qemu_sha256": hashlib.sha256(qemu.read_bytes()).hexdigest(),
        "guest_sha256": hashlib.sha256(elf.read_bytes()).hexdigest(),
        "receipt_sha256": hashlib.sha256(data).hexdigest(),
        "proof": proof, "strict_default": original, "cold": cold, "lazy": lazy,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        result = check(Path(directory), args.qemu.resolve(strict=True))
    encoded = json.dumps(result, indent=2) + "\n"
    if args.receipt:
        args.receipt.write_text(encoded)
    print(encoded, end="")


if __name__ == "__main__":
    main()
