#!/usr/bin/env python3
"""Identify ordinary public memory slots already chained in a regional build."""
import argparse
import json
from pathlib import Path
from struct import unpack

from scopt.formats.sc_records import SC_CODE_OFFSET
from scopt.formats.supercache import decode_directory, read_region_directory
from scopt.importer.import_cache import open_compiler_snapshot
from scopt.link import TRUSTED_ENTRY_OFFSET, lookup_tails


def affected(sidecar):
    row, = (row for row in sidecar["pipeline"] if row["pass"] == "chain-memory-bl")
    return set(row["affected"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True, help="original compiler snapshot directory")
    parser.add_argument("--public", type=Path, required=True, help="matched public-only artifact directory")
    parser.add_argument("--regional", type=Path, required=True, help="matched artifact with private regions")
    args = parser.parse_args()
    public, regional = (json.loads((p / "cache.sc.scopt.json").read_bytes())
                        for p in (args.public, args.regional))
    for name in ("input_snapshot_id", "profile_ids", "runtime_identity_id", "bundle_id"):
        if public[name] != regional[name]:
            raise ValueError(f"unmatched {name}")
    snap = open_compiler_snapshot(args.capture)
    if snap.bundle["bundle_id"] != regional["bundle_id"]:
        raise ValueError("source capture is from a different bundle")
    directory = read_region_directory(args.regional / "cache.sc")
    if not directory.trusted:
        raise ValueError("this audit expects v7 trusted member entries")
    rows = decode_directory(directory)
    missing, copies = sorted(affected(public) - affected(regional)), []
    with (args.regional / "cache.sc").open("rb") as file:
        for uid in missing:
            unit = snap.unit(uid)
            tail, = lookup_tails(unit)
            if tail.insn_idx != unit.icount - 1:
                raise ValueError(f"{uid}: expected a lookup at the last guest instruction")
            tb_off = unit.tb_offset
            if move := regional["move_map"].get(uid):
                tb_off = int(move["new_tb_offset"], 0)
            for i, member in enumerate(rows["members"]):
                if member["source_tb_offset"] != tb_off:
                    continue
                ri = member["region_index"]
                edge = next((e for e in rows["edges"] if e["source_member"] == i
                             and e["field_offset"] == tail.off + 1), None)
                target = None
                if edge:
                    dest = rows["members"][edge["target_member"]]
                    file.seek(SC_CODE_OFFSET + member["tc_offset"] + tail.off)
                    opcode, disp = unpack("<Bi", file.read(5))
                    if (opcode != 0xe9 or member["tc_offset"] + tail.off + 5 + disp !=
                            dest["tc_offset"] + TRUSTED_ENTRY_OFFSET or
                            dest["guest_vaddr"] != unit.static_exits[0].dest_vaddr):
                        raise ValueError(f"{uid}: directory and executable BL successors differ")
                    target = dest["guest_vaddr"]
                copies.append({"caller_pc": hex(unit.vaddrs[0]), "source_uid": uid,
                               "region": ri, "member": i, "region_members": rows["regions"][ri]["n_members"],
                               "region_id8": rows["regions"][ri]["region_id8"],
                               "chained_final_bl_target": hex(target) if target is not None else None})
    print(json.dumps({"capture_id": snap.snapshot_id, "public_artifact": public["output_snapshot_id"],
                      "regional_artifact": regional["output_snapshot_id"],
                      "public_sites": len(affected(public)), "regional_public_sites": len(affected(regional)),
                      "public_only_uids": missing, "private_copies": copies}, indent=2))


if __name__ == "__main__":
    main()
