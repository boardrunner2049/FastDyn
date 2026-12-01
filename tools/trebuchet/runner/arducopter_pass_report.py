#!/usr/bin/env python3
"""Report paired ArduCopter task throughput from completed missions."""
import argparse
import csv
import json
import math
from pathlib import Path
import statistics

# Two-sided 95% Student's t critical values indexed by degrees of freedom.
T95 = (
    0, 12.7062, 4.30265, 3.18245, 2.77645, 2.57058, 2.44691, 2.36462,
    2.30600, 2.26216, 2.22814, 2.20099, 2.17881, 2.16037, 2.14479,
    2.13145, 2.11991, 2.10982, 2.10092, 2.09302, 2.08596, 2.07961,
    2.07387, 2.06866, 2.06390, 2.05954, 2.05553, 2.05183, 2.04841,
    2.04523, 2.04227,
)
FACTOR_ARMS = ("open-off", "open-on", "sealed-off", "sealed-on")


def read(path):
    return json.loads(path.read_bytes())


def require(check, message):
    if not check:
        raise ValueError(message)


def gain(ratios):
    logs = [math.log(ratio) for ratio in ratios]
    n = len(logs)
    require(2 <= n <= len(T95), "paired intervals require 2–31 complete blocks")
    mean = statistics.mean(logs)
    half = T95[n - 1] * statistics.stdev(logs) / math.sqrt(n)
    return tuple(round(100 * math.expm1(v), 5) for v in (mean, mean - half, mean + half))


def observations(path):
    # The original task runner pools all complete task observations in cases.json.
    combined = path / "cases.json"
    if combined.is_file():
        return read(combined)
    names = None
    contract = None
    arm_inputs = {}
    hot_artifacts = {}
    firmware = {}
    cases = []
    for group in sorted(path.glob("block-*-*")):
        _, block, arm = group.name.split("-", 2)
        meta = read(group / "observation.json")
        if names is None:
            names, contract = meta["names"], meta["contract"]
        require(meta["names"] == names and meta["contract"] == contract,
                "mission contract or task identity differs across samples")
        mode, direct = meta["mode"], meta["direct_bl"]
        if arm in FACTOR_ARMS or arm == "plain":
            expected = "plain" if mode == "plain" else f"{mode}-{direct}"
            require(arm == expected, f"mislabeled experiment arm {group}")
        identity = (mode, direct, meta["guest_sha256"], meta["artifact"])
        require(arm_inputs.setdefault(arm, identity) == identity, f"arm inputs changed in {group}")
        guest_kind = "plain" if mode == "plain" else "optimized"
        require(firmware.setdefault(guest_kind, meta["guest_sha256"]) == meta["guest_sha256"],
                f"{guest_kind} firmware changed across arms")
        if mode != "plain":
            require(hot_artifacts.setdefault(direct, meta["artifact"]) == meta["artifact"],
                    f"open/sealed inputs have different hot artifacts with direct-call chaining {direct}")
        cases.append({"arm": arm, "block": int(block), "step_ns": meta["step_ns"],
                      "seed": meta["seed"], **read(group / "tasks.json")})
    require(cases, "no ArduCopter task samples")
    return {"names": names, "cases": cases}


def paired_blocks(source, arms, expected):
    blocks = [{} for _ in range(expected)]
    for case in source["cases"]:
        arm = case["arm"]
        if arm not in arms:
            continue
        index = case["block"] - 1
        require(0 <= index < expected and arm not in blocks[index],
                f"unexpected or duplicate flight for block {index + 1}, arm {arm}")
        blocks[index][arm] = case
    for i, block in enumerate(blocks, 1):
        require(set(block) == set(arms), f"incomplete block {i}")
        cadence = {(case["step_ns"], case.get("seed")) for case in block.values()}
        require(len(cadence) == 1, f"observer cadence or seed differs within block {i}")
    return blocks


def common_tasks(names, blocks):
    matched = [i for i in range(len(names))
               if all(case["tasks"][i]["calls"] and case["tasks"][i]["active_ns"]
                      for block in blocks for case in block.values())]
    require(matched, "no common timed tasks in the complete blocks")
    return matched


def cost(task):
    return task["active_ns"] / task["calls"]


def cost_mix(block, reference, arm, matched):
    return sum(block[reference]["tasks"][i]["calls"] * cost(block[arm]["tasks"][i])
               for i in matched)


