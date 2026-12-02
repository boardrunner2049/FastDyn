"""Summarize the census and measured amplification without pooling wrapper layers."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def load(path: Path) -> list:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def distribution(values) -> dict:
    values = list(values)
    return dict(n=len(values), median=statistics.median(values), minimum=min(values), maximum=max(values))


def summarize(census: list, timing: list, memory: list) -> dict:
    result = dict(census_outcomes=dict(Counter(row["status"] for row in census)), workloads={}, scale=[])
    groups = defaultdict(list)
    for row in census:
        if row["status"] == "observed":
            groups[row.get("workload", row["target"])].append(row)
    for name, rows in groups.items():
        entries = defaultdict(list)
        for row in rows:
            for description, counts in zip(row["manifest"]["entries"], row["counts"]["entries"]):
                entries[description["symbol"]].append((description, counts))
        result["workloads"][name] = dict(repetitions=len(rows), entries={})
        for symbol, observations in entries.items():
            description = observations[0][0]
            result["workloads"][name]["entries"][symbol] = dict(
                kind=description["kind"], layer=description["layer"],
                **{key: distribution(c[key] for _, c in observations) for key in
                   ["calls", "under_4k", "at_4k", "over_4k", "max_request", "requested_bytes"]})
    cases = sorted({(r["calls"], r["batch"]) for r in timing})
    for calls, batch in cases:
        row = dict(queue_calls=calls, batch=batch, modes={})
        for mode in ["baseline", "left", "right"]:
            samples = [r for r in timing if (r["calls"], r["batch"], r["mode"]) == (calls, batch, mode)
                       and not r["diagnostic"]]
            mem = [r for r in memory if (r["calls"], r["batch"], r["mode"]) == (calls, batch, mode)
                   and r["memory"]]
            if not samples or len(mem) < 3:
                raise ValueError(f"missing timing/memory repetitions: {calls}, {batch}, {mode}")
            if any(not r["memory"]["samples"] for r in mem):
                raise ValueError("memory sampler missed QEMU")
            if {r["firmware_sha256"] for r in samples + mem} != {samples[0]["firmware_sha256"]}:
                raise ValueError("timing and memory firmware differ")
            row["modes"][mode] = dict(guest_interval_ns=distribution(r["guest_interval_ns"] for r in samples),
                                     wall_ns=distribution(r["wall_ns"] for r in samples),
                                     **{key: distribution(r["memory"][key] for r in mem)
                                        for key in ["qemu_rss_peak", "tree_pss_peak", "frontend_pss_peak"]})
            if mode != "baseline":
                h = samples[0]["heap"]
                row["modes"][mode]["ledger"] = {k: h[k] for k in
                    ["allocations", "frees", "requested_total", "peak_live_bytes", "peak_objects",
                     "arena_used", "ledger_bytes", "peak_payload_mapping_bytes", "revoked_payload_bytes",
                     "reclaimed_payload_bytes", "backing_reserved_bytes", "page_state_bytes", "granule"]}
                row["modes"][mode]["ledger"]["consumed_payload_bytes"] = h["arena_used"] - 2*h["granule"]*h["allocations"]
        baseline = row["modes"]["baseline"]
        for mode in ["left", "right"]:
            sample = row["modes"][mode]
            sample["overhead_percent"] = {
                key: 100 * (sample[key]["median"] / baseline[key]["median"] - 1)
                for key in ["guest_interval_ns", "wall_ns", "qemu_rss_peak", "tree_pss_peak"]}
        result["scale"].append(row)
    return result


def plot(summary: dict, output: Path) -> None:
    rows = [r for r in summary["scale"] if r["batch"] == 1]
    x = [r["queue_calls"] + 6 for r in rows]
    fig, ax = plt.subplots(figsize=(7, 4))
    for mode, label in [("baseline", "Original allocator"), ("left", "Guarded left"), ("right", "Guarded right")]:
        values = [r["modes"][mode]["qemu_rss_peak"] for r in rows]
        means = [v["median"] / 2**20 for v in values]
        errors = [[(v["median"]-v["minimum"]) / 2**20 for v in values],
                  [(v["maximum"]-v["median"]) / 2**20 for v in values]]
        ax.errorbar(x, means, yerr=errors, marker="o", label=label)
    ax.plot(x, [r["modes"]["left"]["ledger"]["consumed_payload_bytes"] / 2**20 for r in rows],
            linestyle="--", color="grey", label="Guarded payload backing alone")
    ax.set_xscale("log")
    ax.set_xticks(x, [f"{n:,}" for n in x])
    ax.set_xlabel("Successful allocations per epoch (peak live: 7)")
    ax.set_ylabel("MiB")
    ax.set_title("FreeRTOS queue churn: cumulative count determines memory cost")
    ax.grid(alpha=.25)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(output, metadata={"Date": None})
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="contains census, timing and memory .jsonl.gz")
    args = parser.parse_args()
    data = summarize(*(load(args.directory / f"{name}.jsonl.gz") for name in ["census", "timing", "memory"]))
    (args.directory / "summary.json").write_text(json.dumps(data, indent=2) + "\n")
    plot(data, args.directory / "memory.svg")


if __name__ == "__main__":
    main()
