"""Thread a captured native Jcc through an unconditional private firmware edge."""

from dataclasses import replace
from struct import pack, unpack_from

from ..formats.enums import Encoding, ExitKind, SiteKind


def condition_fields(unit, exit_, code_address):
    """Original rel32 fields that jump straight to the captured goto_tb opcode."""
    if (
        exit_.kind != ExitKind.GOTO_TB
        or exit_.insn is None
        or not 0 <= exit_.insn < len(unit.insns)
        or exit_.insn_offset is None
        or unit.meta_status != "ok"
        or unit.native_fragments
        or unit.splice_applied
    ):
        return ()
    slot = exit_.insn_offset
    code = unit.code
    if not 1 <= slot <= len(code) - 4 or code[slot - 1] != 0xE9:
        return ()
    insn = unit.insns[exit_.insn]
    if not 0 <= insn.host_start <= slot - 1 < slot + 4 <= insn.host_end <= len(code):
        return ()
    fields = []
    for site in unit.sites:
        off, field = site.insn_off, site.field_off
        if (
            site.kind != SiteKind.LABEL_JCC
            or site.enc != Encoding.REL32
            or site.width != 4
            or site.insn_idx != exit_.insn
            or field != off + 2
            or not insn.host_start <= off < field + 4 <= insn.host_end
            or code[off] != 0x0F
            or not 0x80 <= code[off + 1] <= 0x8F
            or site.value != code_address + unit.tc_offset + slot - 1
            or field + 4 + unpack_from("<i", code, field)[0] != slot - 1
        ):
            continue
        fields.append(field)
    return tuple(sorted(set(fields)))


def plan_threads(plan, units, cached, exits_of, code_address):
    """Bind sites to a specific member's direct edge, after cleanup and placement."""
    edges = []
    count = 0
    for edge in plan.edges:
        if (
            edge.kind == "branch"
            and not edge.guarded
            and edge.target_member is not None
            and not plan.members[edge.source_member].forward_read
        ):
            member = plan.members[edge.source_member]
            uid = member.source_uid
            if uid not in cached:
                cached[uid] = {x.id: condition_fields(units[uid], x, code_address) for x in exits_of(uid)}
            # A context-specific branch fold already resolved its conditional.
            fields = tuple(
                field
                for field in cached[uid].get(edge.exit_id, ())
                if not any(
                    p.host_off < field + 4 and field - 2 < p.host_off + len(p.old_bytes)
                    for p in member.patches
                )
            )
            if fields:
                edge = replace(edge, threaded_conditions=fields)
                count += len(fields)
        edges.append(edge)
    return (replace(plan, edges=tuple(edges)) if count else plan), count


def thread_condition(code, field, slot):
    """Retarget Jcc with the same condition to the destination of the linked E9."""
    if (
        not 2 <= field <= len(code) - 4
        or not 1 <= slot <= len(code) - 4
        or code[field - 2] != 0x0F
        or not 0x80 <= code[field - 1] <= 0x8F
        or code[slot - 1] != 0xE9
        or field + 4 + unpack_from("<i", code, field)[0] != slot - 1
    ):
        raise ValueError("conditional branch does not jump to the linked slot")
    delta = slot - field + unpack_from("<i", code, slot)[0]
    if not -(1 << 31) <= delta < 1 << 31:
        raise ValueError("private conditional branch exceeds rel32 range")
    code[field : field + 4] = pack("<i", delta)
