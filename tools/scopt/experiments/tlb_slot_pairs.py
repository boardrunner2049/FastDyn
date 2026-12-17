"""Inventory repeated native TLB slot calculations in a captured snapshot."""

import argparse
from bisect import bisect_left
from dataclasses import asdict
import json
from pathlib import Path

from .tlb_slot_lowering import lookup_prefixes
from scopt.analysis.envlayout import envlayout_for_runtime
from scopt.analysis.hostops import build_hostops
from scopt.analysis.tlb_pairs import slot_pairs
from scopt.importer.import_cache import open_compiler_snapshot
from scopt.passes.reuse_addresses import address_entries
from scopt.validate_sym.program import program_of, world_of


def inventory(snapshot, layout, *, include_code=False):
    refs = sorted(address_entries(snapshot))
    world = world_of(snapshot, layout)
    rows = []
    for unit in snapshot.units():
        if (len(unit.ldst) < 2 or not unit.reloc.relocatable or unit.meta_status != 'ok'
                or unit.native_fragments or unit.inline_start is not None or unit.splice_applied):
            continue
        base = world.code_address + unit.tc_offset
        entries = [v - base for v in refs[bisect_left(refs, base):bisect_left(refs, base + unit.ldst_end)]]
        host = build_hostops(unit, layout, world.code_address)
        for pair in slot_pairs(unit, host, program_of(unit, world), layout, entries=entries):
            row = dict(unit=unit.uid, slot=unit.slot, **asdict(pair))
            if include_code:
                row['prefixes'] = {}
                for kind in ('guarded', 'shifted'):
                    try:
                        code = lookup_prefixes(pair, kind)
                    except ValueError:
                        continue
                    row['prefixes'][kind] = {k: v.hex() for k, v in asdict(code).items()}
            rows.append(row)
    return dict(snapshot_id=snapshot.snapshot_id, envlayout_id=layout.envlayout_id,
                total_pairs=len(rows), units_with_pairs=len({r['unit'] for r in rows}),
                with_guard_registers=sum(bool(r['saved']) and len(r['volatile']) == 2 for r in rows),
                pairs=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--include-code', action='store_true', help='emit experimental replacement prefixes')
    args = parser.parse_args()
    snapshot = open_compiler_snapshot(args.snapshot)
    bound = envlayout_for_runtime(snapshot.runtime)
    if not bound['bound']:
        parser.error('the snapshot requires its capturing executable\'s CPU layout')
    print(json.dumps(inventory(snapshot, bound['layout'], include_code=args.include_code), indent=2))


if __name__ == '__main__':
    main()
