#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Replay the ordinary and grouped four-word POP across MPU changes, watchpoints and IRQs."""
import argparse
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from capstone import x86 as X

from lookup_state_catalog import captured_bindings
from multi_bl import debug_replay, run, setup_guest
from ram_returns import cli_replay
from scopt.decode.guest_symbols import load_guest_image
from scopt.decode.x86 import decoder
from scopt.formats.sc_records import write_sc
from scopt.grouped_stack_loads import GroupedLoads, _group_windows, emit_grouped_loads, group_stack_loads
from scopt.link import LinkResultV2, UnitLink, lookup_tails
from scopt.memory_bl import _bind_memory_layout
from scopt.multi_bl import MultiBL, _guest_transfer
from scopt.ram_bl import _load_paths


def fourth_word(gdb, symbols, irqs):
    regs = gdb.regs()
    assert regs[8] > 0
    irqs.append(regs[8:10])  # SysTick count and rolling interrupted-PC checksum.
    assert gdb.command("Z3,2000500c,4") == "OK"
    assert gdb.command("M20000000,4:00000000") == "OK"
    stop = gdb.command("c")
    assert stop.startswith("T05") and "rwatch:2000500c;" in stop, stop
    regs = gdb.regs()
    assert (regs[15], regs[13], regs[7]) == (symbols["source"], 0x20005000, 0)
    assert (regs[2], regs[3], regs[5]) == (77, 88, 99)
    assert gdb.command("z3,2000500c,4") == "OK"


def reject_flag_reader(source, tail, binding, last):
    paths = _load_paths(source, tail, binding, last, multiple=True, stack_return=True)
    windows = _group_windows(source, tail, binding, paths)
    # Change a real guest-register store to same-length SETE. A successful
    # later CMP sets ZF, while the preceding ADD of a stack offset need not.
    ops = decoder().disasm(source.code, 0)
    store = next(op for op in ops if windows[1][-1].address < op.address < windows[2][0].address
                 and op.mnemonic == "mov" and op.size == 4 and op.operands[0].type == X.X86_OP_MEM
                 and op.operands[0].mem.base == X.X86_REG_RBP and not op.operands[0].mem.index
                 and 0 < op.operands[0].mem.disp < 64 and op.disp_size == 1)
    code = bytearray(source.code)
    code[store.address:store.address + 4] = b"\x0f\x94\x45" + bytes((store.operands[0].mem.disp,))
    mutant = replace(source, code=bytes(code))
    assert _load_paths(mutant, tail, binding, last, multiple=True, stack_return=True)
    reasons = Counter()
    assert emit_grouped_loads(mutant, tail, binding, last, 1 << 48, reasons) is None
    assert reasons["unproved_stack_load_group"] == 1


def check(qemu, folder, *, subpage, cli):
    guest = Path(__file__).with_suffix(".S")
    elf, syms, command, env = setup_guest(folder, guest, qemu,
                                           assembler_options=("--defsym", "SUBPAGE=1") if subpage else ())
    ordinary, metadata = folder / "ordinary.sc", folder / "ordinary.scm"
    run(command(ordinary), env | {"QEMU_SC_CAPTURE": str(metadata)})
    lookup = captured_bindings(qemu, folder, elf, command, ordinary, metadata)
    src = lookup.source
    units = [u for u in src.units() if syms["source"] in u.vaddrs and u.icount == 1]
    base = MultiBL(lookup, load_guest_image(elf), frozenset(), "fixture",
                   src.header.code_address + src.run_info.tb_ret_off)
    binding = _bind_memory_layout(base, qemu, {})
    control = folder / "control.sc"
    write_sc(control, src.header, units)
    irqs, edits = [], {}
    for mode in ("control", "generic", "live_thumb"):
        cache = control
        if mode != "control":
            link = LinkResultV2(ok=True, header=src.header, units=tuple(
                UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record, u.code + u.search) for u in units))
            result = group_stack_loads(link, GroupedLoads(binding, mode == "live_thumb"))
            assert result["public_sites"], result
            edits[mode] = result["public_sites"]
            for uid in result["affected"]:
                source = src.unit(uid)
                last = _guest_transfer(source, base.image, src.header.target_page_bits, single=False, kind="multi_ram_return")
                tail, = lookup_tails(source)
                reject_flag_reader(source, tail, binding, last)
            cache = folder / (mode + ".sc")
            write_sc(cache, src.header, [(u.record, u.body) for u in link.units])
        run(command(cache), env)
        debug_replay(command(cache), env, folder, lambda gdb: fourth_word(gdb, syms, irqs))
    assert irqs[0] == irqs[1] == irqs[2]
    if cli:
        for specialize in (False, True):
            cli_replay(qemu, folder, elf, command, env, units, metadata, lookup, grouped=True, specialize=specialize)
    return {"sites": edits, "interrupts": irqs[0][0], "stacked_pc_checksum": irqs[0][1]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    parser.add_argument("--cli", action="store_true", help="also replay both artifacts produced by scopt optimize")
    args = parser.parse_args()
    for subpage in (False, True):
        with TemporaryDirectory() as tmp:
            print(json.dumps({"subpage": subpage, **check(args.qemu.resolve(strict=True), Path(tmp),
                                                          subpage=subpage, cli=args.cli)}))
