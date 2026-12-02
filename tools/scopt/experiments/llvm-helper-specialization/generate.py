#!/usr/bin/env python3
"""Build standalone ELF objects for distinct proven scalar helper bindings."""

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from functools import partial
from pathlib import Path

from specialize import Specializer, UnsupportedVariant


def binding(row):
    helper = row["helper"]
    if not re.fullmatch(r"helper_[A-Za-z_0-9]+", helper):
        raise ValueError(f"invalid helper symbol {helper!r}")
    constants = row["constants"]
    if not isinstance(constants, dict) or not constants:
        raise ValueError(f"{helper} needs a nonempty constant binding")
    for index, value in constants.items():
        if (
            not re.fullmatch(r"0|[1-9][0-9]*", index)
            or type(value) is not int
            or value < 0
        ):
            raise ValueError(f"invalid unsigned binding in {helper}: {index}={value}")
    return helper, tuple(sorted((int(i), v) for i, v in constants.items()))


def read_candidates(rows):
    candidates = {}
    for row in rows:
        key = binding(row)
        priority = row.get("site_calls", 0)
        if type(priority) is not int or priority < 0:
            raise ValueError(f"invalid site_calls in {row['helper']}")
        candidates[key] = candidates.get(key, 0) + priority
    return sorted(candidates, key=lambda k: (-candidates[k], k))


def run(args):
    p = subprocess.run(args, check=True, text=True, capture_output=True)
    return p.stdout


def specialize_external(executable, bitcode, raw, helper, bindings):
    args_ir = [f"{index}={value}" for index, value in bindings]
    result = subprocess.run(
        [executable, bitcode, raw, helper, *args_ir],
        check=False,
        text=True,
        capture_output=True,
    )
    if result.returncode == 1 and result.stderr.startswith("specialize: "):
        raise UnsupportedVariant(result.stderr.removeprefix("specialize: ").strip())
    result.check_returncode()
    return result.stdout.strip()


def generate(args, specialize, helper, bindings, work):
    raw = work / "variant.bc"
    optimized = work / "optimized.bc"
    obj = work / "variant.o"
    row = {"helper": helper, "constants": dict(bindings)}
    try:
        symbol = specialize(args.bitcode, raw, helper, bindings)
    except UnsupportedVariant as error:
        return {**row, "skipped": f"specialize: {error}"}
    run(
        [
            args.llvm_bin / "opt",
            f"-passes=default<O{args.opt_level}>,strip-dead-prototypes,verify",
            raw,
            "-o",
            optimized,
        ]
    )
    run(
        [
            args.llvm_bin / "llc",
            f"-O={args.opt_level}",
            "-relocation-model=pic",
            "-filetype=obj",
            optimized,
            "-o",
            obj,
        ]
    )
    names = run(
        [
            args.llvm_bin / "llvm-nm",
            "--extern-only",
            "--defined-only",
            "--format=just-symbols",
            obj,
        ]
    ).splitlines()
    if names != [symbol] or not re.fullmatch(r"scopt_spec_[A-Za-z_0-9]+", symbol):
        raise RuntimeError(f"unexpected exported symbols for {helper}: {names}")
    data = obj.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    name = f"{symbol}-{digest[:16]}.o"
    obj.replace(args.output / name)
    return {**row, "symbol": symbol, "object": name, "sha256": digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bitcode", type=Path, required=True)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--candidates", type=Path, help="aggregated collector JSONL")
    inputs.add_argument(
        "--site-facts", type=Path, help="collector JSONL with per-site proofs"
    )
    parser.add_argument(
        "--specializer",
        type=Path,
        help="use a compatible external executable in place of the Python specializer",
    )
    parser.add_argument("--llvm-bin", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--opt-level",
        type=int,
        choices=(2, 3),
        default=3,
        help="LLVM optimization level for each specialized helper, in IR and native codegen (default: 3)",
    )
    parser.add_argument("--limit", type=int, help="try the N highest-call-count tuples")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    data = (args.candidates or args.site_facts).read_bytes()
    proofs = [json.loads(line) for line in data.splitlines() if line.strip()]
    candidates = read_candidates(proofs)
    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=args.output) as temp:
        work = Path(temp)
        if candidates:
            if args.specializer:
                specialize = partial(specialize_external, args.specializer)
            else:
                specialize = Specializer(args.llvm_bin, work).specialize
            for helper, bindings in candidates[: args.limit]:
                rows.append(generate(args, specialize, helper, bindings, work))
        manifest = {
            "bitcode_sha256": hashlib.sha256(args.bitcode.read_bytes()).hexdigest(),
            "input_facts_sha256": hashlib.sha256(data).hexdigest(),
            "opt_level": args.opt_level,
            "variants": rows,
        }
        if args.site_facts:
            symbols = {
                (row["helper"], tuple(sorted(row["constants"].items()))): row["symbol"]
                for row in rows
                if "object" in row
            }
            manifest["proposed_call_targets"] = [
                {
                    **({"snapshot_id": fact["snapshot_id"]} if "snapshot_id" in fact else {}),
                    "unit": fact["unit"],
                    "call_off": fact["call_off"],
                    "code_sha256": fact["code_sha256"],
                    "symbol": symbol,
                }
                for fact in proofs
                if (symbol := symbols.get(binding(fact))) is not None
            ]
        receipt = work / "variants.json"
        receipt.write_text(json.dumps(manifest, indent=2) + "\n")
        receipt.replace(args.output / "variants.json")
    built = sum("object" in row for row in rows)
    print(
        f"Built {built} of {len(rows)} tuples; details in {args.output / 'variants.json'}"
    )
    return 0 if built else 1


if __name__ == "__main__":
    raise SystemExit(main())
