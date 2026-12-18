"""Summarize matched stock/warm/O4 trials, preserving the three windows per VM."""
import argparse
import csv
from collections import defaultdict
from itertools import permutations
from math import exp, log
from pathlib import Path
from random import Random
from statistics import mean, median

HERE = Path(__file__).resolve().parent
REQUESTS = {"first": 1, "sequential": 64, "server": 16}
ARMS = ("stock", "warm", "scopt")


def load(path):
    trials = defaultdict(lambda: defaultdict(dict))
    orders = defaultdict(dict)
    with path.open() as f:
        for row in csv.DictReader(f):
            app = row["application"]
            block = int(row["core"]), int(row["block"])
            arm = row["arm"]
            if arm in trials[app][block]:
                raise ValueError("Duplicate run")
            trials[app][block][arm] = {w: int(row[w + "_ns"]) for w in ("empty", *REQUESTS)}
            orders[app, block][int(row["position"])] = arm
    for app, blocks in trials.items():
        cores = {cpu for cpu, _ in blocks}
        if len(cores) != 2 or len(blocks) != 24:
            raise ValueError("Expected 24 matched triplets on two cores")
        for cpu in cores:
            order = [tuple(orders[app, (cpu, n)][i] for i in range(3)) for n in range(12)]
            if sorted(order) != sorted(list(permutations(ARMS)) * 2):
                raise ValueError("Incomplete counterbalancing")
        for values in blocks.values():
            if set(values) != set(ARMS) or any(min(times.values()) <= 0 for times in values.values()):
                raise ValueError("Invalid triplet")
    return trials


def estimate(logs, draws):
    points = sorted(exp(mean(logs[b] for b in draw)) for draw in draws)
    return tuple(100 * (r-1) for r in (exp(mean(logs.values())), points[249], points[9749]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", nargs="*", type=Path, help="One CSV per complete campaign")
    files = parser.parse_args().samples or [HERE/"vcpu.csv", HERE/"vcpu-retrained.csv"]
    groups = defaultdict(dict)
    for run, path in enumerate(files):
        for app, data in load(path).items():
            groups[app].update({(run, core, block): arms for (core, block), arms in data.items()})
    for app, blocks in groups.items():
        rng = Random(8107)
        strata = [[b for b in sorted(blocks) if b[:2] == group] for group in sorted({b[:2] for b in blocks})]
        draws = [sum((rng.choices(group, k=len(group)) for group in strata), []) for _ in range(10000)]
        print(app, "    stock/warm/SCOPT median µs per request, paired throughput change (95% CI)")
        effect = {}
        for window, count in REQUESTS.items():
            times = [median(v[a][window] for v in blocks.values()) / (count*1000) for a in ARMS]
            gains = []
            for baseline in ("warm", "stock"):
                ratios = {b: log(v[baseline][window]/v["scopt"][window]) for b, v in blocks.items()}
                if baseline == "warm":
                    effect[window] = ratios
                gains.append("%+.2f%% [%+.2f, %+.2f]" % estimate(ratios, draws))
            print(window, " ".join(f"{t:.2f}" for t in times), *gains, sep=" | ")
        contrast = {b: effect["server"][b] - effect["first"][b] for b in blocks}
        print("Server-only vs first, ratio of paired SCOPT/warm speedups: %+.2f%% [%+.2f, %+.2f]" %
              estimate(contrast, draws))
        print("Empty median µs:", *(round(median(v[a]["empty"] for v in blocks.values())/1000,2) for a in ARMS))


if __name__ == "__main__":
    main()
