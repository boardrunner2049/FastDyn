#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Prove and execute both return-lookup routes, including real MMIO and precise faults."""
import argparse
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
import re
from struct import unpack_from
import subprocess
import sys
from tempfile import TemporaryDirectory

from lookup_state_catalog import captured_bindings
from multi_bl import debug_replay, run, setup_guest
from scopt.analysis.return_edges import HANDLER_BIT, THUMB_BIT
from scopt.decode.guest_symbols import load_guest_image
from scopt.formats.enums import SiteKind
from scopt.formats.sc_records import ScRecord, write_sc
from scopt.link import LinkResultV2, UnitLink, lookup_tails
from scopt.multi_bl import MultiBL, _guest_transfer
from scopt.ram_returns import emit_ram_return, rebind_multi_ram_returns, rebind_ram_returns


def watchpoint(gdb, symbols, address, multiple):
    assert gdb.command(f"Z3,{address:x},4") == "OK"
    assert gdb.command("M20000000,4:00000000") == "OK"
    stop = gdb.command("c")
    assert stop.startswith("T05") and f"rwatch:{address:x};" in stop, stop
    regs = gdb.regs()
    assert (regs[15], regs[13], regs[7]) == (symbols["source"], 0x20005000, 0), regs
    if multiple:
        assert regs[2] == (165 if address == 0x20005000 else 77), regs
    assert gdb.command(f"z3,{address:x},4") == "OK"