def factorial(source, expected):
    blocks = paired_blocks(source, FACTOR_ARMS, expected)
    matched = common_tasks(source["names"], blocks)

    def estimates(task=None):
        ratios = {}
        for block in blocks:
            if task is None:
                costs = {arm: cost_mix(block, "open-off", arm, matched) for arm in FACTOR_ARMS}
            else:
                costs = {arm: cost(block[arm]["tasks"][task]) for arm in FACTOR_ARMS}
            direct_open = costs["open-off"] / costs["open-on"]
            direct_sealed = costs["sealed-off"] / costs["sealed-on"]
            sealed_off = costs["open-off"] / costs["sealed-off"]
            sealed_on = costs["open-on"] / costs["sealed-on"]
            effects = {
                "direct_BL_mean": math.sqrt(direct_open * direct_sealed),
                "sealed_mean": math.sqrt(sealed_off * sealed_on),
                "direct_BL_by_sealed_interaction": direct_sealed / direct_open,
                "open-on_vs_open-off": direct_open, "sealed-on_vs_sealed-off": direct_sealed,
                "sealed-off_vs_open-off": sealed_off, "sealed-on_vs_open-on": sealed_on,
                "sealed-on_vs_open-off": costs["open-off"] / costs["sealed-on"],
            }
            for label, ratio in effects.items():
                ratios.setdefault(label, []).append(ratio)
        return ratios

    return {"fixed_mix": estimates(), "tasks": {source["names"][i]: estimates(i) for i in matched}}


def quality_check(path, names, blocks):
    retention, waiting = [], []
    for i, block in enumerate(blocks, 1):
        for arm, case in block.items():
            location = path / f"block-{i:02d}-{arm}"
            mission = read(location / "result.json")
            require(mission["valid"] and mission["exit"] == 0 and mission["max_item"] == 5,
                    f"invalid flight {location}")
            require(len(case["tasks"]) == len(names) and case["kept_ticks"] > 0 and
                    all(t["calls"] == case["kept_ticks"] for n, t in zip(names, case["tasks"], strict=True)
                        if n.endswith("*")), f"unverified fast callback invocations {location}")
            host = read(location / "vcpu.json")
            retention.append(case["kept_ticks"] / (case["observed_ticks"] + case["missed_ticks"]))
            waiting.append(host["runnable_wait_ns"] / host["wall_ns"])
    return min(retention), max(waiting)


def summarize(path, source, expected, reference, candidate):
    names = source["names"]
    blocks = paired_blocks(source, (reference, candidate), expected)
    min_retention, max_wait = quality_check(path, names, blocks)
    matched = common_tasks(names, blocks)
    ratios = [cost_mix(b, reference, reference, matched) / cost_mix(b, reference, candidate, matched)
              for b in blocks]
    coverage = min(sum(c["tasks"][i]["active_ns"] for i in matched) / sum(t["active_ns"] for t in c["tasks"])
                   for b in blocks for c in b.values())
    reference_time = sum(t["active_ns"] for b in blocks for t in b[reference]["tasks"])
    rows = []
    for i, name in enumerate(names):
        row = {"reference": reference, "candidate": candidate, "task": name,
               "included_every_pair": int(i in matched)}
        for label, arm in (("reference", reference), ("candidate", candidate)):
            cases = [b[arm]["tasks"][i] for b in blocks]
            nanoseconds = sum(t["active_ns"] for t in cases)
            calls = sum(t["calls"] for t in cases)
            if arm == reference:
                row["reference_active_time_pct"] = round(100 * nanoseconds / reference_time, 6)
            row[label + "_calls"] = calls
            row[label + "_calls_per_active_second"] = round(1e9 * calls / nanoseconds, 3) if nanoseconds else None
            row[label + "_active_ns_per_call"] = round(nanoseconds / calls, 3) if calls else None
        interval = (None, None, None)
        if i in matched:
            interval = gain(cost(b[reference]["tasks"][i]) / cost(b[candidate]["tasks"][i]) for b in blocks)
        row["throughput_gain_pct"], row["paired_t95_low_pct"], row["paired_t95_high_pct"] = interval
        rows.append(row)
    return rows, {
        "reference": reference, "candidate": candidate, "pairs": expected,
        "included_tasks": len(matched), "total_tasks": len(names), "min_matched_active_time_pct": 100 * coverage,
        "min_tick_retention_pct": 100 * min_retention, "max_runqueue_wait_pct": 100 * max_wait,
        "fixed_mix": gain(ratios), "paired_ratios": ratios,
    }


