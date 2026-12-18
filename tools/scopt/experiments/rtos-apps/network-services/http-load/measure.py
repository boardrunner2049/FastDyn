"""Run the matched three-arm HTTP comparison on one pinned CPU."""
import argparse
from itertools import permutations
from pathlib import Path
from random import Random
import subprocess
import sys

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("app", choices=["lwip-load", "mongoose-load"])
for name in ["firmware", "stock-qemu", "cache-qemu", "warm", "scopt", "observer", "out"]:
    parser.add_argument("--"+name, type=Path, required=True)
parser.add_argument("--core", type=int, required=True)
args = parser.parse_args()
rng = Random(9081 + args.core)
orders = list(permutations(["stock", "warm", "scopt"]))
runner = Path(__file__).resolve().parents[2] / "replay.py"
for repeat in range(2):
    rng.shuffle(orders)
    for n, order in enumerate(orders):
        for pos, arm in enumerate(order):
            out = args.out / f"{args.core}-{repeat*6+n}-{pos}-{arm}"
            cmd = ["taskset", "-c", str(args.core), sys.executable, runner, args.app,
                   "--firmware", args.firmware, "--observer", args.observer, "--out", out,
                   "--qemu", args.stock_qemu if arm=="stock" else args.cache_qemu]
            if arm != "stock":
                cmd += ["--cache", args.warm if arm=="warm" else args.scopt]
            subprocess.run(cmd, check=True)
