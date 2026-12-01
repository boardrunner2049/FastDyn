#!/usr/bin/env python3
"""Produce and verify an exhaustive fail-closed firmware SuperCache."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tomllib

from scopt.formats.sealed_firmware import executable_ranges, range_argument, verify


def canonical_context(value: str) -> str:
    parts = value.split(":")
    if (len(parts) != 2 or any(not re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]+", p) for p in parts)
            or int(parts[0], 16) >= 1 << 32 or int(parts[1], 16) >= 1 << 64):
        raise argparse.ArgumentTypeError("expected hex FLAGS:CS_BASE (32 and 64 bits)")
    return ":".join(f"{int(p, 16):x}" for p in parts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--input", required=True, action="append", type=Path)
    parser.add_argument("--elf", type=Path)
    parser.add_argument("--canonical-context", type=canonical_context, metavar="FLAGS:CS_BASE",
                        help="sweep on first entry to this live hex ARM TB context")
    parser.add_argument("--icount", action="store_true",
                        help="require instruction-counted coverage and preserve I/O rewind")
    parser.add_argument("--trust-user-no-recovery", action="store_true",
                        help="required acknowledgement of the unsafe sealed contract")
    args = parser.parse_args()
    if not args.trust_user_no_recovery and not args.icount:
        parser.error("--trust-user-no-recovery is required")
    config = tomllib.loads(args.config.read_text())
    cpu = config["CPU"]["cpu0"][0]
    if args.icount and not str(cpu.get("cpu", "")).lower().startswith("cortex-m"):
        parser.error("--icount requires a Cortex-M CPU in the base config")
    elf = args.elf or Path(cpu["binary"])
    ranges = executable_ranges(elf)
    args.out.mkdir(parents=True, exist_ok=False)
    trace = args.out.with_suffix(".sealed.trace")
    env = dict(os.environ, QEMU_SCOPT_SEALED_RANGES=range_argument(ranges),
               QEMU_SCOPT_SEALED_TRACE=str(trace.resolve()))
    if args.icount:
        env["QEMU_SCOPT_SEALED_THUMB_IT"] = "1"
        env["QEMU_SCOPT_SEALED_CONTEXT_PAGES"] = "1"
    if args.canonical_context:
        env["QEMU_SCOPT_SEALED_CONTEXT"] = args.canonical_context
    command = [sys.executable, "-m", "scopt", "prepare", "-c", str(args.config),
               "--out", str(args.out), "--qemu", str(args.qemu), "--no-oracle"]
    for input_path in args.input:
        command.extend(("--inputs", str(input_path)))
    subprocess.run(command, env=env, check=True)
    prep = json.loads((args.out / "prep.json").read_text())
    manifest = verify(elf.resolve(), trace.resolve(), Path(prep["sc"]), args.qemu.resolve())
    icount = manifest["contract"]["sealed_runtime"] == "icount"
    manifest["commands"] = {"prepare": command,
                            "replay_env": {"QEMU_SC_SEALED": "icount" if icount else "1"}}
    if args.canonical_context:
        actual = manifest["context"]
        if f"{actual['flags']:x}:{actual['cs_base']:x}" != args.canonical_context:
            parser.error("coverage trace did not use the requested canonical context")
    if args.icount and not icount:
        parser.error("--icount requires instruction counting in the QEMU configuration")
    output = args.out / "sealed-firmware.json"
    output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print(output)


if __name__ == "__main__":
    main()
