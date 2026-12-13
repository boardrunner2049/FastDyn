"""Relax authenticated helper calls in final, independently reconstructed WHOPR members."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from dataclasses import replace
from struct import pack

from .analysis.firmware_branch_threading import condition_fields, thread_condition
from .canon import canonical_json, sha256_id
from .decode.x86 import sweep
from .formats.region_v1 import unit_exits
from .formats.sc_records import ScRecord
from .helper_relax import _CALLS, _unit_calls
from .link import (LinkError, firmware_patch_problem, lookup_tails, relocate_unit,
                   retarget_private_descriptor_refs, rewrite_unit)
from .lookup_state_reuse import _external_arena_targets


def _native_regions(link, bindings):
    """Yield executable bodies together with their known pool locations."""
    source = bindings.source
    for unit in link.units:
        rec = ScRecord.from_bytes(unit.record)
        src = link.effective.get(unit.uid, source.unit(unit.uid))
        yield rec.tc_offset, unit.body[:rec.tc_size], src
    for variant in link.variants:
        yield variant.tc_offset, variant.code, source.unit(variant.src_uid)
    for region in link.firmware_regions:
        for member in region.members:
            yield member.tc_offset, member.code, member.effective_unit


def _foreign_references(link, bindings):
    """Find foreign code and data references into the private arena.

    Include declared source references and final instruction operands, since a
    linker edge may not exist in the original capture. A foreign RIP-relative
    memory operand blocks every byte it accesses. Conservatively scan literal
    and alignment bytes too when an earlier editor changed the owner's layout.
    """
    base = link.header.code_address
    regions = link.firmware_regions
    lo = base + min(r.start_offset for r in regions)
    hi = base + max(r.end_offset for r in regions)
    refs = set(_external_arena_targets(bindings.source, link=link))

    def add(first, size, start, end, *, include_local=True):
        last = first + max(1, size)
        if first < hi and lo < last and (include_local or first < start or last > end):
            refs.update(range(max(lo, first), min(hi, last)))

    for tc_offset, code, src in _native_regions(link, bindings):
        start = base + tc_offset
        end = start + len(code)
        if src is not None:
            for fixup in src.reloc.fixups:
                if fixup.target_abs is not None:
                    add(fixup.target_abs, 1, start, end)
            for site in src.sites:
                add(site.value, 1, start, end)
            for literal in src.pool:
                add(literal.data0, 1, start, end)
                if 0 <= literal.slot_off <= len(code) - 8:
                    value = int.from_bytes(code[literal.slot_off:literal.slot_off + 8], "little")
                    add(value, 1, start, end)
        for op in sweep(code, start):
            # For an admitted member the full reconstructed code agrees with
            # src, including its executable/pool boundary. Instruction-looking
            # bytes inside its own literal cannot branch or load data. Continue
            # to inspect the entire span for possible foreign references from
            # owners whose final layout could have changed.
            local_code = src is not None and op.end <= start + src.ldst_end
            if op.branch_target is not None:
                add(op.branch_target, 1, start, end, include_local=local_code)
            if op.rip_target is not None:
                # _unit_calls separately proves all local RIP-relative users:
                # an indirect call legitimately reads its own literal.
                add(op.rip_target, op.rip_mem.size, start, end, include_local=False)
            for operand in op.mem:
                if not operand.base and not operand.index:
                    add(operand.disp & ((1 << 64) - 1), operand.size, start, end,
                        include_local=local_code)
            if op.imm_size in (4, 8):
                raw = op.raw[op.imm_offset:op.imm_offset + op.imm_size]
                add(int.from_bytes(raw, "little"), 1, start, end, include_local=local_code)
                if op.imm_size == 4 and raw[-1] & 0x80:
                    add(int.from_bytes(raw, "little", signed=True) % (1 << 64), 1, start, end,
                        include_local=local_code)
    return sorted(refs)


def _references(refs, start, length):
    i = bisect_left(refs, start)
    return i < len(refs) and refs[i] < start + length


def _preimage(region, member, source, base, public_record):
    """Reproduce the member from captured IR, including only recognized linker changes."""
    effective = member.effective_unit
    if effective is None:
        return None
    if source.content_hash != member.source_hash:
        # A materialized native prefix has a byte hash of the captured record.
        materialized_hash = sha256_id(source.record + source.code + source.search)
        if member.source_hash != materialized_hash:
            return None
        source = replace(source, content_hash=materialized_hash)
    if member.patches:
        if any(firmware_patch_problem(source, patch) for patch in member.patches):
            return None
        try:
            source = rewrite_unit(source, member.patches)
        except LinkError:
            return None
    if effective != source:
        return None
    if (not source.vaddrs or member.guest_vaddr != source.vaddrs[0] or source.meta_status != "ok"
            or not source.reloc.relocatable or source.native_fragments or source.splice_applied
            or source.stub_start is not None or source.inline_start is not None
            or source.pool_start is None or not 0 < source.ldst_end <= source.pool_start <= len(source.code)
            or member.tc_size != source.tc_size or member.search != (b"" if region.trusted else source.search)
            or any(member.descriptor)):
        return None
    synthetic_tb = member.tc_offset - (source.tc_offset - source.tb_offset)
    try:
        linked = relocate_unit(source, synthetic_tb)
        code = bytearray(linked.body[:source.tc_size])
        descriptor_fields = retarget_private_descriptor_refs(
            code, source, tc_offset=member.tc_offset, tb_offset=member.tb_offset, code_address=base)
    except LinkError:
        return None
    protected = {i for field, width in descriptor_fields for i in range(field, field + width)}
    # Reserve both possible loader fields, even when this member skips one.
    protected.update(i for field in public_record.jmp_insn_offset if field != 0xffff
                     for i in range(field - 1, field + 4))
    exits = {e.id: e for e in unit_exits(source)}
    for exit_id, field, target in member.patched_edges:
        e = exits.get(exit_id)
        if e is None or not 1 <= field <= len(code) - 4 or not 0 <= target < len(region.members):
            return None
        if e.insn_offset != field:
            tails = [t for t in lookup_tails(source) if t.insn_idx == e.insn and t.off + 1 == field]
            if not region.trusted or e.kind.value != "goto_ptr" or len(tails) != 1:
                return None
            tail, = tails
            if tail.end - tail.off != 11:
                return None
            code[tail.off:tail.end] = b"\xe9\0\0\0\0" + b"\x90" * 6
            protected.update(range(tail.off, tail.end))
        expected = region.members[target].tc_offset + (region.trusted_entry_offset if region.trusted else 0)
        disp = expected - (member.tc_offset + field + 4)
        if not -(1 << 31) <= disp < (1 << 31):
            return None
        code[field:field + 4] = pack("<i", disp)
        protected.update(range(field - 1, field + 4))
    for condition, slot in member.threaded_conditions:
        candidates = [e for e in exits.values() if e.insn_offset == slot]
        if (len(candidates) != 1 or condition not in condition_fields(source, candidates[0], base)
                or slot not in {field for _, field, _ in member.patched_edges}):
            return None
        try:
            thread_condition(code, condition, slot)
        except ValueError:
            return None
        protected.update(range(condition - 2, condition + 4))
    if code != member.code:
        return None
    return replace(linked, body=member.code + member.search, record=public_record.to_bytes()), protected


def relax_region_helper_calls(link, bindings):
    source = bindings.source
    base = link.header.code_address
    if (base, link.header.runtime_signature) != (source.header.code_address, source.header.runtime_signature):
        raise ValueError("private helper calls need the captured arena and runtime signature")
    rows, output, affected = [], [], set()
    reasons, callees = Counter(), Counter()
    if link.firmware_regions:
        foreign = _foreign_references(link, bindings)
        records = {u.uid: ScRecord.from_bytes(u.record) for u in link.units}
    members_changed = 0
    for region in link.firmware_regions:
        members = []
        for index, member in enumerate(region.members):
            src = source.unit(member.source_uid)
            check = _preimage(region, member, src, base, records[src.uid])
            if check is None:
                reasons["unmatched_member"] += 1
                members.append(member)
                continue
            linked, protected = check
            tc = base + member.tc_offset
            code = bytearray(member.code)
            captured = {s.insn_off: s.value for s in src.sites if s.kind in _CALLS}
            for off, word, target, symbol, enc in _unit_calls(src, linked, bindings, tc, reasons):
                # The reconstructed original contains only captured target values.
                if (captured.get(off) != target or protected.intersection(range(off, off + 6)) or protected.intersection(range(word, word + 8))
                        or _references(foreign, tc + off, 6) or _references(foreign, tc + word, 8)
                        or off < region.trusted_entry_offset):
                    reasons["protected_member_field"] += 1
                    continue
                code[off:off + 6] = enc
                rows.append((region.region_id, index, src.uid, tc + off, tc + word, target, symbol))
                callees[symbol] += 1
            if code != member.code:
                member = replace(member, code=bytes(code))
                affected.add(src.uid)
                members_changed += 1
            members.append(member)
        output.append(replace(region, members=tuple(members)))
    link.firmware_regions = tuple(output)
    return {"affected": sorted(affected), "private_sites": len(rows), "private_members": members_changed,
            "callees": dict(sorted(callees.items())), "refusals": dict(sorted(reasons.items())),
            "edit_digest": sha256_id(canonical_json(rows))}
