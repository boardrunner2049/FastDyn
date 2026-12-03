"""Relax verified public x86-64 helper CALLs after final placement and rebinding."""
from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from .analysis.host_calls import _crosscheck
from .canon import canonical_json, sha256_id
from .decode.x86 import sweep
from .formats.enums import Encoding, SiteKind
from .formats.sc_records import ScRecord
from .helper_spec.collect import mapped_vaddr
from .helper_tail import ENDBR64, captured_helper_elf
from .link import LinkError, _artifact_id8, int32_ok, relocate_unit
from .lookup_state_reuse import _external_arena_targets, _private_sources
from .model.cache_snapshot import CacheSnapshot

_CALLS = (SiteKind.HELPER_CALL, SiteKind.LDST_HELPER_CALL)
_MEMORY_HELPER = re.compile(r"helper_(?:ld[us]?[bwl]|ldq|st[bwlq])_mmu")


@dataclass(frozen=True)
class HelperCallBindings:
    source: CacheSnapshot
    module: str
    signatures: dict[tuple[str, int], tuple[int, int]]
    functions: dict[int, frozenset[str]]   # verified absolute entry -> ELF symbol aliases


def _functions(image, binary, module, maps):
    biases = {m.load_bias(module, image) for m in maps}
    if len(biases) != 1 or None in biases:
        raise ValueError("inconsistent QEMU code mappings for direct helper calls")
    bias = biases.pop()
    functions = defaultdict(set)
    for sym in image.funcs():
        seg = image.segment_for(sym.value)
        if (not seg or sym.size < len(ENDBR64) or
                sym.value + len(ENDBR64) > seg.vaddr + seg.filesz):
            continue
        off = seg.offset + sym.value - seg.vaddr
        if binary[off:off + len(ENDBR64)] != ENDBR64:
            continue  # A direct call must not bypass an IBT landing-pad fault.
        addr = bias + sym.value
        if all(mapped_vaddr(m, addr + i, module, image) == sym.value + i
               for m in maps for i in (0, len(ENDBR64) - 1)):
            functions[addr].add(sym.name)
    return {addr: frozenset(names) for addr, names in functions.items()}


def prepare_helper_calls(snapshot, qemu=None):
    info = snapshot.run_info
    if (not info or info.code_address != snapshot.header.code_address
            or info.runtime_signature != snapshot.header.runtime_signature):
        raise ValueError("direct helper calls need an arena matching the capture")
    image, binary, module, masks, maps = captured_helper_elf(snapshot, qemu)
    return HelperCallBindings(snapshot, Path(module).name, masks, _functions(image, binary, module, maps))


def _direct_call(next_ip, target):
    displacement = target - next_ip
    if not int32_ok(displacement):
        return None
    # Address-size prefix preserves the six-byte call and the original return PC.
    return b"\x67\xe8" + displacement.to_bytes(4, "little", signed=True)


def _matched_layout(unit, linked):
    """Match the entire final body, including any explicitly witnessed pool word changes."""
    try:
        expected = relocate_unit(unit, linked.new_tb_offset)
    except LinkError:
        return False
    if expected.record != linked.record or expected.old_tb_offset != linked.old_tb_offset:
        return False
    if not linked.rebound_helper_slots:
        return expected.body == linked.body
    body = bytearray(expected.body)
    for slot, before, after in linked.rebound_helper_slots:
        if (not unit.pool_start <= slot <= unit.pool_end - 8
                or int.from_bytes(body[slot:slot + 8], "little") != before):
            return False
        body[slot:slot + 8] = after.to_bytes(8, "little")
    return body == linked.body


def _original_symbol(site, helpers, bindings):
    names = bindings.functions.get(site.value, ())
    if site.kind == SiteKind.LDST_HELPER_CALL:
        return next((name for name in sorted(names) if _MEMORY_HELPER.fullmatch(name)), None)
    h = helpers.get(site.aux)
    if (h and h.func == site.value and h.module == bindings.module and h.symbol in names
            and (h.name, h.func) in bindings.signatures):
        return h.symbol
    return None


