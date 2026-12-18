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
    print("| Guest image | Application | Stock ms | Warm ms | SCOPT ms | SCOPT vs warm (95% CI) | SCOPT vs stock (95% CI) |")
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
    # Jobs in one image share a VM. Resample each image's triplets together,
    # then combine image estimates with one vote per application.
    rtos_groups = defaultdict(list)
    for image in data:
        rtos_groups[image.split("-", 1)[0]].append(image)
    for group, images in [*rtos_groups.items(), ("All", list(data))]:
        ratios = []
        for baseline in ("warm", "stock"):
            point = 0.0
            boot = [0.0] * 10000
            count = 0
            for image in images:
                jobs = totals[image, baseline]
                logs = [sum(row) for row in zip(*jobs.values(), strict=True)]
                count += len(jobs)
                point += mean(logs)
                for i, draw in enumerate(draws[image]):
                    boot[i] += sum(logs[j] for j in draw) / len(draw)
            boot.sort()
            ratios.append(format_ratio((exp(point/count), exp(boot[249]/count), exp(boot[9749]/count))))
        print(f"| {group} | " + " | ".join(ratios) + " |")
    print("\n| Empty window, median µs | Stock | Warm | SCOPT |\n|---|---:|---:|---:|")
    for board, jobs in data.items():
        times = [median(row[arm] for row in jobs["empty"].values())/1000 for arm in ("stock","warm","scopt")]
        print(f"| {board} | " + " | ".join(f"{t:.1f}" for t in times) + " |")


if __name__ == "__main__":
    report()
