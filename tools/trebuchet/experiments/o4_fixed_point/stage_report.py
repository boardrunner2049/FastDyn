"""Combine the paired FreeRTOS suite and independently measured flight cohorts."""
import argparse
import csv
import json
import math
from pathlib import Path
import random
from statistics import fmean

COMPARISONS = (
    ("fastdyn_vs_stock", None),
    ("full_vs_fastdyn", "full"),
    ("full_vs_stock", None),
    ("firmbolt_vs_fastdyn", "firmbolt"),
    ("warm_vs_fastdyn", "warm"),
    ("scopt_vs_fastdyn", "scopt"),
)


def read(path):
    return json.loads(path.read_text())


def combine(summary, flight_ratios=None):
    pairs = {k: v["block_totals_ns"] for k, v in summary["by_workload"].items()}
    if set(pairs) != {"compute", "fwbench", "kernbench", "libbench", "algobench"}:
        raise ValueError("expected all five FreeRTOS workloads")
    if any(len(p) != 2 or min(p) <= 0 for rows in pairs.values() for p in rows):
        raise ValueError("invalid workload duration")
    sizes = {len(values) for values in pairs.values()}
    if len(sizes) != 1 or min(sizes) < 2:
        raise ValueError("unpaired FreeRTOS blocks")
    n = sizes.pop()
    m = len(flight_ratios or ())
    if flight_ratios is not None and (m < 2 or not all(math.isfinite(v) and v > 0 for v in flight_ratios)):
        raise ValueError("invalid paired flight blocks")

    def estimate(samples, flights):
        ratios = {key: sum(values[i][0] for i in samples) / sum(values[i][1] for i in samples)
                  for key, values in pairs.items()}
        if flights:
            ratios["ArduCopter"] = math.exp(fmean(math.log(flight_ratios[i]) for i in flights))
        return ratios, math.exp(fmean(math.log(x) for x in ratios.values()))

    samples, flights = list(range(n)), list(range(m))
    ratios, speedup = estimate(samples, flights)
    rng = random.Random(20261205)
    draws = sorted(estimate(rng.choices(samples, k=n), rng.choices(flights, k=m))[1]
                   for _ in range(10000))
    return {"throughput_pct": 100 * (speedup - 1), "normalized_work_time_pct": 100 * (1 / speedup - 1),
            "throughput_ci95_pct": [100 * (draws[i] - 1) for i in (249, 9749)],
            "workload_throughput_pct": {k: 100 * (v - 1) for k, v in ratios.items()},
            "freertos_blocks": n, "flight_blocks": m}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freertos", required=True, type=Path, help="six-arm stage summary.json")
    parser.add_argument("--flights", action="append", default=[], type=Path, help="completed flight cohort summary.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    firmware = read(args.freertos)
    flights = {}
    for path in args.flights:
        doc = read(path)
        for arm, ratios in doc["block_throughput_ratios"].items():
            if arm == "fastdyn":
                continue
            if arm in flights or len(ratios) != doc["blocks"]:
                raise ValueError(f"duplicate arm or incomplete blocks in {path}")
            flights[arm] = ratios
    if set(flights) != {"full", "firmbolt", "warm", "scopt"}:
        parser.error("supply both complete ArduCopter flight cohorts")
    results = {k: combine(firmware[k], flights[arm] if arm else None) for k, arm in COMPARISONS}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "six-comparisons.json").write_text(json.dumps(results, indent=2) + "\n")
    with (args.output / "six-comparisons.csv").open("w") as out:
        writer = csv.writer(out)
        writer.writerow(["comparison", "throughput_pct", "lower95_pct", "upper95_pct", "normalized_work_time_pct",
                         "workloads", "freertos_blocks", "flight_blocks"])
        for name, row in results.items():
            writer.writerow([name, row["throughput_pct"], *row["throughput_ci95_pct"], row["normalized_work_time_pct"],
                             ",".join(row["workload_throughput_pct"]), row["freertos_blocks"], row["flight_blocks"]])


if __name__ == "__main__":
    main()
