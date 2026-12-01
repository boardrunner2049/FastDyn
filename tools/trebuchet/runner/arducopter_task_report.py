"""Report paired useful-work throughput for individual ArduCopter scheduler callbacks."""

import argparse
import csv
import json
import math
import random
from pathlib import Path
from statistics import fmean, median

ARMS = ("fastdyn-o0", "firmbolt", "warm", "scopt")


def paired(ratios, draws):
    logs = [math.log(r) for r in ratios]
    percent = lambda value: 100 * math.expm1(value)
    means = sorted(sum(logs[i] for i in row) / len(row) for row in draws)
    return {"percent": percent(fmean(logs)), "ci95": [percent(means[249]), percent(means[9749])]}


def summarize(root):
    doc = json.loads((root / "cases.json").read_bytes())
    names = doc["names"]
    immutable = doc.get("immutable_firmware", False)
    cases = doc["cases"]
    ids = sorted({c["block"] for c in cases})
    if (
        ids != list(range(1, doc.get("planned_blocks", len(ids)) + 1))
        or len(ids) < 2
        or len(cases) != 4 * len(ids)
    ):
        raise ValueError("expected complete four-arm blocks")
    blocks = []
    checks = []
    for i in ids:
        block = {c["arm"]: c for c in cases if c["block"] == i}
        if set(block) != set(ARMS) or len({c["step_ns"] for c in block.values()}) != 1:
            raise ValueError("incomplete block or mismatched sampling densities")
        blocks.append(block)
        for arm, c in block.items():
            where = root / f"block-{i:02d}-{arm}"
            flight = json.loads((where / "result.json").read_bytes())
            host = json.loads((where / "vcpu.json").read_bytes())
            if not flight["valid"] or len(c["tasks"]) != len(names):
                raise ValueError("incomplete mission or task table")
            if any(
                t["calls"] != c["kept_ticks"]
                for n, t in zip(names, c["tasks"], strict=True)
                if n.endswith("*")
            ):
                raise ValueError("fast-task counters disagree with certified scheduler ticks")
            if arm in ("warm", "scopt"):
                restore = json.loads((where / "restore.json").read_bytes())
                if not restore["all"]["attempted"] or not restore["records_validated"]:
                    raise ValueError("missing cache restore")
                if (restore.get("immutable_firmware", False) is not immutable
                        or (immutable and restore.get("guest_hash_checks") != 0)):
                    raise ValueError(f"{where.name} does not match the campaign guest-code policy")
            kernel = (host["running_ns"] + host["runnable_wait_ns"]) / host["wall_ns"]
            sampled = c["runnable_ns"] / c["window_ns"]
            coverage = c["kept_ticks"] / (c["observed_ticks"] + c["missed_ticks"])
            checks.append(
                {
                    "coverage": coverage,
                    "runnable_error_pp": 100 * (sampled - kernel),
                    "runqueue_wait_percent": 100 * host["runnable_wait_ns"] / host["wall_ns"],
                }
            )
    rng = random.Random(318297)
    draws = [rng.choices(range(len(ids)), k=len(ids)) for _ in range(10000)]
    tasks = []
    for index, name in enumerate(names):
        arms = {}
        rates_by_arm = {}
        for arm in ARMS:
            ts = [b[arm]["tasks"][index] for b in blocks]
            rates = [1e9 * t["calls"] / t["active_ns"] if t["active_ns"] and t["calls"] else None for t in ts]
            rates_by_arm[arm] = rates
            calls = sum(t["calls"] for t in ts)
            active_s = sum(t["active_ns"] for t in ts) / 1e9
            arms[arm] = {
                "median_per_s": median(rates) if all(rates) else None,
                "pooled_per_s": calls / active_s if active_s else None,
                "calls": calls,
                "samples": sum(t["samples"] for t in ts),
                "active_s": active_s,
            }
        comparable = all(all(rates) for rates in rates_by_arm.values())
        row = {
            "index": index,
            "name": name.removesuffix("*"),
            "fast_task": name.endswith("*"),
            "arms": arms,
            "well_sampled": comparable
            and all(a["samples"] >= 1000 and a["calls"] >= 200 for a in arms.values()),
        }
        if comparable:
            for key, ref, target in (
                ("full_vs_plain", "fastdyn-o0", "scopt"),
                ("scopt_vs_warm", "warm", "scopt"),
            ):
                row[key] = paired(
                    [y / x for x, y in zip(rates_by_arm[ref], rates_by_arm[target], strict=True)], draws
                )
        tasks.append(row)

    # The cost of a fixed workload is the sum of the measured per-callback
    # costs multiplied by the baseline's invocation counts in that same block.
    matched = [row["index"] for row in tasks if "full_vs_plain" in row]
    if not matched:
        raise ValueError("no tasks have paired completion and time measurements in all arms")
    costs = []
    for b in blocks:
        cost = {}
        for arm in ARMS:
            cost[arm] = sum(
                b["fastdyn-o0"]["tasks"][t]["calls"]
                * b[arm]["tasks"][t]["active_ns"]
                / b[arm]["tasks"][t]["calls"]
                for t in matched
            )
        costs.append(cost)
    fixed = {a: paired([c["fastdyn-o0"] / c[a] for c in costs], draws) for a in ARMS}
    fixed["scopt_vs_warm"] = paired([c["warm"] / c["scopt"] for c in costs], draws)
    by_density = {}
    for step in sorted({b["scopt"]["step_ns"] for b in blocks}):
        by_density[step] = 100 * math.expm1(
            fmean(
                math.log(c["fastdyn-o0"] / c["scopt"])
                for b, c in zip(blocks, costs, strict=True)
                if b["scopt"]["step_ns"] == step
            )
        )
    total = sum(row["arms"]["fastdyn-o0"]["active_s"] for row in tasks)
    for row in tasks:
        row["baseline_share_percent"] = 100 * row["arms"]["fastdyn-o0"]["active_s"] / total
    return {
        "blocks": len(ids),
        "artifact": doc["artifact"],
        "immutable_firmware": immutable,
        "tasks": tasks,
        "fixed_mix": fixed,
        "matched_tasks": len(matched),
        "baseline_coverage_percent": sum(tasks[i]["baseline_share_percent"] for i in matched),
        "by_density_percent": by_density,
        "quality": checks,
    }