def cli_replay(qemu, folder, elf, command, env, units, metadata, lookup, *, grouped=False, specialize=True):
    """Import the real uninstrumented guest and replay a published CLI artifact."""
    from scopt.formats.bundle_v1 import identity_bundle
    from scopt.importer.import_cache import import_snapshot
    from scopt.helper_spec import captured_helper_spec

    def native(path):
        stat = path.stat()
        return {"path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}

    cfg = folder / "fixture.toml"
    cfg.write_text('[Machine]\nplatform="cortexm"\n[[CPU.arm]]\ncpu="cortex-m4"\n'
                   '[Memory.main]\nid="ram0"\nbase_address=0x20000000\nmemory_size="32M"\nbackend="ram"\n')
    settings = {"platform": "cortexm", "supercache_flat": False, "cpus": [
        {"cpu": "cortex-m4", "machine": "cortexm", "init_nsvtor": "0x08004000"}]}
    manifest = {"version": 1, "inputs": {"native_files": {"qemu": native(qemu), "firmware": native(elf)},
                                         "content_files": {}, "settings": settings}}
    manifest_file = folder / "manifest.json"
    manifest_file.write_text(json.dumps(manifest))
    # Keep the original records and helper/restore metadata. A sparse
    # ordinary cache leaves space between public records for linker growth.
    from scopt.formats.scm_v1 import EndChunk, TbChunk, make_scm, read_scm, write_scm

    ordinary = folder / "cli-source.sc"
    write_sc(ordinary, lookup.source.header, units)
    capture = read_scm(metadata)
    slots = {u.slot: n for n, u in enumerate(units)}
    chunks = []
    for chunk in capture.chunks:
        body = chunk.body
        if isinstance(body, TbChunk):
            if body.slot not in slots:
                continue
            slot = slots[body.slot]
            assert body.record == units[slot].record
            body = replace(body, slot=slot)
        if isinstance(body, EndChunk):
            body = replace(body, committed=len(slots))
        chunks.append((chunk.type, body))
    metadata = folder / "cli-source.scm"
    write_scm(metadata, make_scm(chunks, capture.header))
    src = import_snapshot(sc=str(ordinary), scms=[str(metadata)], firmware=str(elf),
                          store=folder / "cli-input", manifest=str(manifest_file),
                          bundle=identity_bundle(cfg, manifest), runtime_identity=lookup.source.runtime)
    args = [sys.executable, "-m", "scopt", "optimize", str(src.store_dir), "--pipeline", "b3",
            "--b3", "--qemu", str(qemu), "--elf", str(elf), "--store", str(folder / "outputs"),
            "--semantic-exe", lookup.source.runtime["qemu_sha256"],
            "--json"]
    if not grouped:
        args.append("--lookup-ram-returns")
    if specialize:
        args.append("--lookup-multi-ram-returns")
    if grouped:
        args.append("--group-stack-loads")
    if captured_helper_spec(lookup.source.run_info):
        args.append("--helper-spec")
    result = subprocess.run(args, stdout=subprocess.PIPE, text=True, check=True)
    receipt = json.loads(result.stdout)
    name = "group_stack_loads" if grouped else "lookup_multi_ram_returns"
    assert receipt["status"] == "published" and receipt[name]["n_edits"] > 0, receipt
    if grouped:
        assert receipt[name]["stats"]["live_thumb"] == specialize
    cache = Path(receipt["artifact_dir"]) / "cache.sc"
    if not grouped:
        assert receipt["lookup_ram_returns"]["n_edits"] == 0
    from scopt.formats.sc_records import sparse_copy
    disposable = folder / "cli-disposable.sc"
    sparse_copy(cache, disposable)
    run(command(disposable), env)
    return receipt[name]["n_edits"]


def check(qemu, folder, *, multiple=False, cli=False):
    elf, symbols, command, env = setup_guest(folder, Path(__file__).with_suffix(".S"), qemu,
                                              assembler_options=("--defsym", "MULTI_RAM=1") if multiple else ())
    initial, scm = folder / "initial.sc", folder / "initial.scm"
    run(command(initial), env | {"QEMU_SC_CAPTURE": str(scm)})
    lookup = captured_bindings(qemu, folder, elf, command, initial, scm)
    src = lookup.source
    # A sparse fixture leaves room to exercise in-place installation on the
    # captured source; every omitted TB can be translated normally on demand.
    units = [u for u in src.units() if symbols["source"] in u.vaddrs and u.icount == 1]
    assert units
    control, candidate = folder / "control.sc", folder / "candidate.sc"
    write_sc(control, src.header, [(u.record, u.code + u.search) for u in units])
    link = LinkResultV2(ok=True, header=src.header, units=tuple(
        UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record, u.code + u.search) for u in units))
    binding = MultiBL(lookup, load_guest_image(elf), frozenset(), "direct_fixture",
                      src.header.code_address + src.run_info.tb_ret_off)
    apply, other = ((rebind_multi_ram_returns, rebind_ram_returns) if multiple
                    else (rebind_ram_returns, rebind_multi_ram_returns))
    assert other(link, binding)["public_sites"] == 0
    stats = apply(link, binding)
    if multiple:
        handler = {u.uid for u in units if u.key.cs_base & HANDLER_BIT}
        assert handler and handler.isdisjoint(stats["affected"])

    assert stats["public_sites"], stats
    for uid in stats["affected"]:
        source = src.unit(uid)
        tail, = lookup_tails(source)
        last = _guest_transfer(source, binding.image, src.header.target_page_bits, single=False,
                               kind="multi_ram_return" if multiple else "ram_return")
        assert last
        # A redirected TLB branch could enter the wrong memory path.
        # An unverified slow-helper restore address would invalidate guest faults.
        for site in source.sites:
            if site.kind not in (SiteKind.LDST_FAST_JCC, SiteKind.MOVI_LDST_RA, SiteKind.LDST_RET_JMP):
                continue
            code = bytearray(source.code)
            code[site.field_off] ^= 1
            reasons = Counter()
            assert emit_ram_return(replace(source, code=bytes(code)), tail, binding, last,
                                   1 << 48, reasons, multiple=multiple) is None
            assert reasons["unproved_ram_return"] == 1
    write_sc(candidate, src.header, [(u.record, u.body) for u in link.units])
    for cache in (control, candidate):
        run(command(cache), env)
        addresses = (0x20005000, 0x20005004) if multiple else (0x20005000,)
        for address in addresses:
            debug_replay(command(cache), env, folder, lambda gdb: watchpoint(gdb, symbols, address, multiple))

    script = ["set pagination off", "set confirm off", "set disable-randomization on", "break main", "run",
              "set $ram=0", "set $mmio=0", "set $even=0", "set $bad=0"]
    for out in link.units:
        if out.uid not in stats["affected"]:
            continue
        unit = src.unit(out.uid)
        tail, = lookup_tails(unit)
        rec = ScRecord.from_bytes(out.record)
        body = out.body[:rec.tc_size]
        tc = src.header.code_address + rec.tc_offset
        cold = len(unit.code) + tail.off - unit.ldst[0].raddr_off
        slot = tail.off + 9 + unpack_from("<i", body, tail.off + 5)[0]
        generic = cold + 9 + unpack_from("<i", body, cold + 5)[0]
        wrapper = lookup.wrappers[unit.key.flags, unit.key.cs_base & ~THUMB_BIT, True][0]
        assert unpack_from("<Q", body, slot)[0] == wrapper and generic == tail.pool_slot_off
        assert unpack_from("<Q", body, generic)[0] == lookup.helper
        r7 = lookup.layout.field("regs[7]").off
        for at, is_cold in ((tail.off + 3, False), (cold + 3, True)):
            script.extend((f"hbreak *{tc + at:#x}", "commands", "silent",
                           f"set $phase=*(unsigned int*)($rbp+{r7})"))
            if is_cold:
                script.extend(("if $phase==1", "set $mmio=$mmio+1", "end"))
            else:
                script.extend(("if $phase==0", "set $ram=$ram+1", "end",
                               "if $phase==1 || $phase==3", "set $bad=$bad+1", "end",
                               "if $phase==2", "set $even=$even+1", "end"))
            script.extend(("continue", "end"))
    script.extend(("continue", 'printf "SCOPT-RAM-RETURN %u %u %u %u\\n",$ram,$mmio,$even,$bad'))
    path = folder / "observe.gdb"
    path.write_text("\n".join(script) + "\n")
    cmd = ["gdb", "-q", "-nx", "-batch", "-x", path, "--args", *command(candidate)[3:]]
    proc = subprocess.run(cmd, env=env, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, check=True, timeout=40)
    match = re.search(r"^SCOPT-RAM-RETURN (\d+) (\d+) (\d+) (\d+)$", proc.stdout, re.M)
    assert match and "scopt-multi-bl-pass" in proc.stdout, proc.stdout
    ram, mmio, even, bad = map(int, match.groups())
    assert ram >= 62 and mmio == 1 and even == 1 and bad == 0, match.groups()
    published = cli_replay(qemu, folder, elf, command, env, units, scm, lookup) if cli else None
    return {"cli_sites": published, "bound_sites": stats["public_sites"], "observed_warm_ram": ram, "observed_slow_mmio": mmio,
            "observed_invalid_thumb_ram": even, "unpermitted_fast_paths": bad}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    parser.add_argument("--multi", action="store_true", help="exercise the multi-register stack return option")
    parser.add_argument("--cli", action="store_true", help="also import and replay through scopt optimize")
    args = parser.parse_args()
    if args.cli and not args.multi:
        parser.error("--cli requires --multi")
    with TemporaryDirectory() as tmp:
        print(json.dumps(check(args.qemu.resolve(strict=True), Path(tmp), multiple=args.multi, cli=args.cli), indent=2))
