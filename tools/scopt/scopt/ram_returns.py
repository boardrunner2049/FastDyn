"""Reuse a proven ARM translation context on the existing RAM path of stack returns."""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from struct import pack

from .analysis.b3_inputs import resolve_for_snapshot
from .analysis.return_edges import THUMB_BIT
from .decode.search import decode_search, encode_search, is_pcrel, unwind
from .formats.sc_records import ScRecord
from .link import relocate_unit
from .multi_bl import MultiBL, NO_JUMP, _chain_public, _may_redirect
from .ram_bl import _load_paths


def prepare_ram_returns(lookup, *, elf=None, prep=None, option="--lookup-ram-returns", require_wrappers=True):
    source = lookup.source
    image, plan = resolve_for_snapshot(source, elf=elf, prep=prep)
    if image is None or not plan.modifiers_known or plan.virtuals_status not in {"absent", "empty", "verified"}:
        raise ValueError(f"{option} requires the capture-matched guest ELF and patch plan")
    ri = source.run_info
    if (not ri or not 0 < ri.tb_ret_off < source.header.prologue_end or ri.code_address != source.header.code_address
            or ri.runtime_signature != source.header.runtime_signature):
        raise ValueError(f"{option} requires the capture-matched TCG dispatcher")
    if require_wrappers and not any(key[2] for key in lookup.wrappers):
        raise ValueError(f"{option} requires an authenticated live-Thumb lookup wrapper")
    modifiers = frozenset(item.vaddr for item in plan.entries if _may_redirect(item))
    return MultiBL(lookup, image, modifiers, "live_thumb_lookup", ri.code_address + ri.tb_ret_off)


def emit_ram_return(unit, tail, binding, last, limit, reasons, *, new_tb=None, multiple=False):
    key = (unit.key.flags, unit.key.cs_base & ~THUMB_BIT, True)
    wrapper = binding.lookup.wrappers.get(key)
    if wrapper is None:
        reasons["missing_live_thumb_wrapper"] += 1
        return None
    paths = _load_paths(unit, tail, binding, last, stack_return=True, multiple=multiple)
    if paths is None:
        reasons["unproved_ram_return"] += 1
        return None
    old = ScRecord.from_bytes(unit.record)
    if old.jmp_insn_offset != (NO_JUMP, NO_JUMP) or old.jmp_reset_offset != (NO_JUMP, NO_JUMP):
        reasons["occupied_jump_slot"] += 1
        return None

    moved = relocate_unit(unit, old.tb_offset if new_tb is None else new_tb)
    rec = ScRecord.from_bytes(moved.record)
    tc = binding.source.header.code_address + rec.tc_offset
    code = bytearray(moved.body[:rec.tc_size])
    start = paths[0].after_load
    shift, cold_end = append_cold_suffix(code, tail, paths, start)
    bind_live_lookup(code, tc, tail.off, wrapper[0])
    return finish_return(unit, rec, last, tail, paths, start, shift, cold_end, code, limit, reasons, multiple=multiple)


def lookup_call(tail, offset):
    return tail.raw[:3] + b"\xff\x15" + pack("<i", tail.pool_slot_off - offset - 9) + b"\xff\xe0"


def bind_live_lookup(code, tc, offset, wrapper):
    code.extend(bytes(-(tc + len(code)) % 8))
    slot = len(code)
    code.extend(pack("<Q", wrapper))
    code[offset + 5:offset + 9] = pack("<i", slot - offset - 9)


def append_cold_suffix(code, tail, paths, start):
    """Preserve every original scalar slow helper and its explicit fault address."""
    shift = len(code) - start
    code.extend(code[start:tail.off])
    for path in paths:
        # After the original result move, resume from this load in the copy.
        ret = path.return_field
        code[ret:ret + 4] = pack("<i", path.after_load + shift - ret - 4)
        for field in path.branch_fields:
            if field >= start:
                copied = field + shift
                code[copied:copied + 4] = pack("<i", path.slow_start - copied - 4)
    code.extend(lookup_call(tail, len(code)))
    return shift, len(code)


def finish_return(unit, rec, last, tail, paths, start, shift, cold_end, code, limit, reasons, *, multiple):
    # The copied suffix belongs entirely to the final guest instruction. Its
    # generic lookup returns inside this TB; the original rows and original
    # data fault/restore address keep their mappings.
    pcrel = is_pcrel(rec.cflags)
    rows = decode_search(unit.search, rec.icount, pcrel, pc=rec.pc)
    if (rows[-1].host_end < tail.end or unit.insns[-1].host_start > start
            or any(unit.search[rows.nbytes:])):
        reasons["unmatched_guest_restore_range"] += 1
        return None
    extended = [*rows[:-1], replace(rows[-1], host_end=cold_end)]
    if multiple:
        # Soft-MMU faults use the original explicit restore address. Cold
        # lookup GETPC and all copied load PCs must describe that same POP.
        expected = (last.index, rows[-1].words)
        if (pcrel or rows[-1].words != unit.insns[-1].words or rows[-1].words[0] != last.vaddr
                or any(unwind(rows, p.after_load) != expected for p in paths)
                or any(unwind(extended, p.after_load + shift) != expected for p in paths)
                or unwind(extended, cold_end - 2) != expected):
            reasons["unmatched_guest_restore_range"] += 1
            return None
    search = encode_search(extended, pcrel, pc=rec.pc)
    end = rec.tc_offset + len(code) + len(search)
    if end > limit:
        reasons["slot_or_space_unavailable"] += 1
        return None
    record = rec.replace(tc_size=len(code), end_offset=end).to_bytes(fix_checksum=True)
    return record, bytes(code) + search


def rebind_ram_returns(link, binding):
    return _chain_public(link, binding, emit_ram_return, slot_attr="ram_return_lookup_slots",
                         with_memory=True, kind="ram_return")


def rebind_multi_ram_returns(link, binding):
    return _chain_public(link, binding, partial(emit_ram_return, multiple=True),
                         slot_attr="multi_ram_return_lookup_slots", with_memory=True, kind="multi_ram_return")
