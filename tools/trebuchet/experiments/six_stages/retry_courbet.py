"""Retry a return-specialization timeout, preserving the ordinary IRQ O4 checks."""
import argparse
import contextlib
from dataclasses import replace
import json
from pathlib import Path

from scopt.cli import load_commands
from scopt.passes.specialize_returns import SpecializeReturns


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("training", type=Path)
    parser.add_argument("elf", type=Path)
    args = parser.parse_args()
    training = args.training.resolve(strict=True)
    path = training / "optimization.json"
    rejected = json.loads(path.read_bytes())
    if (rejected["status"] != "rejected" or rejected["reason"] != "o4_stage_degraded" or
            [p["pass"] for p in rejected["passes"] if p["outcome"] == "budget_exhausted"] != ["specialize-returns"]):
        raise ValueError("expected the IRQ O4 offline return-specialization deadline")
    snapshot = training / "store/snapshots" / rejected["native_stage"]["input_snapshot"].split(":")[-1]
    runtime = training / "runtime.json"
    exe = json.loads(runtime.read_bytes())["qemu_sha256"]
    descriptor = SpecializeReturns.descriptor
    SpecializeReturns.descriptor = replace(descriptor, budgets=replace(descriptor.budgets, max_wall_s=3600))
    command = ["optimize", snapshot, "-O4-emu", "--o4-runtime", "irq", "--semantic-exe", exe, "--v7-exe", exe,
               "--runtime-identity", runtime, "--profile", training / "steady.json", "--helper-site-profile",
               training / "helper-sites.json", "--prep", training / "prep", "--elf", args.elf.resolve(strict=True),
               "--store", training / "retry-optimized", "--json"]
    out = training / "optimization-retry.json"
    with out.open("x") as stream, contextlib.redirect_stdout(stream):
        load_commands().main(args=[str(v) for v in command], standalone_mode=False)
    result = json.loads(out.read_bytes())
    if result["status"] != "published" or result["downgraded"]:
        raise ValueError("IRQ O4 retry did not publish all required stages")
    path.rename(training / "optimization-rejected.json")
    out.rename(path)


if __name__ == "__main__":
    main()
