"""Plot application-level allocator-entry counts without adding nested APIs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    apps = json.loads((args.results / "applications.json").read_text())
    verified = [app for app in apps if app["status"] == "exercised"]
    active = sorted((app for app in verified if app["has_observed_allocation"]),
                    key=lambda app: app["busiest_entry_calls"])
    labels = [app["family"] + " / " + app["application"].removeprefix("samples/")
              .removeprefix("examples/").removeprefix("apps/") for app in active]
    plt.rcParams.update({"svg.hashsalt": "fastdyn-heap-census", "font.size": 9})
    fig, ax = plt.subplots(figsize=(11, 9), layout="constrained")
    ax.barh(range(len(active)), [a["busiest_entry_calls"] for a in active], color="#28749b")
    ax.set_yticks(range(len(active)), labels)
    ax.set_xscale("log")
    ax.set_xlabel("Busiest tracked allocation/reallocation entry: median calls per run (log scale)")
    ax.grid(axis="x", alpha=.2)
    ax.set_axisbelow(True)
    ax.set_title(f"{len(active)} of {len(verified)} verified workloads exercised tracked allocation APIs\n"
                 "Entries are not successful-object counts; nested APIs are not summed", pad=12)
    fig.savefig(args.results / "calls.svg", metadata={"Date": None})
    plt.close(fig)


if __name__ == "__main__":
    main()
