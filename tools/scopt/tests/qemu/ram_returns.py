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
from tempfile import TemporaryDirectory

from lookup_state_catalog import captured_bindings
from multi_bl import debug_replay, run, setup_guest
from scopt.analysis.return_edges import THUMB_BIT
from scopt.decode.guest_symbols import load_guest_image
from scopt.formats.enums import SiteKind
from scopt.formats.sc_records import ScRecord, write_sc
from scopt.link import LinkResultV2, UnitLink, lookup_tails
from scopt.multi_bl import MultiBL, _guest_transfer
from scopt.ram_returns import emit_ram_return, rebind_ram_returns


def watchpoint(gdb, symbols):
    assert gdb.command("Z3,20005000,4") == "OK"
    assert gdb.command("M20000000,4:00000000") == "OK"
    stop = gdb.command("c")
    assert stop.startswith("T05") and "rwatch:20005000;" in stop, stop
    regs = gdb.regs()
    assert (regs[15], regs[13], regs[7]) == (symbols["source"], 0x20005000, 0), regs
    assert gdb.command("z3,20005000,4") == "OK"


def check(qemu, folder):
    elf, symbols, command, env = setup_guest(folder, Path(__file__).with_suffix(".S"), qemu)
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
    stats = rebind_ram_returns(link, binding)
    assert stats["public_sites"], stats
    for uid in stats["affected"]:
        source = src.unit(uid)
        tail, = lookup_tails(source)
        last = _guest_transfer(source, binding.image, src.header.target_page_bits, single=False, kind="ram_return")
        assert last
        # A redirected TLB branch could enter the wrong memory path.
        # An unverified slow-helper restore address would invalidate guest faults.
        for kind in (SiteKind.LDST_FAST_JCC, SiteKind.MOVI_LDST_RA):
            site = next(row for row in source.sites if row.kind == kind)
            code = bytearray(source.code)
            code[site.field_off] ^= 1
            reasons = Counter()
            assert emit_ram_return(replace(source, code=bytes(code)), tail, binding, last,
                                   1 << 48, reasons) is None
            assert reasons["unproved_ram_return"] == 1
    write_sc(candidate, src.header, [(u.record, u.body) for u in link.units])
    for cache in (control, candidate):
        run(command(cache), env)
        debug_replay(command(cache), env, folder, lambda gdb: watchpoint(gdb, symbols))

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
    return {"bound_sites": stats["public_sites"], "observed_warm_ram": ram, "observed_slow_mmio": mmio,
            "observed_invalid_thumb_ram": even, "unpermitted_fast_paths": bad}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        print(json.dumps(check(args.qemu.resolve(strict=True), Path(tmp)), indent=2))
