"""Recover constant SysV argument registers established by a captured TCG caller."""

import capstone
from capstone import x86 as X

from ..decode.x86 import decoder
from ..formats.enums import SiteKind
from ..formats.sc_records import ScRecord
from ..formats.supercache import SC7_TRUSTED_ENTRY_OFFSET
from ..model.native import SYSV_INTEGER_ARGUMENTS
from ..model.unit import TBUnit
from .hostops import reg_family

_EXTERNAL_JUMPS = (SiteKind.GOTO_PTR, SiteKind.EXIT_TB_RET_JMP, SiteKind.EXIT_TB_EPI_JMP)


def anchored_argument_definitions(unit: TBUnit) -> set[int] | None:
    """Resolve SCM pointer bindings through their site-table indices."""
    offsets = set()
    for pointer in unit.bindings.unchecked_host_pointers:
        if not 0 <= pointer.site < len(unit.sites):
            return None
        offsets.add(unit.sites[pointer.site].insn_off)
    return offsets


def recorded_call_entries(unit: TBUnit, base: int) -> set[int]:
    """Recorded offsets at which a caller must start with unknown registers."""
    record = ScRecord.from_bytes(unit.record)
    entries = {0, unit.insn0_start}
    entries.update(off for off in record.jmp_reset_offset if off != 0xffff)
    entries.update(i.host_start for i in unit.insns)
    entries.update(p.host_return_offset for p in unit.recovery)
    entries.update(d.raddr_off for d in unit.ldst)
    entries.update(s.value - base for s in unit.sites)
    entries.update(f.target_abs - base for f in unit.reloc.fixups if f.target_abs is not None)
    entries.update(p.data0 - base for p in unit.pool)
    return entries


def caller_argument_facts(unit: TBUnit, call_off: int, code_address: int) -> tuple[tuple[str, int], ...]:
    """Return only literal facts from a single-entry suffix ending at this CALL.

    The ordinary TCG entry, guest and slow-path boundaries, local branch
    targets, and recovery addresses all start with unknown registers. An
    unclassified indirect jump could enter anywhere and excludes the unit.
    The setup instructions stay in the caller, including all memory effects.
    """
    if (not unit.reloc.relocatable or unit.meta_status != "ok" or unit.stub_start is not None
            or unit.native_fragments or unit.splice_applied
            or not 0 <= call_off < unit.body_end <= unit.ldst_end <= len(unit.code)):
        return ()
    sites = {s.insn_off: s for s in unit.sites}
    if call_off not in sites or sites[call_off].kind != SiteKind.HELPER_CALL:
        return ()
    base = code_address + unit.tc_offset
    entries = recorded_call_entries(unit, base)
    captured = unit.code[:unit.ldst_end]
    insns = list(decoder().disasm(captured, base))
    if not insns or insns[-1].address + insns[-1].size != base + len(captured):
        return ()
    boundaries = {i.address - base for i in insns}
    call = None
    for i in insns:
        off = i.address - base
        if off == call_off:
            call = i
        if i.group(capstone.CS_GRP_BRANCH_RELATIVE):
            for op in i.operands:
                if op.type == X.X86_OP_IMM:
                    target = op.imm - base
                    if 0 <= target < len(captured) and target not in boundaries:
                        return ()
                    entries.add(target)
        elif i.group(capstone.CS_GRP_JUMP):
            if off not in sites or sites[off].kind not in _EXTERNAL_JUMPS:
                return ()
        elif i.group(capstone.CS_GRP_CALL):
            if off not in sites or sites[off].kind not in (SiteKind.HELPER_CALL, SiteKind.LDST_HELPER_CALL):
                return ()
        if i.mnemonic == "lea":
            entries.update(off + i.size + op.mem.disp for op in i.operands
                           if op.type == X.X86_OP_MEM and op.mem.base == X.X86_REG_RIP)
    if call is None or not call.group(capstone.CS_GRP_CALL):
        return ()
    if any(0 <= off < len(captured) and off not in boundaries for off in entries):
        return ()
    # A trusted entry bypassing the poll header can enter at +15 when that
    # offset is a decoded boundary. Only facts below the entry reach the CALL.
    entries.add(SC7_TRUSTED_ENTRY_OFFSET)
    floor = max(off for off in entries if 0 <= off <= call_off)
    if anchored_argument_definitions(unit) is None:
        return ()
    values = {}
    for i in insns:
        off = i.address - base
        if off >= call_off:
            break
        if off < floor:
            continue
        if i.mnemonic == "nop":
            continue
        ops = i.operands
        if i.mnemonic not in ("mov", "movabs", "xor") or len(ops) != 2:
            values.clear()
            continue
        dst, src = ops
        if dst.type == X.X86_OP_MEM:
            continue  # A plain store preserves the host registers.
        family = reg_family(i.reg_name(dst.reg)) if dst.type == X.X86_OP_REG else None
        if family is None:
            values.clear()
            continue
        name, width = family
        known = None
        if width in (4, 8):
            if i.mnemonic == "xor":
                if src.type == X.X86_OP_REG and src.reg == dst.reg:
                    known = 0
            elif src.type == X.X86_OP_IMM:
                # Captured address materialization and relocation fields can
                # change at link/load time even when these bytes look literal.
                if (off not in sites
                        and not any(off < f.field_off + f.width and f.field_off < off + i.size
                                    for f in unit.reloc.fixups)):
                    known = src.imm
            elif src.type == X.X86_OP_REG:
                source = reg_family(i.reg_name(src.reg))
                if source and source[1] == width:
                    known = values.get(source[0])
        if known is None:
            values.pop(name, None)
        else:
            values[name] = known & ((1 << (width * 8)) - 1)
    return tuple(sorted((name, value) for name, value in values.items() if name in SYSV_INTEGER_ARGUMENTS))
