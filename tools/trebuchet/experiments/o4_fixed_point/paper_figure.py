#!/usr/bin/env python3
"""Plot the five FreeRTOS warm-cache comparisons and export their data table."""
import argparse
import csv
import json
import math
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator, PercentFormatter

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from result_schema import WORKLOADS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="final compare.py results directory")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    suite = json.loads((args.run / "fixed-work.json").read_text())
    summaries = json.loads((args.run / "workload-fixed-work.json").read_text())
    with (args.run / "samples.csv").open() as stream:
        samples = list(csv.DictReader(stream))
    if set(summaries) != set(WORKLOADS):
        raise ValueError("expected all five FreeRTOS workloads")
    arms = (suite["baseline"], suite["candidate"])
    groups = []
    for name in (*WORKLOADS, "Combined"):
        summary = suite if name == "Combined" else summaries[name]
        rows = [s for s in samples if name == "Combined" or s["workload"] == name]
        by_pair = {}
        for row in rows:
            pair = by_pair.setdefault((row["workload"], row["input"], row["block"]), {})
            if row["arm"] in pair:
                raise ValueError(f"duplicate measurement in {name}")
            window, process = int(row["guest_ns"]), int(row["process_wall_ns"])
            if not 0 < window <= process:
                raise ValueError(f"unexpected timing window in {name}")
            pair[row["arm"]] = (window, process)
        if any(set(p) != set(arms) for p in by_pair.values()):
            raise ValueError(f"missing arm in {name}")
        n = len(by_pair)
        expected = suite["blocks"] * 3 * (len(WORKLOADS) if name == "Combined" else 1)
        if n != expected:
            raise ValueError(f"expected {expected} work intervals per arm for {name}")
        base, opt = (sum(p[a][0] for p in by_pair.values()) for a in arms)
        base_process, opt_process = (sum(p[a][1] for p in by_pair.values()) for a in arms)
        if not math.isclose(base / opt, summary["speedup"], rel_tol=1e-12):
            raise ValueError(f"speedup from raw times disagrees for {name}")
        lo, hi = summary["paired_block_bootstrap_95"]
        groups.append(dict(workload=name, intervals_per_arm=n, original_seconds=base / 1e9,
                           optimized_seconds=opt / 1e9, speedup=base / opt, ci_low=lo, ci_high=hi,
                           process_speedup=base_process / opt_process,
                           original_outside_window_ms=(base_process - base) / (n * 1e6),
                           optimized_outside_window_ms=(opt_process - opt) / (n * 1e6)))
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / "paper-table.csv").open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(groups[0]))
        writer.writeheader()
        writer.writerows(groups)

    # The axis shows the same ratio as the table, expressed as a throughput change.
    matplotlib.rcParams.update({"font.size": 9, "pdf.fonttype": 42})
    fig, ax = plt.subplots(figsize=(5.5, 2.75), layout="constrained")
    labels = []
    for pos, row in enumerate(groups):
        total = row["workload"] == "Combined"
        labels.append("Combined fixed work" if total else row["workload"])
        change = 100 * (row["speedup"] - 1)
        lower = 100 * (row["ci_low"] - 1)
        upper = 100 * (row["ci_high"] - 1)
        color = "#222222" if total else "#08647b"
        ax.hlines(pos, lower, upper, color=color, linewidth=1.4)
        ax.vlines([lower, upper], pos - .09, pos + .09, color=color, linewidth=1.0)
        ax.plot(change, pos, "D" if total else "o", markersize=5, color=color)
    ax.axvline(0, color="#777777", linewidth=.9)
    ax.axhline(len(groups) - 1.5, color="#cccccc", linewidth=.6)
    ax.set_yticks(range(len(groups)), labels)
    ax.set_ylim(len(groups) - .45, -.55)
    ax.set_xlabel("Throughput change from the original warm SuperCache")
    ax.xaxis.set_major_locator(MaxNLocator(nbins=6))
    ax.xaxis.set_major_formatter(PercentFormatter(xmax=100, decimals=0))
    ax.grid(axis="x", linewidth=.5, color="#dddddd")
    ax.set_axisbelow(True)
    ax.tick_params(axis="y", length=0)
    ax.spines[["left", "right", "top"]].set_visible(False)
    fig.savefig(args.output / "throughput.pdf", metadata={"CreationDate": None})
    plt.close(fig)


if __name__ == "__main__":
    main()
