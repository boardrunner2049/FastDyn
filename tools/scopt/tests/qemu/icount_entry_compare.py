#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check Cortex-M4 budget, interrupts, faults and restored entry encodings."""
import argparse
import json
import tempfile
from pathlib import Path

from multi_bl import interrupt_state, run, setup_guest
from scopt.decode.x86 import sweep
from scopt.formats.sc_records import write_sc
from scopt.importer.import_cache import import_snapshot
from scopt.link import LinkResultV2, UnitLink
from scopt.o4_icount import PublicIcount, rewrite_public_icount


def exercise(folder, binary, arm):
    folder.mkdir()
    source = Path(__file__).with_name("multi_bl.S")
    elf, symbols, command, environment = setup_guest(folder, source, binary)
    cache, scm = folder / "capture.sc", folder / "capture.scm"
    trace = folder / "cold.trace"
    run(command(cache) + ["-d", "exec,cpu", "-D", trace],
        environment | {"QEMU_SC_CAPTURE": str(scm)})
    state = interrupt_state(trace.read_text(), symbols["memfault"])
    snapshot = import_snapshot(sc=str(cache), scms=[str(scm)], firmware=elf).snapshot
    shapes = []
    for unit in snapshot.units():
        if unit.vaddrs and unit.vaddrs[0] == symbols["source"]:
            shapes.append([i.mnemonic for i in sweep(unit.code, 0, unit.insn0_start)])
    expected = ["movzx", "movzx"] if arm == "compare" else ["mov"]
    assert any(s[:len(expected)] == expected and "jl" in s for s in shapes), shapes
    warm = folder / "warm.trace"
    run(command(cache) + ["-d", "exec,cpu", "-D", warm], environment)
    assert interrupt_state(warm.read_text(), symbols["memfault"]) == state
    result = {"interrupts": state[0], "stacked_pc_checksum": state[1]}
    if arm == "original":
        link = LinkResultV2(ok=True, header=snapshot.header,
                            units=tuple(UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset,
                                                 u.record, u.code + u.search) for u in snapshot.units()))
        result["rewritten_public_entries"] = rewrite_public_icount(link, PublicIcount(snapshot))["public_sites"]
        assert result["rewritten_public_entries"] > 0
        edited, trace = folder / "edited.sc", folder / "sfb.trace"
        write_sc(edited, snapshot.header, ((u.record, u.body) for u in link.units))
        run(command(edited) + ["-d", "exec,cpu", "-D", trace], environment)
        assert interrupt_state(trace.read_text(), symbols["memfault"]) == state
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("compare", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        a = exercise(root / "original", args.original.resolve(), "original")
        b = exercise(root / "compare", args.compare.resolve(), "compare")
        assert a["interrupts"] > 1 and all(a[k] == v for k, v in b.items())
        print(json.dumps(a, sort_keys=True))


if __name__ == "__main__":
    main()
