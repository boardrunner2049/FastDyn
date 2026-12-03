#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare live NZCV helper rebuilds in two model-admitted Cortex-M4 QEMU ELFs.

Run in the scopt environment with ARM binutils, host GDB and two x86-64 FastDyn
executables with debug types and the Cortex-M4 helper catalog. The guest tests
FAULTMASK and real SysTick, NMI and HardFault delivery. At 512 admitted calls
the host debugger varies live inputs and poisons the cached translation flags.

Example usage from the FastDyn checkout

    python tools/scopt/tests/qemu/helper_model_closure.py --control OLD_QEMU --candidate NEW_QEMU
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from helper_model import check as check_admission
from multi_bl import setup_guest
from scopt.helper_spec.model_features import MODEL_FEATURES, REBUILD


GUEST_PASS = "NZCV-EXCEPTION-PASS"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run_guest(args, env, timeout=30):
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, timeout=timeout)
    assert result.returncode == 0 and GUEST_PASS in result.stdout, result.stdout


def check(qemu, root):
    admission = root / "admission"
    admission.mkdir(parents=True)
    check_admission(qemu, admission)
    elf, _, command, env = setup_guest(root, Path(__file__).with_suffix(".S"), qemu)
    args = command(root / "unused.sc")[3:]
    args[-1] = args[-1].partition(",supercache=")[0]
    env = {k: v for k, v in env.items() if not k.startswith("QEMU_SC")}
    env["QEMU_TCG_HELPER_SPECIALIZE"] = "on"
    run_guest(args, env)
    # The same script in both runs tests the actual DWARF-reported layouts.
    probe = Path(__file__).with_name("helper_model_closure_gdb.py")
    output = root / "states.json"
    parameters = {"EXPECTED_FEATURES": MODEL_FEATURES, "REBUILD_SYMBOL": REBUILD}
    run_guest(["gdb", "-q", "-nx", "-batch", "-ex", "set confirm off",
               "-ex", "set print thread-events off", "-ex", "set disable-randomization on",
               "-ex", f"python import runpy; probe = runpy.run_path({str(probe)!r}, init_globals={parameters!r})",
               "-ex", "run", "-ex", f"python probe['report']({str(output)!r})", "--args", *args],
              env, timeout=120)
    return json.loads(output.read_bytes()), sha(elf)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--receipt", type=Path)
    options = parser.parse_args()
    control = options.control.resolve(strict=True)
    candidate = options.candidate.resolve(strict=True)
    with tempfile.TemporaryDirectory() as directory:
        reference, guest = check(control, Path(directory) / "control")
        observed, candidate_guest = check(candidate, Path(directory) / "candidate")
    assert guest == candidate_guest and reference["calls"] == observed["calls"] == 516
    for i, (before, after) in enumerate(zip(reference["keys"], observed["keys"], strict=True)):
        assert before == after, f"case {i}: control {before}, candidate {after}"
    receipt = {
        "control_sha256": sha(control), "candidate_sha256": sha(candidate), "guest_sha256": guest,
        "helper_calls": observed["calls"], "compared_cases": len(observed["keys"]),
        "distinct_keys": len({tuple(key) for key in observed["keys"]}),
        "keys_sha256": hashlib.sha256(json.dumps(observed["keys"], separators=(",", ":")).encode()).hexdigest(),
    }
    result = json.dumps(receipt, indent=2) + "\n"
    if options.receipt:
        options.receipt.write_text(result)
    print(result, end="")


if __name__ == "__main__":
    main()
