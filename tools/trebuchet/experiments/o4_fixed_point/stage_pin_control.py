"""Compare uncached FastDyn on the clean dependency pin and the benchmark build."""
import argparse
from copy import deepcopy
import csv
import json
import os
from pathlib import Path
import random
import tempfile

from stages import WORKLOADS, fastdyn, prepare, read, stable_hash
from compare import equal_weight_speedup, fixed_work_summary


def summarize(out):
    meta = read(out / "manifest.json")
    with (out / "samples.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        for key in ("block", "input", "guest_ns"):
            row[key] = int(row[key])
    blocks = meta["blocks"]
    paired = {(r["block"], r["workload"], r["input"], r["arm"]) for r in rows}
    required = {(b, w, i, a) for b in range(blocks) for w in WORKLOADS
                for i in (1, 2, 3) for a in ("pin", "campaign")}
    if paired != required or len(paired) != len(rows):
        raise ValueError("uncached pin comparison is incomplete")
    work = {w: fixed_work_summary([r for r in rows if r["workload"] == w], "pin", "campaign", blocks)
            for w in WORKLOADS}
    result = {"by_workload": work, "equal_weight": equal_weight_speedup(work),
              "fixed_work_suite": fixed_work_summary(rows, "pin", "campaign", blocks)}
    (out / "summary.json").write_text(json.dumps(result, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "oracle", "pinned-qemu", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--cpu", type=int, default=24)
    parser.add_argument("--blocks", type=int, default=6)
    args = parser.parse_args()
    if args.blocks < 2 or args.blocks % 2:
        parser.error("use an even number of paired blocks")
    args.out.mkdir(parents=True, exist_ok=False)
    os.sched_setaffinity(0, {args.cpu})
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QEMU_SC", "QEMU_TCG_", "QEMU_TB_"))}
    oracle = read(args.oracle)["workloads"]
    specs = {}
    inputs = {}
    for name in WORKLOADS:
        current = prepare(args.root, name, [], False, oracle[name], "")
        pinned = deepcopy(current)
        pinned["launch"]["argv"][0] = str(args.pinned_qemu.resolve(strict=True))
        specs[name] = {"pin": pinned, "campaign": current}
        for i in (1, 2, 3):
            path = args.root / f"inputs/final/{name}/final-{i}.bin"
            record = oracle[name]["inputs"][str(i)]
            if stable_hash(path) != record["sha256"]:
                raise ValueError(f"input differs from oracle: {path}")
            inputs[name, i] = path, record["words"]
    sample = next(iter(specs.values()))
    manifest = {"cpu": args.cpu, "blocks": args.blocks, "order_seed": 29110,
                "plugin_sha256": sample["campaign"]["plugin_sha256"],
                "qemu_sha256": {arm: stable_hash(spec["launch"]["argv"][0]) for arm, spec in sample.items()},
                "oracle_sha256": stable_hash(args.oracle), "workloads": list(WORKLOADS)}
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    rng = random.Random(manifest["order_seed"])
    first = {key: rng.randrange(2) for key in inputs}
    with tempfile.TemporaryDirectory() as tmp, (args.out / "samples.csv").open("x") as stream:
        writer = csv.writer(stream)
        writer.writerow(["block", "workload", "input", "position", "arm", "guest_ns"])
        for b in range(args.blocks):
            cases = list(inputs)
            rng.shuffle(cases)
            for case in cases:
                name, i = case
                arms = ["pin", "campaign"]
                if (b + first[case]) % 2:
                    arms.reverse()
                for j, arm in enumerate(arms):
                    elapsed, _, _ = fastdyn(specs[name][arm], "fastdyn", name, *inputs[case],
                                            Path(tmp), env, False)
                    writer.writerow([b, name, i, j, arm, elapsed])
            stream.flush()
    summarize(args.out)


if __name__ == "__main__":
    main()
