"""Prove a register postcondition on a raw x86-64 instruction sequence."""

from __future__ import annotations

import argparse
from pathlib import Path

from .engine import execute_bytes
from .solver import equivalent
from .state import State


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hostsym", description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--hex", metavar="BYTES", help="hexadecimal instruction bytes")
    source.add_argument("--file", type=Path, help="file containing raw instruction bytes")
    parser.add_argument("--register", required=True, choices=sorted(State.initial().regs),
                        help="64-bit register to check at every exit")
    parser.add_argument("--equals", required=True, type=lambda s: int(s, 0),
                        help="expected unsigned 64-bit value, in decimal or hex")
    args = parser.parse_args(argv)
    if not 0 <= args.equals < 1 << 64:
        parser.error("--equals must fit in an unsigned 64-bit register")
    try:
        code = bytes.fromhex(args.hex) if args.hex is not None else args.file.read_bytes()
    except (OSError, ValueError) as error:
        parser.error(str(error))

    result = execute_bytes(code)
    if not result.complete:
        reasons = [f"{reason} at offset {offset:#x}" for reason, offset in result.unsupported]
        if result.budget_exhausted:
            reasons.append("exploration budget exhausted")
        print("inconclusive:", ", ".join(dict.fromkeys(reasons)))
        return 2

    unknown = False
    for path in result.paths:
        verdict = equivalent(path.regs[args.register], args.equals, 8, path.cond)
        if verdict is False:
            print(f"disproved: {args.register} can differ from {args.equals:#x}")
            return 1
        unknown |= verdict is None
    if not result.paths or unknown:
        print("inconclusive: no proven result for every exit")
        return 2
    print(f"proved: {args.register} == {args.equals:#x} on all {len(result.paths)} exit path(s)")
    return 0