def write_factorial(path, comparisons, blocks):
    labels = {
        "direct_BL_mean": "Average direct-call effect",
        "sealed_mean": "Average sealed effect",
        "direct_BL_by_sealed_interaction": "Change in the direct-call effect under sealed replay",
    }
    lines = ["", "## Joint effects", "",
             "All four optimized arms use the ordinary direct-call-off task counts within each flight block. "
             "The interaction is the ratio of the direct-call throughput gains under sealed and ordinary replay.",
             "", "| Effect | Fixed-mix gain | 95% paired t interval |", "|---|---:|---:|"]
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["scope", "metric", "gain_pct", "paired_t95_low_pct", "paired_t95_high_pct",
                         *[f"block_{i:02d}_ratio" for i in range(1, blocks + 1)]])
        for scope, metrics in [("fixed_mix", comparisons["fixed_mix"]), *comparisons["tasks"].items()]:
            for key, ratios in metrics.items():
                mean, low, high = gain(ratios)
                writer.writerow([scope, key, mean, low, high, *[f"{ratio:.9f}" for ratio in ratios]])
                if scope == "fixed_mix" and key in labels:
                    lines.append(f"| {labels[key]} | {mean:+.2f}% | {low:+.2f}% to {high:+.2f}% |")
    return [*lines, "", f"[All fixed-mix and task-level factorial estimates]({path.name})"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--expect-blocks", type=int, choices=range(2, 32), required=True, metavar="2..31")
    parser.add_argument("--comparison", action="append", required=True, metavar="REFERENCE,CANDIDATE")
    parser.add_argument("--prefix", type=Path, required=True, help="output prefix for Markdown and CSV files")
    parser.add_argument("--factorial", action="store_true",
                        help="also compare direct-call chaining and sealed replay on common task counts")
    args = parser.parse_args()
    source = observations(args.campaign)
    rows, summaries = [], []
    for comparison in args.comparison:
        reference, candidate = comparison.split(",")
        require(reference != candidate, "comparison requires different arms")
        task_rows, summary = summarize(args.campaign, source, args.expect_blocks, reference, candidate)
        rows.extend(task_rows)
        summaries.append(summary)

    csv_path = args.prefix.with_suffix(".csv")
    md_path = args.prefix.with_suffix(".md")
    block_path = args.prefix.with_name(args.prefix.name + "-blocks.csv")
    with csv_path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    lines = ["# ArduCopter task throughput", "",
             "| Candidate | Reference | Flight pairs | Fixed-mix throughput gain | 95% paired t interval | Tasks included |",
             "|---|---|---:|---:|---:|---:|"]
    for report in summaries:
        mean, low, high = report["fixed_mix"]
        lines.append(f"| {report['candidate']} | {report['reference']} | {report['pairs']} | {mean:+.2f}% "
                     f"| {low:+.2f}% to {high:+.2f}% | {report['included_tasks']}/{report['total_tasks']} |")
    with block_path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["reference", "candidate", "block", "fixed_mix_ratio"])
        for report in summaries:
            values = ", ".join(f"{100 * (ratio - 1):+.2f}%" for ratio in report["paired_ratios"])
            for i, ratio in enumerate(report["paired_ratios"], 1):
                writer.writerow([report["reference"], report["candidate"], i, f"{ratio:.9f}"])
            lines.extend(["", f"For {report['candidate']} relative to {report['reference']}, the individual paired "
                          f"gains were {values}. The comparison covers at least {report['min_matched_active_time_pct']:.3f}% "
                          f"of callback active time and retains at least {report['min_tick_retention_pct']:.2f}% of scheduler ticks. "
                          f"Maximum vCPU run-queue delay was {report['max_runqueue_wait_pct']:.2f}% of the observation window."])
    lines.extend(["", "Each task estimate is the geometric mean of paired active-time throughput ratios. Each block "
                  "weights tasks by invocation counts in its reference flight. Intervals use Student’s t distribution "
                  "on the paired log ratios. The per-task CSV includes observed counts and marks callbacks missing "
                  "from a flight. Rare callbacks can have wide intervals. Intervals are unadjusted for multiple comparisons. "
                  f"[Per-task results]({csv_path.name}) · [Fixed-mix block ratios]({block_path.name})"])
    if args.factorial:
        # Validate every optimized arm even if the user requested only one pairwise comparison.
        blocks = paired_blocks(source, FACTOR_ARMS, args.expect_blocks)
        quality_check(args.campaign, source["names"], blocks)
        calculated = factorial(source, args.expect_blocks)
        lines.extend(write_factorial(args.prefix.with_name(args.prefix.name + "-factorial.csv"),
                                     calculated, args.expect_blocks))
    md_path.write_text("\n".join(lines) + "\n")
    print(md_path, csv_path)


if __name__ == "__main__":
    main()
