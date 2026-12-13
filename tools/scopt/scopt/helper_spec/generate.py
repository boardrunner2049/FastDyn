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

from . import M3_REBUILD
from .specialize import Specializer, UnsupportedVariant
from .sites import site_id


def binding(row, *, model_enabled=False):
    helper = row["helper"]
    if not re.fullmatch(r"helper_[A-Za-z_0-9]+", helper):
        raise ValueError(f"invalid helper symbol {helper!r}")
    constants = row["constants"]
    if model_enabled and helper == M3_REBUILD and row.get("model") == "cortex-m3" and constants == {}:
        return helper, ()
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


def read_candidates(rows, *, model_enabled=False):
    candidates = {}
    for row in rows:
        key = binding(row, model_enabled=model_enabled)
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


def generate_variant(helper, bindings, work, *, specialize, bitcode, output, llvm_bin, opt_level):
    raw = work / "variant.bc"
    optimized = work / "optimized.bc"
    obj = work / "variant.o"
    row = {"helper": helper, "constants": dict(bindings)}
    try:
        symbol = specialize(bitcode, raw, helper, bindings)
    except UnsupportedVariant as error:
        return {**row, "skipped": f"specialize: {error}"}
    run(
        [
            llvm_bin / "opt",
            f"-passes=default<O{opt_level}>,strip-dead-prototypes,verify",
            raw,
            "-o",
            optimized,
        ]
    )
    run(
        [
            llvm_bin / "llc",
            f"-O={opt_level}",
            "-relocation-model=pic",
            "-filetype=obj",
            optimized,
            "-o",
            obj,
        ]
    )
    names = run(
        [
            llvm_bin / "llvm-nm",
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
    obj.replace(output / name)
    return {**row, "symbol": symbol, "object": name, "sha256": digest}


def generate_catalog(*, bitcode: Path, output: Path, llvm_bin: Path, candidates: Path | None = None,
                     site_facts: Path | None = None, specializer: Path | None = None,
                     opt_level: int = 3, limit: int | None = None, cache=None,
                     selected_sites: dict | None = None, build_model=None) -> int:
    """Write ranked O2/O3 variant objects and the manifest. Return 1 if none were built."""
    if (candidates is None) == (site_facts is None):
        raise ValueError("provide either candidates or site_facts")
    if opt_level not in (2, 3):
        raise ValueError("opt_level must be 2 or 3")
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    if selected_sites is not None and site_facts is None:
        raise ValueError("exact site selection requires site facts")
    data = (candidates or site_facts).read_bytes()
    proofs = [json.loads(line) for line in data.splitlines() if line.strip()]
    ranked = read_candidates(proofs, model_enabled=build_model is not None)
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=output) as temp:
        work = Path(temp)
        specialize = partial(specialize_external, specializer) if specializer else None
        for helper, bindings in ranked[:limit]:
            if not bindings:
                row = build_model(output)
            elif cache is not None:
                row = cache.get(helper, bindings)
                cache.materialize(row, output)
            else:
                if specialize is None:
                    specialize = Specializer(llvm_bin, work).specialize
                row = generate_variant(helper, bindings, work, specialize=specialize, bitcode=bitcode,
                                       output=output, llvm_bin=llvm_bin, opt_level=opt_level)
            rows.append(row)
        manifest = {
            "bitcode_sha256": hashlib.sha256(bitcode.read_bytes()).hexdigest(),
            "input_facts_sha256": hashlib.sha256(data).hexdigest(),
            "opt_level": opt_level,
            "variants": rows,
        }
        if site_facts:
            symbols = {
                (row["helper"], tuple(sorted((int(i), v) for i, v in row["constants"].items()))): row["symbol"]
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
                if (symbol := symbols.get(binding(fact, model_enabled=build_model is not None))) is not None
            ]
            if selected_sites is not None:
                registered = {}
                for target in manifest["proposed_call_targets"]:
                    selector = selected_sites[site_id(target)]
                    key = tuple(sorted(selector.items()))
                    previous = registered.setdefault(key, {**selector, "symbol": target["symbol"]})
                    if previous["symbol"] != target["symbol"]:
                        raise ValueError("ambiguous translation site matches different specialized helpers")
                manifest["selected_sites"] = list(registered.values())
        receipt = work / "variants.json"
        receipt.write_text(json.dumps(manifest, indent=2) + "\n")
        receipt.replace(output / "variants.json")
    built = sum("object" in row for row in rows)
    print(
        f"Built {built} of {len(rows)} tuples; details in {output / 'variants.json'}"
    )
    return 0 if built else 1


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
    return generate_catalog(**vars(args))


if __name__ == "__main__":
    raise SystemExit(main())