def _unit_calls(unit, linked, bindings, tc, reasons):
    code = linked.body[:unit.ldst_end]
    ops = sweep(code, tc)
    if not ops or any(op.bad for op in ops) or ops[-1].end != tc + len(code):
        reasons["unverified_instruction_boundary"] += 1
        return []
    instructions = {op.address - tc: op for op in ops}
    targets = {op.branch_target - tc for op in ops if op.branch_target is not None}
    captured_tc = tc - linked.delta
    targets.update(p.data0 - captured_tc for p in unit.pool)
    targets.update(s.value - captured_tc for s in unit.sites)
    targets.update(p.host_return_offset for p in unit.recovery)
    record = ScRecord.from_bytes(linked.record)
    targets.update(record.jmp_reset_offset)
    # QEMU can rewrite these four-byte displacement fields when it arms a chain.
    patch_bytes = {i for field in record.jmp_insn_offset if field != 0xffff
                   for i in range(field, field + 4)}
    fields = defaultdict(list)
    overlapping = defaultdict(list)
    for p in unit.pool:
        if p.nlong < 1 or not unit.pool_start <= p.slot_off <= unit.pool_end - 8 * p.nlong:
            reasons["unverified_pool_geometry"] += 1
            return []
        fields[p.user_field_off].append(p)
        # Count every recorded use of each absolute eight-byte word it spans.
        start = tc + p.slot_off
        for word in range(start & ~7, start + 8 * p.nlong, 8):
            overlapping[word].append(p)
    readers = defaultdict(list)
    code_refs = set()
    for op in ops:
        if op.rip_target is not None:
            start = op.rip_target - tc
            end = start + max(1, op.rip_mem.size)
            code_refs.update(range(max(start, 0), min(end, len(code))))
            # An unaligned access can touch two adjacent literal words.
            for word in range(op.rip_target & ~7, tc + end, 8):
                readers[word].append(op)
    sites = {s.insn_off: s for s in unit.sites if s.kind in _CALLS}
    if len(sites) != sum(s.kind in _CALLS for s in unit.sites):
        reasons["ambiguous_call_metadata"] += 1
        return []
    helpers = {h.id: h for h in unit.bindings.helpers}
    edits = []
    for off, site in sites.items():
        op = instructions.get(off)
        if site.enc != Encoding.POOL_INDIRECT or not op or not op.is_call:
            continue
        checked, slot = _crosscheck(unit, site, tc, op)
        if not checked or len(fields[site.field_off]) != 1:
            reasons["unverified_pool_call"] += 1
            continue
        p = fields[site.field_off][0]
        word = tc + slot
        captured = overlapping[word]
        native = readers[word]
        if (op.rip_mem.size != 8 or word % 8 or (p.rtype, p.nlong, p.addend) != (2, 1, -4)
                or any(q.slot_off != slot or q.nlong != 1 or q.data0 != site.value for q in captured)
                or {q.user_field_off for q in captured} != {r.address - tc + 2 for r in native}
                or any(not r.is_call or r.address - tc not in sites or r.rip_target != word
                       or r.raw[:2] != b"\xff\x15" for r in native)):
            reasons["unverified_pool_ownership"] += 1
            continue
        if (not targets.isdisjoint(range(off + 1, off + 6))
                or not code_refs.isdisjoint(range(off, off + 6))
                or not patch_bytes.isdisjoint(range(off, off + 6))
                or not patch_bytes.isdisjoint(range(slot, slot + 8))):
            reasons["interior_reference"] += 1
            continue
        name = _original_symbol(site, helpers, bindings)
        target = int.from_bytes(linked.body[slot:slot + 8], "little")
        if name is None or target not in bindings.functions:
            reasons["unverified_helper_entry"] += 1
            continue
        encoded = _direct_call(op.end, target)
        if encoded is None:
            reasons["outside_rel32"] += 1
            continue
        # With a rebound word, _matched_layout verified its actual writer and both values.
        symbol = name if target == site.value else min(bindings.functions[target])
        edits.append((off, slot, target, symbol, encoded))
    return edits


def _has_interior_reference(targets, start, size):
    i = bisect_right(targets, start)
    return i < len(targets) and targets[i] < start + size


def relax_helper_calls(link, bindings):
    src = bindings.source
    if (src.header.code_address, src.header.runtime_signature) != (
            link.header.code_address, link.header.runtime_signature):
        raise ValueError("direct helper calls need the same arena and runtime signature at publication")
    base = src.header.code_address
    # A traditional far arena cannot reach a single QEMU function. Avoid
    # disassembling every public TB just to rediscover the same range failure.
    if not any(base - (1 << 31) <= addr < base + src.header.code_size + (1 << 31)
               for addr in bindings.functions):
        sites = sum(s.kind in _CALLS and s.enc == Encoding.POOL_INDIRECT
                    for u in src.units() for s in u.sites)
        link.relaxed_helper_calls = 0
        return {"affected": [], "public_sites": 0, "public_units": 0, "callees": {},
                "refusals": {"no_reachable_qemu_entries": sites},
                "edit_digest": sha256_id(canonical_json([]))}
    private = _private_sources(link)
    external = _external_arena_targets(src, link=link)
    reasons, callees = Counter(), Counter()
    rows, affected, output = [], [], []
    for linked in link.units:
        unit = src.unit(linked.uid)
        if not any(s.kind in _CALLS and s.enc == Encoding.POOL_INDIRECT for s in unit.sites):
            output.append(linked)
            continue
        if (unit.uid in private or unit.meta_status != "ok" or not unit.reloc.relocatable
                or unit.stub_start is not None or unit.inline_start is not None or unit.native_fragments
                or unit.pool_start is None or not 0 < unit.ldst_end <= unit.pool_start <= len(unit.code)
                or not _matched_layout(unit, linked)):
            reasons["private_or_unmatched_unit"] += 1
        else:
            tc = base + unit.tc_offset + linked.delta
            starts = (tc, base + unit.tc_offset)
            if any(_has_interior_reference(external, start, len(linked.body)) for start in starts):
                reasons["external_interior_reference"] += 1
            else:
                edits = _unit_calls(unit, linked, bindings, tc, reasons)
                if edits:
                    body = bytearray(linked.body)
                    for off, slot, target, symbol, encoded in edits:
                        body[off:off + 6] = encoded
                        rows.append((unit.uid, tc + off, slot, target, symbol))
                        callees[symbol] += 1
                    linked = replace(linked, body=bytes(body))
                    affected.append(unit.uid)
        output.append(linked)
    link.units = tuple(output)
    link.relaxed_helper_calls = len(rows)
    if rows and link.ext is not None:
        link.ext = replace(link.ext, checksum=None, artifact_id8=_artifact_id8(link.ext, link.units, link.variants))
    return {"affected": sorted(affected), "public_sites": len(rows), "public_units": len(affected),
            "callees": dict(sorted(callees.items())), "refusals": dict(sorted(reasons.items())),
            "edit_digest": sha256_id(canonical_json(rows))}
