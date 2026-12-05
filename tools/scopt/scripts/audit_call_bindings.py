#!/usr/bin/env python3
"""Revisit native-call refusals using bound capture metadata and firmware bytes."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from typing import Any

from scopt.analysis import host_calls, hostops
from scopt.decode.guest_symbols import load_guest_image, unit_guest_bytes
from scopt.decode.thumb_sem import decode_unit
from scopt.formats.enums import SiteKind
from scopt.formats.envlayout_v1 import read_envlayout
from scopt.importer.import_cache import open_compiler_snapshot


def digest(path: Path) -> str:
    """Return the content identity of an input or analysis source file."""
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def audit(args: argparse.Namespace) -> dict[str, Any]:
    """Diagnose receipt rows without modifying the capture or validating an inline."""
    snapshot = open_compiler_snapshot(args.snapshot)
    image = load_guest_image(args.elf)
    layout = read_envlayout(args.envlayout)
    receipt = json.loads(args.receipt.read_text())
    stage = receipt.get("native_stage") or receipt
    if stage.get("input_snapshot") != snapshot.snapshot_id:
        raise ValueError("receipt input_snapshot does not match the supplied snapshot")
    if image.sha256 != (snapshot.bundle or {}).get("image_hash"):
        raise ValueError("firmware ELF hash does not match the snapshot bundle")
    if layout.exe_sha256 != (snapshot.runtime or {}).get("qemu_sha256"):
        raise ValueError("envlayout executable hash does not match the snapshot runtime")
    passes = [p for p in stage.get("passes", []) if p.get("pass") == "host-inline"]
    if len(passes) != 1:
        raise ValueError("receipt must contain exactly one native host-inline pass")
    detail = passes[0]["detail"]
    detail = json.loads(detail) if isinstance(detail, str) else detail
    selected = [row for row in detail["sites"] if row["outcome"] == args.reason]
    rows, cache = [], {}
    for old in selected:
        uid, offset = old["unit"], old["call_off"]
        if uid not in cache:
            unit = snapshot.unit(uid)
            ops = hostops.build_hostops(unit, layout, snapshot.header.code_address)
            calls = host_calls.build_host_calls(
                unit, ops, snapshot.header.code_address, snapshot.header.target_page_bits)
            guest = unit_guest_bytes(unit, image)
            decoded = decode_unit(unit, guest, snapshot.header.target_page_bits)
            cache[uid] = (unit, {c.host_off: c for c in calls}, decoded)
        unit, calls, decoded = cache[uid]
        call = calls.get(offset)
        if call is None:
            raise ValueError(f"receipt site {uid}@{offset:#x} is absent from the snapshot")
        sites = [s for s in unit.sites if s.insn_off == offset and s.kind in
                 (SiteKind.HELPER_CALL, SiteKind.LDST_HELPER_CALL)]
        instruction = next((g for g in decoded or () if g.index == call.insn_idx), None)
        origin = None
        if instruction is not None:
            function = image.func_at(instruction.vaddr)
            origin = {"pc": instruction.vaddr, "bytes": instruction.raw.hex(),
                      "mnemonic": instruction.mnemonic, "operands": instruction.op_str,
                      "function": function.name if function else None,
                      "function_offset": instruction.vaddr - function.start if function else None}
        slow = (unit.ldst[call.ldst_index] if call.ldst_index is not None
                and 0 <= call.ldst_index < len(unit.ldst) else None)
        rows.append({
            "unit": uid, "call_off": offset,
            "old_outcome": old["outcome"], "old_symbol": old.get("symbol"),
            "old_nomination": old.get("nomination"), "site_calls": old.get("site_calls"),
            "capture_sites": [{"kind": s.kind.name, "aux": s.aux,
                               "insn_idx": s.insn_idx, "target": s.value,
                               "encoding": s.enc.name} for s in sites],
            "call_role": call.call_role, "binding_reason": call.reason,
            "binding_detail": call.binding_detail, "helper_id": call.helper_id,
            "helper_name": call.helper_name, "symbol": call.symbol,
            "target": call.target_abs, "native_bytes": call.original_bytes.hex(),
            "guest_pcs": call.guest_pcs, "guest_instruction": origin,
            "guest_decode_status": "matched" if instruction else "unavailable",
            "ldst": asdict(slow) if slow else None,
        })
    summary = Counter((r["old_outcome"], r["call_role"], r["binding_reason"]) for r in rows)
    return {
        "schema": "scopt.call-binding-audit/1", "snapshot_id": snapshot.snapshot_id,
        "qemu_sha256": layout.exe_sha256, "firmware_sha256": image.sha256,
        "envlayout_id": layout.envlayout_id, "receipt_sha256": digest(args.receipt),
        "analysis_sources": {m.__name__: digest(Path(m.__file__))
                             for m in (host_calls, hostops)},
        "selected_old_reason": args.reason, "rows_checked": len(rows),
        "summary": [{"old_outcome": old, "call_role": role, "binding_reason": reason,
                     "count": count} for (old, role, reason), count in sorted(
                         summary.items(), key=lambda item: str(item[0]))],
        "scope": "binding diagnosis only; not an inlining certificate or runtime validation",
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--elf", type=Path, required=True)
    parser.add_argument("--envlayout", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--reason", default="call_target_mismatch")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = audit(args)
        args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
