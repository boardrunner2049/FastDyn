"""Export a deduplicated application census and compact measured evidence."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import json
from pathlib import Path
import re
import statistics


GOOD = {"workload_observed", "mission_completed", "operation_completed"}
FAILURE = re.compile(r"ASSERTION FAIL|FAILED ASSERTION|Assertion failed|FATAL ERROR|Kernel panic")


def summarize(cases: dict, runs: list[dict]) -> tuple[dict, list[dict]]:
    """Use the last declared campaign for each application, never its best result."""
    rows = []
    for key, case in sorted(cases.items()):
        active = [r for r in runs if (r["family"], r["application"]) == key and r["primary"]]
        good = [r for r in active if r["validated_status"] in GOOD]
        status = ("exercised" if active and len(good) == len(active) else
                  "partially_exercised" if good else "unverified" if active else "not_run")
        entries = defaultdict(list)
        for run in good:
            for entry, count in zip(run["manifest"]["entries"], run["counts"]["entries"]):
                entries[entry["symbol"], entry["layer"], entry["kind"]].append(count)
        profiles = []
        for (symbol, layer, kind), values in sorted(entries.items()):
            metrics = {}
            for metric in ("calls", "requested_bytes", "under_4k", "at_4k", "over_4k",
                           "zero", "unknown_size", "size_overflow", "max_request",
                           "projected_payload_if_success"):
                samples = [value[metric] for value in values]
                metrics[metric] = dict(median=statistics.median(samples), min=min(samples), max=max(samples))
            profiles.append(dict(symbol=symbol, layer=layer, kind=kind, repetitions=len(values), **metrics))
        alloc = [p for p in profiles if p["kind"] in {"allocate", "calloc", "realloc"}]
        busiest = max(alloc, key=lambda p: p["calls"]["median"], default=None)
        rows.append(dict(family=key[0], application=key[1], cohort=case["cohort"],
                         status=status, attempted_runs=len(active), verified_runs=len(good),
                         binary_sha256=case.get("binary_sha256"), primary_campaign=case["campaign"],
                         busiest_entry=busiest["symbol"] if busiest else None,
                         busiest_entry_calls=busiest["calls"]["median"] if busiest else None,
                         has_observed_allocation=any(p["calls"]["max"] > 0 for p in alloc),
                         entries=profiles))
    families = {}
    for family in sorted({c[0] for c in cases}):
        group = [r for r in rows if r["family"] == family]
        selected = [c for k, c in cases.items() if k[0] == family]
        families[family] = dict(
            selected_application_or_component_directories=len(selected),
            distinct_firmware_hashes=len({c["binary_sha256"] for c in selected if c.get("binary_sha256")}),
            statuses=dict(Counter(r["status"] for r in group)),
            exercised_with_observed_allocation=sum(r["status"] == "exercised" and r["has_observed_allocation"]
                                                    for r in group))
    result = dict(schema="fastdyn.heap_expanded_summary/1", families=families,
                  application_statuses=dict(Counter(r["status"] for r in rows)),
                  raw_runs=len(runs), primary_runs=sum(r["primary"] for r in runs),
                  primary_statuses=dict(Counter(r["validated_status"] for r in runs if r["primary"])),
                  distinct_firmware_hashes=len({c["binary_sha256"] for c in cases.values()
                                               if c.get("binary_sha256")}),
                  independent_product_families=sorted({c["project"] for c in cases.values() if c.get("project")}),
                  interpretation="entry attempts only; nested APIs are separate; no success/lifetime or sanitizer RSS claim")
    return result, rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--campaign", nargs=3, action="append", default=[], metavar=("NAME", "INVENTORY", "RUNS"))
    parser.add_argument("--products", nargs=2, action="append", default=[], metavar=("NAME", "RUNS"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    cases, runs, metadata = {}, [], []
    for name, inventory, directory in args.campaign:
        source = json.loads(Path(inventory).read_text())
        current = {}
        for case in source["applications"]:
            key = case["family"], case["application"]
            current[case["application"]] = case
            cases[key] = {k: v for k, v in case.items() if k not in {"binary", "log", "command"}}
            cases[key]["campaign"] = name
        for line in (Path(directory) / "runs.jsonl").read_text().splitlines():
            row = json.loads(line)
            row.update(campaign=name, family=current[row["application"]]["family"],
                       validated_status=row["status"])
            # Retain the original status as well as this stricter post-run validation.
            serial = Path(row["artifact"]) / "guest.log"
            if serial.exists() and FAILURE.search(serial.read_text(errors="replace")):
                row["validated_status"] = "guest_failure"
            row["artifact"] = name + "/" + Path(row["artifact"]).name
            runs.append(row)
        meta = json.loads((Path(directory) / "metadata.json").read_text())
        metadata.append(dict(name=name, run=meta, sources={k: source[k] for k in
                        ("source_revision", "source_revisions", "revision", "selection") if k in source},
                        inventory_sha256=hashlib.sha256(Path(inventory).read_bytes()).hexdigest()))
    for name, directory in args.products:
        for line in (Path(directory) / "runs.jsonl").read_text().splitlines():
            row = json.loads(line)
            key = row["rtos"], row["application"]
            cases[key] = dict(application=row["application"], family=row["rtos"],
                              cohort=row["cohort"], project=row["project"], campaign=name,
                              binary_sha256=row["firmware_sha256"], build_status="existing_repository_firmware")
            row.update(campaign=name, family=row["rtos"], validated_status=row["status"])
            row["artifact"] = name + "/" + Path(row["artifact"]).name
            runs.append(row)
        metadata.append(dict(name=name, run=json.loads((Path(directory) / "metadata.json").read_text())))
    for row in runs:
        row["primary"] = cases[row["family"], row["application"]]["campaign"] == row["campaign"]
    summary, applications = summarize(cases, runs)
    for name, data in [("summary", summary), ("applications", applications),
                       ("inventory", list(cases.values())), ("metadata", metadata)]:
        (args.output / f"{name}.json").write_text(json.dumps(data, indent=2) + "\n")
    with (args.output / "runs.jsonl.gz").open("wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as stream:
            for row in runs:
                stream.write((json.dumps(row, sort_keys=True) + "\n").encode())
    with (args.output / "entries.csv").open("w", newline="") as stream:
        fields = ["family", "application", "status", "symbol", "layer", "kind", "repetitions",
                  "calls_median", "calls_min", "calls_max", "under_4k_median", "over_4k_median",
                  "requested_bytes_median", "projected_payload_if_success_median"]
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        for app in applications:
            for entry in app["entries"]:
                row = {k: app[k] for k in ("family", "application", "status")}
                row.update({k: entry[k] for k in ("symbol", "layer", "kind", "repetitions")})
                for field in fields[7:]:
                    metric, stat = field.rsplit("_", 1)
                    row[field] = entry[metric][stat]
                writer.writerow(row)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
