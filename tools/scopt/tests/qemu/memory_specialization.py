#!/usr/bin/env python3
"""Capture once, specialize memory BLs, replay, and reject later MPU/debug use.

Run from tools/scopt: python tests/qemu/memory_specialization.py QEMU --out DIR
Requires Arm binutils, GDB with QEMU DWARF, and permission to disable ASLR.
"""

from __future__ import annotations

from dataclasses import replace
import argparse
import json
from pathlib import Path
import subprocess

from scopt.formats.sc_records import read_sc
from scopt.link import LinkResultV2, UnitLink
from scopt.importer.import_cache import import_snapshot
from scopt.memory_bl import _bind_memory_layout, chain_memory_public
from scopt.memory_bl_contract import has_memory_contract, reviewed_elf_helpers
from scopt.memory_specialization import FEATURE, specialize_cache
from scopt.validate import write_b3_files

from multi_bl import captured_fixture, run, setup_guest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--no-icount", action="store_true")
    parser.add_argument("--ordinary", action="store_true", help="use ordinary PC-relative captures")
    parser.add_argument("--cpu", choices=("cortex-m3", "cortex-m4"), default="cortex-m4")
    parser.add_argument("--private-frontier", action="store_true", help="exercise a trusted region with a terminal memory caller")
    args = parser.parse_args()
    if args.private_frontier and not (args.no_icount and args.ordinary):
        parser.error("--private-frontier requires --no-icount --ordinary")
    exe, root = args.qemu.resolve(strict=True), args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    elf, syms, command, env = setup_guest(root, Path(__file__).with_name("memory_bl.S"), exe,
                                        assembler_options=("--defsym", "MEMORY_SPECIALIZED=1",
                                                           * (("--defsym", "NO_ICOUNT=1") if args.no_icount else ()),
                                                           * (("--defsym", "PRIVATE_FRONTIER=1") if args.private_frontier else ())))
    if args.ordinary:
        env = {k: v for k, v in env.items() if not k.startswith("QEMU_SCOPT_SEALED_")}
    original_command = command
    def command(cache):
        argv = original_command(cache)
        argv[argv.index("-cpu") + 1] = args.cpu
        if args.no_icount:
            pos = argv.index("-icount")
            del argv[pos:pos + 2]
        return argv
    cache, scm = root / "capture.sc", root / "capture.scm"
    run(command(cache), env | {"QEMU_SC_CAPTURE": str(scm)})
    source, units, multi = captured_fixture(cache, scm, syms, elf, exe)
    multi.lookup.cpu_model = args.cpu
    assert has_memory_contract(exe, multi.lookup)
    contract = specialize_cache(multi.source, multi.lookup.cpu_model, multi.lookup.layout)
    binding = _bind_memory_layout(multi, exe, reviewed_elf_helpers(exe, multi.lookup),
                                 specialization=contract)
    link = LinkResultV2(ok=True, header=multi.source.header, units=tuple(
        UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record, u.code + u.search) for u in units))
    frontier = None
    if args.private_frontier:
        from scopt.analysis.firmware_calls import discover_firmware_calls
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from tests.synth.firmware_regions import build_firmware_region
        from scopt.guard import GuardOffsets
        from scopt.link import B3Plan, NativeLinkerV2, TRUSTED_ENTRY_OFFSET
        from scopt.private_memory_bl import link_private_frontier

        calls = discover_firmware_calls(multi.source, multi.image)
        root_call, = (c for c in calls.calls if c.insn_vaddr == syms["frontier_gate"])
        assert root_call.eligible, root_call
        region = build_firmware_region(multi.source, multi.image, calls, root_call)
        region = replace(region, trusted=True, trusted_entry_offset=TRUSTED_ENTRY_OFFSET)
        plan = B3Plan(firmware_regions=(region,), force_semantic_table=True)
        def relink(proposed):
            linked = NativeLinkerV2(rom_snapshot, proposed, derive_captures=False,
                                    offsets=GuardOffsets.from_layout(multi.lookup.layout)).link()
            assert linked.ok, linked.failures
            return linked
        # The raw snapshot has no FastDyn machine bundle. Bind the planner's
        # return guard to the CPU used by the launched fixture.
        # Trusted SC7 assumes immutable guest code. This guest also modifies
        # an executable SRAM word. Leave both SRAM translations to ordinary TCG.
        rom_units = tuple(u for u in units if all(0x08000000 <= pc < 0x10000000 for pc in u.vaddrs))
        rom_snapshot = replace(multi.source, _units=rom_units, bundle={"target": {"cpu": args.cpu}})
        before = relink(plan)
        assert source.uid not in chain_memory_public(replace(before), binding)["affected"]
        _, link, frontier = link_private_frontier(plan, before, binding, relink)
        assert {s["uid"] for s in frontier["sites"]} == {source.uid}, frontier
        assert frontier["incoming_edges"], frontier
    stats = chain_memory_public(link, binding)
    assert source.uid in stats["affected"], stats
    artifact = root / "artifact"
    write_b3_files(artifact, multi.source, link)
    published = artifact / "cache.sc"
    assert read_sc(published).header.reserved & FEATURE
    restore = root / "restore.json"
    trace = root / "warm.trace"
    run(command(published) + ["-d", "exec", "-D", str(trace)],
        env | {"QEMU_SC_RESTORE_STATS": str(restore), "QEMU_SC_V7_STATS": str(root / "v7.json")})
    assert json.loads(restore.read_bytes())["direct_bl_links_installed"] > 0
    if args.private_frontier:
        assert json.loads((root / "v7.json").read_bytes())["trusted_region_activations"] > 0
    from scopt.formats.sc_records import ScRecord

    emitted, = (unit for unit in link.units if unit.uid == source.uid)
    source_host = multi.source.header.code_address + ScRecord.from_bytes(emitted.record).tc_offset
    assert f"Linking TBs {source_host:#x} index 0 ->" in trace.read_text()
    retired_cache, retired_scm = root / "retired.sc", root / "retired.scm"
    run(command(retired_cache) + ["-device", "loader,addr=0x20000004,data=2,data-len=4"],
        env | {"QEMU_SC_CAPTURE": str(retired_scm)} |
        ({} if args.ordinary else {"QEMU_SCOPT_SEALED_TRACE": str(root / "retired.coverage")}))
    retired = import_snapshot(sc=str(retired_cache), scms=[str(retired_scm)], firmware=elf).snapshot
    assert retired.execution_history["observed"] & 1
    try:
        specialize_cache(retired, multi.lookup.cpu_model, multi.lookup.layout)
    except ValueError as error:
        assert "mpu" in str(error)
    else:
        raise AssertionError("MPU enable then disable lost its sticky history")
    # Both runs use the same guest ELF. Only the input word chooses MPU use.
    for name, extra in (
        ("mpu_after_warm_chain", ["-device", "loader,addr=0x20000004,data=1,data-len=4"]),
        ("debugger", ["-gdb", f"unix:{root / 'debug.sock'},server=on,wait=off"]),
    ):
        result = subprocess.run(command(published) + extra, env=env, capture_output=True, timeout=20)
        output = result.stdout + result.stderr
        (root / f"{name}.log").write_bytes(output)
        assert result.returncode != 0 and b"memory specialization violated" in output, output
    (root / "result.json").write_text(json.dumps({"status": "passed", "contract": contract.receipt(),
                                                 "chaining": stats, "private_frontier": frontier}, indent=2) + "\n")
    print("Passed cache-wide admission, warm memory BL replay, MPU activation and debugger rejection")


if __name__ == "__main__":
    main()
