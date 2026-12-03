"""Compare the complete ARM translation keys produced for perturbed M4 and M55 states."""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory

from compare import lookup_command, lookup_environment
from fixture import assemble_guest


def keys(binary, model, directory, elf):
    command = lookup_command(binary, elf)
    if model == "cortex-m55":
        command[command.index("-cpu") + 1] = model
        command[1:1] = ["-global", "armv7m.init-svtor=0x08004000"]
    stdin = directory / "stdin"
    stdin.write_bytes(b"xxx")
    output = directory / "keys.json"
    output.unlink(missing_ok=True)
    debugger = ["gdb", "-nx", "-q", "-batch", "-ex", "break main",
                "-ex", f"run {shlex.join(map(str, command[1:]))} < {shlex.quote(str(stdin))}",
                "-x", str(Path(__file__).with_name("verify_mve_predicate.gdb")),
                "--args", str(binary)]
    run = subprocess.run(debugger, env=lookup_environment("on", {"PREDICATE_RESULT": str(output)}),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90, text=True)
    if run.returncode or "LOOP-DONE" not in run.stdout:
        raise RuntimeError(f"{binary} on {model}: {run.stdout[-1800:]}")
    fields, original, rows = json.loads(output.read_text())
    if len(rows) != 180:
        raise ValueError(f"{binary} on {model} returned {len(rows)} keys")
    return fields, original, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("control", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        directory = Path(temp)
        elf = directory / "lookup.elf"
        assemble_guest(elf, "alternating-2", 20, mov_pc=True)
        for model in ("cortex-m4", "cortex-m55"):
            reference = keys(args.control.resolve(strict=True), model, directory, elf)
            candidate = keys(args.candidate.resolve(strict=True), model, directory, elf)
            if reference != candidate:
                raise ValueError(f"Translation keys differ on {model}")
            print(f"{model} matched all {len(candidate[2])} perturbed keys and the restored key")


if __name__ == "__main__":
    main()
