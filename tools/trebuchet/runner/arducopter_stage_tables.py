"""Export the observations, per-task changes, and supporting clocks for a flight cohort."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import random
from statistics import fmean

from arducopter_task_report import paired


def read(path):
    return json.loads(path.read_bytes())


def write(path, obj):
    path.write_text(json.dumps(obj, indent=2) + "\n")


def table(path, rows):
    with path.open("w") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def compiler(training, out):
    path = training / "optimization.json"
    receipt = read(path)
    artifact = Path(receipt["artifact_dir"])
    emitted = read(artifact / "compile-receipt.json")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    passes = [{"pass": p["pass"], "outcome": p["outcome"], "reason": p.get("reason"), "params": p["params"],
               "stats": {k: v for k, v in p["stats"].items() if k in
                         ("sites_seen", "sites_applied", "emitted_growth_bytes", "whopr_partitions",
                          "private_regions", "whopr_workers", "candidates") and isinstance(v, (int, float))}}
              for p in receipt["passes"]]
    write(out / "compiler.json", {"receipt_sha256": digest, "artifact_id": receipt["artifact_id"],
          "o4": receipt["o4"], "status": receipt["status"], "downgraded": receipt["downgraded"],
          "convergence_status": receipt["convergence"].get("status"),
          "native_convergence_status": (receipt.get("native_stage") or {}).get("convergence", {}).get("status"),
          "warm_baseline_sha256": receipt["warm_baseline_sha256"],
          "emitted_regions": emitted["firmware_regions"], "passes": passes,
          "mission_qualification": read(training / "optimized-flight/result.json"),
          "qualification_restore": read(training / "optimized-flight/restore.json")})


def archive(root, out):
    plan, summary = read(root / "plan.json"), read(root / "summary.json")
    names, matched = summary["names"], summary["matched"]
    labels = list(summary["block_throughput_ratios"])
    modes = plan.get("modes", {"fastdyn": "plain", "firmbolt": "plain", "warm": "warm", "scopt": "open", "full": "open"})
    reference = plan.get("reference", "fastdyn")
    cache_ids = {}
    blocks = summary["blocks"]
    if blocks != len(plan["orders"]) or set(labels) != set(plan["guest_sha256"]):
        raise ValueError("incomplete or unbalanced campaign")
    out.mkdir(parents=True, exist_ok=True)
    raw, captures, comparands = [], {}, []
    for b in range(blocks):
        group = {}
        for arm in plan["orders"][b]:
            trial = root / f"b{b+1}-{arm}"
            mission, tasks, vcpu, observation = [read(trial / f"{k}.json") for k in
                                                  ("result", "tasks", "vcpu", "observation")]
            if (not mission["valid"] or mission["max_item"] != 5 or observation["names"] != names or
                    len(tasks["tasks"]) != len(names) or observation["guest_sha256"] != plan["guest_sha256"][arm]
                    or observation["mode"] != modes[arm] or observation["cpu_affinity"] != plan["affinity"]
                    or observation["observer_cpu"] != plan["observer_cpu"]
                    or observation["contract"]["qemu_sha256"] != plan["qemu_sha256_by_arm"][arm]):
                raise ValueError(f"unqualified flight {trial}")
            restored = read(trial / "restore.json") if (trial / "restore.json").exists() else {}
            rw = observation["mode"] in {"open", "warm"}
            if rw and (not restored.get("records_validated") or not restored["all"]["attempted"]):
                raise ValueError(f"missing warm restore in {trial}")
            if rw:
                expected_hashing = observation["mode"] == "warm"
                if (restored["immutable_firmware"] == expected_hashing
                        or bool(restored["guest_hash_checks"]) != expected_hashing):
                    raise ValueError(f"unexpected firmware verification policy in {trial}")
                identity = observation["cache_sha256"]
                if not identity or cache_ids.setdefault(arm, identity) != identity:
                    raise ValueError(f"cache identity changed in {trial}")
            captures[trial.name] = {"mission": mission, "tasks": tasks, "vcpu": vcpu,
                "observation": observation, "restore": restored}
            assigned = sum(t["active_ns"] for t in tasks["tasks"])
            active = sum(tasks["tasks"][i]["active_ns"] for i in matched)
            raw.append({"block": b+1, "arm": arm, "position": plan["orders"][b].index(arm)+1,
                "scheduler_callbacks": len(names), "matched_callbacks": len(matched),
                "matched_fraction_of_task_time": active / assigned,
                "kept_tick_fraction": tasks["kept_ticks"] / (tasks["observed_ticks"] + tasks["missed_ticks"]),
                "sampled_vcpu_fraction": tasks["runnable_ns"] / tasks["window_ns"],
                "kernel_vcpu_fraction": (vcpu["running_ns"] + vcpu["runnable_wait_ns"]) / vcpu["wall_ns"],
                "runqueue_wait_ns": vcpu["runnable_wait_ns"], "vcpu_running_ns": vcpu["running_ns"],
                "observed_window_ns": tasks["window_ns"], "assigned_task_ns": assigned,
                "launch_to_landing_s": mission["launch_landing"], "start_to_landing_s": mission["start_landing"],
                "max_altitude_m": mission["max_alt"], "last_waypoint": mission["max_item"],
                "records_validated": restored.get("records_validated", 0),
                "restoration_attempts": restored.get("all", {}).get("attempted", 0)})
            group[arm] = tasks["tasks"]
        comparands.append(group)
    task_rows = []
    rng = random.Random(20261205)
    draws = [rng.choices(range(blocks), k=blocks) for _ in range(10000)]
    for arm in labels:
        if arm == reference:
            continue
        for i in matched:
            pairs = [(b[reference][i], b[arm][i]) for b in comparands]
            ratios = [(ref["active_ns"] / ref["calls"]) / (curr["active_ns"] / curr["calls"])
                      for ref, curr in pairs]
            delta = paired(ratios, draws)
            weighted_difference = fmean((curr["active_ns"] / curr["calls"]) * ref["calls"] - ref["active_ns"]
                                        for ref, curr in pairs)
            task_rows.append({"arm": arm, "index": i, "task": names[i], "change_pct": delta["percent"],
                "lower95_pct": delta["ci95"][0], "upper95_pct": delta["ci95"][1],
                "mean_fixed_calls_extra_ms": weighted_difference / 1e6,
                "reference_calls": sum(x["calls"] for x, _ in pairs), "candidate_calls": sum(x["calls"] for _, x in pairs),
                "reference_samples": sum(x["samples"] for x, _ in pairs), "candidate_samples": sum(x["samples"] for _, x in pairs)})
    secondary = {}
    for arm in labels:
        if arm == reference:
            continue
        ratios = summary["block_throughput_ratios"][arm]
        times = {k: [sample for sample in raw if sample["arm"] == k] for k in [reference, arm]}
        secondary[arm] = {"fixed_callback_throughput": paired(ratios, draws)}
        for key in ("vcpu_running_ns", "start_to_landing_s", "launch_to_landing_s"):
            changes = [right[key] / left[key] for left, right in zip(times[reference], times[arm], strict=True)]
            secondary[arm][key + "_change"] = paired(changes, draws)
    table(out / "flights.csv", raw)
    table(out / "task-comparisons.csv", task_rows)
    for name, obj in (("plan", plan), ("summary", summary), ("observations", captures), ("secondary", secondary)):
        write(out / f"{name}.json", obj)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--training", type=Path, help="qualified O4 training directory for compact compiler evidence")
    args = parser.parse_args()
    archive(args.root, args.out)
    if args.training:
        compiler(args.training, args.out)
