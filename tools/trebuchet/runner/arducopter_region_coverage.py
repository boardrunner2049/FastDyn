"""Attribute published private-region sources to dispatches in the original training profile."""

import argparse
import json
import subprocess
from pathlib import Path

from arducopter_bench import read, sha
from scopt.formats.supercache import decode_directory, read_region_directory


def coverage(training, elf):
    receipt = read(training / "optimization.json")
    artifact = Path(receipt["artifact_dir"])
    profile = read(training / "steady.json")
    snapshot_id = profile["snapshot_id"].removeprefix("sha256:")
    snapshot = training / "store" / "snapshots" / snapshot_id
    directory = decode_directory(read_region_directory(artifact / "cache.sc"))
    origins = {m["source_tb_offset"]: m["guest_vaddr"] for m in directory["members"]}
    roots = {r["source_tb_offset"] for r in directory["regions"]}
    entries = {u["unit"]: u for u in profile["units"]}
    by_offset = {}
    with (snapshot / "units.jsonl").open() as file:
        for line in file:
            for m in json.loads(line)["members"]:
                offset = int(m["origin"]["tb_offset"], 0)
                if offset not in origins:
                    continue
                unit = entries[m["unit"]]
                if (
                    hex(origins[offset]) not in unit["vaddrs"]
                    or unit["status"] != "exact"
                    or m["origin"]["snapshot_id"] != profile["snapshot_id"]
                    or offset in by_offset
                ):
                    raise ValueError(
                        f"training association is ambiguous for offset {offset}"
                    )
                by_offset[offset] = unit
    if by_offset.keys() != origins.keys():
        raise ValueError("a private member has no corresponding captured public TB")
    phases = {str(p["id"]): p["name"] for p in profile["phases"]}
    totals = {}
    for phase, name in phases.items():
        regular = sum(
            x["phase"][phase]["entries"]
            for x in profile["units"] + profile["profile_only"]
        )
        totals[name] = regular + profile["transient"]["x_phase"][phase]["entries"]
    if sum(totals.values()) != sum(
        r["total_dispatches"] for r in profile["collection"]["runs"]
    ):
        raise ValueError(
            "phase totals do not reconcile with the captured dispatch count"
        )
    offsets = sorted(origins)
    syms = subprocess.check_output(
        [
            "arm-none-eabi-addr2line",
            "-C",
            "-f",
            "-e",
            elf,
            *[hex(origins[o]) for o in offsets],
        ],
        text=True,
    ).splitlines()[::2]
    rows = [
        {
            "source_tb_offset": hex(o),
            "pc": hex(origins[o]),
            "symbol": s,
            "is_entry_source": o in roots,
            "unit": by_offset[o]["unit"],
            "dispatches": {
                k: by_offset[o]["phase"][p]["entries"] for p, k in phases.items()
            },
        }
        for o, s in zip(offsets, syms, strict=True)
    ]

    def counts(entry_only):
        return {
            phase: sum(
                row["dispatches"][phase]
                for row in rows
                if not entry_only or row["is_entry_source"]
            )
            for phase in totals
        }

    inline = next(p for p in receipt["passes"] if p["pass"] == "host-inline")
    helper = read(training / "helper-sites.json")
    if not helper["complete"] or helper["snapshot_id"] != profile["snapshot_id"]:
        raise ValueError(
            "helper profile is incomplete or belongs to a different snapshot"
        )
    affected = inline["affected"]
    inline_coverage = {
        "helper_profile_sha256": sha(training / "helper-sites.json"),
        "helper_profile_scope": helper["scope"],
        "profiled_calls": sum(site["count"] for site in helper["counts"]),
        "calls_at_applied_sites": inline["stats"]["selected_site_calls"],
        "static_sites_seen": inline["stats"]["sites_seen"],
        "static_sites_applied": inline["stats"]["sites_applied"],
        "affected_tbs": affected,
        "affected_tb_dispatches": {
            k: sum(entries[unit]["phase"][p]["entries"] for unit in affected)
            for p, k in phases.items()
        },
    }
    return {
        "artifact": receipt["artifact_id"],
        "runtime_id8": directory["artifact_id8"],
        "guest_sha256": sha(elf),
        "profile_id": profile["profile_id"],
        "snapshot_id": profile["snapshot_id"],
        "training_dispatches": totals,
        "unique_member_source_dispatches": counts(False),
        "unique_entry_source_dispatches": counts(True),
        "regions": len(directory["regions"]),
        "private_members": len(directory["members"]),
        "unique_member_sources": rows,
        "host_inline": inline_coverage,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("training", "elf", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    opts = parser.parse_args()
    opts.output.write_text(
        json.dumps(coverage(opts.training, opts.elf), indent=2) + "\n"
    )