def outputs(summary, directory):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "task-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    columns = [
        "task",
        "fast_task",
        "baseline_active_share_pct",
        "plain_per_s",
        "firmbolt_per_s",
        "warm_per_s",
        "scopt_per_s",
        "full_vs_plain_pct",
        "full_vs_plain_95_low",
        "full_vs_plain_95_high",
        "scopt_vs_warm_pct",
        "plain_calls",
        "scopt_calls",
        "plain_samples",
        "scopt_samples",
        "well_sampled",
        "plain_pooled_per_s",
        "firmbolt_pooled_per_s",
        "warm_pooled_per_s",
        "scopt_pooled_per_s",
    ]
    with (directory / "task-throughput.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(columns)
        for row in sorted(summary["tasks"], key=lambda r: -r["baseline_share_percent"]):
            a = row["arms"]
            full = row.get("full_vs_plain")
            inc = row.get("scopt_vs_warm")
            writer.writerow(
                [
                    row["name"],
                    row["fast_task"],
                    round(row["baseline_share_percent"], 5),
                    *[round(a[t]["median_per_s"], 2) if a[t]["median_per_s"] else "" for t in ARMS],
                    *([round(x, 4) for x in [full["percent"], *full["ci95"]]] if full else [""] * 3),
                    round(inc["percent"], 4) if inc else "",
                    a["fastdyn-o0"]["calls"],
                    a["scopt"]["calls"],
                    a["fastdyn-o0"]["samples"],
                    a["scopt"]["samples"],
                    row["well_sampled"],
                    *[
                        round(a[t]["pooled_per_s"], 2) if a[t]["pooled_per_s"] is not None else ""
                        for t in ARMS
                    ],
                ]
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = summarize(args.campaign)
    outputs(result, args.output)
    print(
        json.dumps(
            {key: result[key] for key in ("blocks", "matched_tasks", "fixed_mix", "by_density_percent")},
            indent=2,
        )
    )
