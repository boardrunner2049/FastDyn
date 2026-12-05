"""Render the six primary throughput estimates and the workload breakdown."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import PercentFormatter

LABELS = {"fastdyn_vs_stock": "Stock FastDyn / stock QEMU",
          "full_vs_fastdyn": "Full O4 / stock FastDyn",
          "full_vs_stock": "Full O4 / stock QEMU",
          "firmbolt_vs_fastdyn": "FirmBOLT / stock FastDyn",
          "warm_vs_fastdyn": "Warm cache / stock FastDyn",
          "scopt_vs_fastdyn": "scopt O4 warm / stock FastDyn"}
WORKLOADS = ("compute", "fwbench", "kernbench", "libbench", "algobench", "ArduCopter")


def figure(rows, output):
    fig, ax = plt.subplots(figsize=(9.0, 4.35), layout="constrained")
    colors = ("#503E9D", "#007B91", "#BD4F1C", "#498044", "#8D5382", "#66533E")
    for y, (name, label) in enumerate(LABELS.items()):
        row = rows[name]
        for j, workload in enumerate(WORKLOADS):
            changes = row["workload_throughput_pct"]
            if workload in changes:
                ax.scatter(changes[workload], y + (j - 2.5) * .075, s=25, color=colors[j], zorder=3)
        val = row["throughput_pct"]
        lo, hi = row["throughput_ci95_pct"]
        ax.errorbar(val, y, xerr=[[val-lo], [hi-val]], marker="D", markerfacecolor="white",
                    markersize=7, markeredgewidth=1.2, color="#181818", lw=1.5, capsize=3, zorder=4)
    ax.axvline(0, color="0.3", lw=.9)
    ax.grid(axis="x", color="#dddddd", lw=.7)
    ax.set_yticks(range(len(LABELS)), labels=LABELS.values())
    ax.invert_yaxis()
    ax.set_xlabel("Change in active-work throughput relative to baseline")
    ax.xaxis.set_major_formatter(PercentFormatter(100, decimals=0))
    handles = [Line2D([], [], linestyle="", marker="o", color=c, markersize=5, label=w)
               for w, c in zip(WORKLOADS, colors, strict=True)]
    handles.append(Line2D([], [], linestyle="-", color="#181818", marker="D", markerfacecolor="white",
                          label="Geometric mean and 95% interval"))
    fig.legend(handles=handles, loc="outside lower center", ncols=4, frameon=False, fontsize=8)
    for side in ["right", "top", "left"]:
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="y", length=0, pad=6)
    fig.savefig(output, metadata={"Title": "Trebuchet O4 throughput by workload"})
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    figure(json.loads(args.summary.read_bytes()), args.output)
