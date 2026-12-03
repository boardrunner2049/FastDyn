"""Reuse a proven ARM translation context on the existing RAM path of stack returns."""
from __future__ import annotations

from dataclasses import replace
from struct import pack

from .analysis.b3_inputs import resolve_for_snapshot
from .analysis.return_edges import THUMB_BIT
from .decode.search import decode_search, encode_search, is_pcrel
from .formats.sc_records import ScRecord
from .link import relocate_unit
from .multi_bl import MultiBL, NO_JUMP, _chain_public, _may_redirect
from .ram_bl import _load_path


def prepare_ram_returns(lookup, *, elf=None, prep=None):
    source = lookup.source
    image, plan = resolve_for_snapshot(source, elf=elf, prep=prep)
    if image is None or not plan.modifiers_known or plan.virtuals_status not in {"absent", "empty", "verified"}:
        raise ValueError("--lookup-ram-returns requires the capture-matched guest ELF and patch plan")
    ri = source.run_info
    if (not ri or not 0 < ri.tb_ret_off < source.header.prologue_end or ri.code_address != source.header.code_address
            or ri.runtime_signature != source.header.runtime_signature):
        raise ValueError("--lookup-ram-returns requires the capture-matched TCG dispatcher")
    if not any(key[2] for key in lookup.wrappers):
        raise ValueError("--lookup-ram-returns requires an authenticated live-Thumb lookup wrapper")
    modifiers = frozenset(item.vaddr for item in plan.entries if _may_redirect(item))
    return MultiBL(lookup, image, modifiers, "live_thumb_lookup", ri.code_address + ri.tb_ret_off)


def emit_ram_return(unit, tail, binding, last, limit, reasons, *, new_tb=None):
    key = (unit.key.flags, unit.key.cs_base & ~THUMB_BIT, True)
    wrapper = binding.lookup.wrappers.get(key)
    if wrapper is None:
        reasons["missing_live_thumb_wrapper"] += 1
        return None
    ret_field = _load_path(unit, tail, binding, last, stack_return=True)
    if ret_field is None:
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
    after_load = unit.ldst[0].raddr_off
    continuation = len(code)

    # QEMU already selects RAM versus slow memory. The original faultable helper
    # keeps its explicit guest restore address; a successful slow access executes
    # the same scalar suffix with the ordinary lookup, even after MMIO changed state.
    code.extend(code[after_load:tail.off])
    cold = len(code)
    code.extend(tail.raw[:3] + b"\xff\x15" + pack("<i", tail.pool_slot_off - cold - 9) + b"\xff\xe0")
    cold_end = len(code)
    code.extend(bytes(-(tc + cold_end) % 8))
    wrapper_slot = len(code)
    code.extend(pack("<Q", wrapper[0]))
    code[ret_field:ret_field + 4] = pack("<i", continuation - ret_field - 4)
    code[tail.off + 5:tail.off + 9] = pack("<i", wrapper_slot - tail.off - 9)

    # The copied suffix belongs entirely to the final guest instruction. Its
    # generic lookup returns inside this TB; the original rows and original
    # data fault/restore address keep their mappings.
    pcrel = is_pcrel(rec.cflags)
    rows = decode_search(unit.search, rec.icount, pcrel, pc=rec.pc)
    if (rows[-1].host_end < tail.end or unit.insns[-1].host_start > after_load
            or any(unit.search[rows.nbytes:])):
        reasons["unmatched_guest_restore_range"] += 1
        return None
    search = encode_search([*rows[:-1], replace(rows[-1], host_end=cold_end)], pcrel, pc=rec.pc)
    end = rec.tc_offset + len(code) + len(search)
    if end > limit:
        reasons["slot_or_space_unavailable"] += 1
        return None
    record = rec.replace(tc_size=len(code), end_offset=end).to_bytes(fix_checksum=True)
    return record, bytes(code) + search


def rebind_ram_returns(link, binding):
    return _chain_public(link, binding, emit_ram_return, slot_attr="ram_return_lookup_slots",
                         with_memory=True, kind="ram_return")
