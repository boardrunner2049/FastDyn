"""Summarize the paired vCPU nanoseconds in samples.csv. Python 3.10+."""
import csv
from collections import defaultdict
from itertools import permutations
from math import exp, log
from pathlib import Path
from random import Random
from statistics import mean, median

HERE = Path(__file__).resolve().parent


def load():
    cells = defaultdict(dict)
    orders = defaultdict(dict)
    with (HERE / "samples.csv").open() as stream:
        for row in csv.DictReader(stream):
            board, job, arm = row["board"], row["application"], row["arm"]
            block = (int(row["cpu"]), int(row["block"]))
            key = board, job, block
            if arm in cells[key]:
                raise ValueError(f"Duplicate {key}, {arm}")
            cells[key][arm] = int(row["vcpu_ns"])
            order = orders[board, block]
            pos = int(row["position"])
            if order.setdefault(pos, arm) != arm:
                raise ValueError("Inconsistent arm order")
    data = defaultdict(lambda: defaultdict(dict))
    for (board, job, block), times in cells.items():
        if set(times) != {"stock", "warm", "scopt"} or min(times.values()) <= 0:
            raise ValueError("Incomplete block")
        data[board][job][block] = times
    for board, jobs in data.items():
        blocks = set(jobs["empty"])
        cores = sorted({c for c, _ in blocks})
        if len(cores) != 2 or any(set(job) != blocks for job in jobs.values()):
            raise ValueError("Incomplete core or application coverage")
        for core in cores:
            actual = [tuple(orders[board, (core, n)][p] for p in range(3)) for n in range(12)]
            expected = list(permutations(["stock", "warm", "scopt"])) * 2
            if sorted(actual) != sorted(expected) or len(blocks) != 24:
                raise ValueError("Incomplete counterbalancing")
    return data


def sample(board, rng):
    blocks = sorted(board["empty"])
    groups = [[i for i, (c, _) in enumerate(blocks) if c == core]
              for core in sorted({c for c, _ in blocks})]
    return [i for group in groups for i in rng.choices(group, k=len(group))]


def estimate(logs, draws):
    boot = sorted(exp(sum(logs[i] for i in draw) / len(draw)) for draw in draws)
    return (exp(mean(logs)), boot[249], boot[9749])


def format_ratio(result):
    return "%.3f× [%.3f, %.3f]" % result


def report():
    data = load()
    rng = Random(78535)
    draws = {b: [sample(jobs, rng) for _ in range(10000)] for b, jobs in data.items()}
    print("| RTOS | Application | Stock ms | Warm ms | SCOPT ms | SCOPT vs warm (95% CI) | SCOPT vs stock (95% CI) |")
    print("|---|---|---:|---:|---:|---:|---:|")
    totals = defaultdict(dict)
    for board, jobs in data.items():
        names = [name for name in jobs if name != "empty"]
        for name in names:
            rows = [jobs[name][b] for b in sorted(jobs[name])]
            times = [median(row[arm] for row in rows)/1e6 for arm in ("stock", "warm", "scopt")]
            ratios = []
            for baseline in ("warm", "stock"):
                logs = [log(row[baseline] / row["scopt"]) for row in rows]
                totals[board, baseline][name] = logs
                ratios.append(format_ratio(estimate(logs, draws[board])))
            print(f"| {board} | {name} | " + " | ".join([*(f"{t:.3f}" for t in times), *ratios]) + " |")
    print("\n| Equal application weight | SCOPT vs warm | SCOPT vs stock |\n|---|---:|---:|")
    total_jobs = sum(len(jobs) - 1 for jobs in data.values())
    suite = {}
    for board in [*data, "All"]:
        ratios = []
        for baseline in ("warm", "stock"):
            if board != "All":
                logs = [mean(row) for row in zip(*totals[board, baseline].values(), strict=True)]
                n = len(totals[board, baseline])
                suite[board, baseline] = (sum(logs) / len(logs) * n,
                    [sum(logs[i] for i in draw) / len(draw) * n for draw in draws[board]])
                result = estimate(logs, draws[board])
            else:
                groups = [suite[b, baseline] for b in data]
                boot = sorted(exp(sum(row) / total_jobs) for row in zip(*(g[1] for g in groups), strict=True))
                result = exp(sum(g[0] for g in groups) / total_jobs), boot[249], boot[9749]
            ratios.append(format_ratio(result))
        print(f"| {board} | " + " | ".join(ratios) + " |")
    print("\n| Empty window, median µs | Stock | Warm | SCOPT |\n|---|---:|---:|---:|")
    for board, jobs in data.items():
        times = [median(row[arm] for row in jobs["empty"].values())/1000 for arm in ("stock","warm","scopt")]
        print(f"| {board} | " + " | ".join(f"{t:.1f}" for t in times) + " |")


if __name__ == "__main__":
    report()
