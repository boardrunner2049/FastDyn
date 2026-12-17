"""Retarget public helper CALLs whose captured callee is only a direct tail jump."""
from __future__ import annotations

import io
import json
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from elftools.elf.elffile import ELFFile

from .canon import canonical_json, sha256_id
from .decode.symbols import read_elf
from .decode.x86 import sweep
from .formats.enums import Encoding, SiteKind
from .helper_spec.collect import check_host_abi, mapped_vaddr, signatures
from .link import LinkError, _artifact_id8, relocate_unit, rewrite_unit, verified_whole_tb_move
from .lookup_state_reuse import (
    _external_arena_targets, _interior_reference, _private_sources, _with_native_targets,
)
from .model.cache_snapshot import CacheSnapshot


ENDBR64 = bytes.fromhex("f3 0f 1e fa")


@dataclass(frozen=True)
class TailTarget:
    wrapper: str
    destination: str
    address: int


@dataclass(frozen=True)
class HelperTailBindings:
    source: CacheSnapshot
    module: str
    targets: dict[tuple[str, int], TailTarget]
    landed_targets: dict[tuple[str, int], TailTarget] = field(default_factory=dict)


def _jump_target(entry, body):
    code = body.removeprefix(ENDBR64)
    if not ((len(code) == 5 and code[0] == 0xe9) or (len(code) == 2 and code[0] == 0xeb)):
        return None
    return entry + len(body) + int.from_bytes(code[1:], "little", signed=True)


def has_text_relocations(elf):
    return any(tag.entry.d_tag == "DT_TEXTREL" or
               (tag.entry.d_tag == "DT_FLAGS" and tag.entry.d_val & 4)
               for segment in elf.iter_segments(type="PT_DYNAMIC") for tag in segment.iter_tags())


def _resolved_tails(image, binary, module, maps, masks):
    biases = {m.load_bias(module, image) for m in maps}
    if len(biases) != 1 or None in biases:
        raise ValueError("captured process mappings disagree on the QEMU load address")
    bias = biases.pop()

    def verified_bytes(address, length):
        seg = image.segment_for(address)
        if not seg or not length or address + length > seg.vaddr + seg.filesz:
            return None
        for endpoint in (address, address + length - 1):
            if any(mapped_vaddr(m, bias + endpoint, module, image) != endpoint for m in maps):
                return None
        offset = seg.offset + address - seg.vaddr
        return binary[offset:offset + length]

    for (name, func), (_, offset) in masks.items():
        entry = image.lookup(offset)
        if entry is None or entry[1] or not entry[0].startswith(("helper_", "scopt_spec_helper_")):
            continue
        wrapper = image.bounded_function(entry[0], offset)
        if not wrapper or wrapper.size not in (2, 5, 6, 9):
            continue
        body = verified_bytes(offset, wrapper.size)
        dest = _jump_target(offset, body) if body is not None else None
        if dest is None or dest == offset or verified_bytes(dest, len(ENDBR64)) != ENDBR64:
            continue
        destination = image.lookup(dest)
        if (destination is not None and destination[1] == 0
                and image.bounded_function(destination[0], dest)):
            yield (name, func), TailTarget(wrapper.name, destination[0], bias + dest), body.startswith(ENDBR64)


def _resolve(image, binary, module, maps, masks):
    return {key: target for key, target, _ in _resolved_tails(image, binary, module, maps, masks)}


def captured_helper_elf(snapshot, qemu=None):
    """Authenticate one x86-64 QEMU executable and the captures that supplied its helper addresses."""
    runtime = snapshot.runtime or {}
    module = (runtime.get("qemu_exe_stat") or {}).get("path")
    if not module:
        raise ValueError("public helper calls need the capturing QEMU identity")
    exe = Path(qemu or module)
    binary = exe.read_bytes()
    if sha256_id(binary) != runtime.get("qemu_sha256"):
        raise ValueError("QEMU binary hash differs")
    with io.BytesIO(binary) as stream:
        check_host_abi(stream)
        stream.seek(0)
        image = read_elf(stream, str(exe))
    directory = Path(snapshot.path)
    meta = json.loads((directory / "snapshot.json").read_bytes())
    if meta["snapshot_id"] != snapshot.snapshot_id:
        raise ValueError("public helper calls need the original capture")
    masks, maps = signatures(directory, meta, runtime, image)
    return image, binary, module, masks, maps


def prepare_helper_tails(snapshot, qemu=None):
    image, binary, module, masks, maps = captured_helper_elf(snapshot, qemu)
    targets, landed = {}, {}
    if not has_text_relocations(ELFFile(io.BytesIO(binary))):
        for key, target, source_landing in _resolved_tails(image, binary, module, maps, masks):
            targets[key] = target
            if source_landing:
                landed[key] = target
    return HelperTailBindings(snapshot, Path(module).name, targets, landed)


def _slot_edits(unit, bindings, refusals, site_targets=None, *, verified_splice=False):
    """Require every captured and decoded reader of a pool word to be the same helper call."""
    if (unit.meta_status != "ok" or not unit.reloc.relocatable
            or (unit.native_fragments and not verified_splice)
            or unit.stub_start is not None or unit.pool_start is None):
        return []
    if not unit.ldst_end or unit.ldst_end > unit.pool_start:
        return []
    hb = {h.id: h for h in unit.bindings.helpers}
    pins = defaultdict(list)
    for p in unit.pool:
        pins[p.slot_off].append(p)
    proposals = defaultdict(dict)
    helper_sites = [s for s in unit.sites if s.kind == SiteKind.HELPER_CALL]
    by_offset = {s.insn_off: s for s in helper_sites}
    if len(helper_sites) != len(by_offset):
        refusals["ambiguous_call_site"] += 1
        return []
    for off, site in by_offset.items():
        h = hb.get(site.aux)
        if (not h or h.module != bindings.module or h.func != site.value
                or site.enc != Encoding.POOL_INDIRECT or site.width != 4 or site.field_off != off + 2
                or not 0 <= off <= unit.ldst_end - 6 or unit.code[off:off + 2] != b"\xff\x15"):
            continue
        target = (bindings.targets.get((h.name, h.func)) if site_targets is None
                  else site_targets.get(off))
        if target is None or h.symbol != target.wrapper:
            continue
        relative = int.from_bytes(unit.code[off + 2:off + 6], "little", signed=True)
        if site.final_field != (relative & 0xffffffff):
            continue
        slot = off + 6 + relative
        if (not unit.pool_start <= slot <= unit.pool_end - 8
                or int.from_bytes(unit.code[slot:slot + 8], "little") != h.func):
            continue
        proposals[slot][off] = target
    if not proposals:
        return []

    tc = bindings.source.header.code_address + unit.tc_offset
    ops = sweep(unit.code[:unit.ldst_end], tc)
    if not ops or any(op.bad for op in ops) or ops[-1].end != tc + unit.ldst_end:
        refusals["unknown_code_boundary"] += len(proposals)
        return []
    edits = []
    for slot, calls in proposals.items():
        address = tc + slot
        captured = pins[slot]
        targets = set(calls.values())
        overlaps = any(p.slot_off != slot and p.slot_off < slot + 8
                       and p.slot_off + 8 * p.nlong > slot for p in unit.pool)
        if (overlaps or address % 8 or len(targets) != 1 or len(captured) != len(calls)
                or {r.user_field_off - 2 for r in captured} != calls.keys()
                or any((r.rtype, r.addend, r.nlong) != (2, -4, 1)
                       or r.data0 != by_offset[r.user_field_off - 2].value for r in captured)):
            refusals["ambiguous_pool_binding"] += 1
            continue
        readers = [op for op in ops if op.rip_target is not None and op.rip_target < address + 8
                   and op.rip_target + max(1, op.rip_mem.size) > address]
        if (len(readers) != len(calls) or {op.address - tc for op in readers} != calls.keys()
                or any(op.rip_target != address or op.rip_mem.size != 8 for op in readers)):
            refusals["other_native_reader"] += 1
            continue
        edits.append((slot, tuple(sorted(calls)), targets.pop()))
    return edits


def fold_helper_tails(link, bindings):
    return rebind_helper_slots(link, bindings)


def _residual_specializations(source, linked, effective, bindings, choose_sites):
    """Carry a captured argument proof only to a surviving call in this native generation."""
    from .splice_layout import materialize_splices, splice_group_offsets
    from .validate_sym.native_inline import NativeInlineError

    if (effective is None or not effective.splice_applied or not effective.native_fragments
            or source.native_fragments or source.key != effective.key
            or linked.new_tb_offset != effective.tb_offset or linked.record != effective.record
            or linked.body != effective.code + effective.search):
        return {}
    requests = effective.native_fragments
    if any(r.target != source.uid or r.unit_hash != source.content_hash or r.splice is None
           for r in requests):
        return {}
    # Match the splicer's placement and bytes before using its offset map.
    # A later B3 rewrite, a different input or an unrecorded edit invalidates it.
    try:
        offsets = splice_group_offsets(requests)
        targets = {offsets(off): target for off, target in choose_sites(source).items()
                   if not offsets.contains(off)}
        if not targets:
            return {}
        materialized = materialize_splices(source, requests, bindings.source.header.code_address,
                                           trust_internal_graphs=True)
        placed = relocate_unit(materialized, linked.new_tb_offset)
    except (NativeInlineError, LinkError):
        return {}
    if linked.record != placed.record or linked.body != placed.body:
        return {}
    return targets


def _placed_helper_sites(unit, linked, bindings, choose_sites, refusals, patches):
    """Check source and placed call sites around a reproduced TB relocation or rewrite."""
    if unit.native_fragments or linked.rebound_helper_slots:
        return unit, {}
    if choose_sites is None:
        # Constant-free forwarding still requires exclusive ownership of
        # the pool word in the original caller and in the emitted caller.
        landed = replace(bindings, targets=bindings.landed_targets)
        edits = _slot_edits(unit, landed, refusals)
        original = {off: target for _, calls, target in edits for off in calls}
    else:
        original = choose_sites(unit)
    if not original:
        return unit, {}
    if any(p.host_off + len(p.old_bytes) > unit.ldst_end for p in patches):
        return unit, {}
    try:
        current = rewrite_unit(unit, patches) if patches else unit
    except LinkError:
        return unit, {}
    if linked.moved:
        current = verified_whole_tb_move(current, linked)
        if current is None:
            return unit, {}
    elif linked.record != current.record or linked.body != current.code + current.search:
        return unit, {}
    if choose_sites is None:
        return current, original
    return current, {off: target for off, target in choose_sites(current).items()
                     if original.get(off) == target}


def _apply_helper_edits(linked, edits):
    body = bytearray(linked.body)
    slots = []
    for slot, _, target in edits:
        old = int.from_bytes(body[slot:slot + 8], "little")
        body[slot:slot + 8] = target.address.to_bytes(8, "little")
        slots.append((slot, old, target.address))
    return replace(linked, body=bytes(body), rebound_helper_slots=tuple(slots))


def _prove_helper_edits(verifier, unit, linked, edits, refs, patches, refusals):
    from .validate_sym.helper_rebinding import LeafProofError, RejectedHelperSlots

    # Only site-local failures can yield a smaller proposal. Rebuild it from
    # the original placed bytes and prove it jointly, including pool ownership.
    for attempt in range(2):
        candidate = _apply_helper_edits(linked, edits)
        try:
            calls = verifier.check_edit(unit, linked, candidate, refs, patches=patches)
            return candidate, edits, calls
        except RejectedHelperSlots as exc:
            if attempt == 0:
                for reason in exc.reasons.values():
                    refusals[f"helper proof: {reason}"] += 1
                edits = [edit for edit in edits if edit[0] not in exc.reasons]
                if edits:
                    continue
            else:
                refusals[f"helper proof: {exc}"] += len(edits)
        except LeafProofError as exc:
            refusals[f"helper proof: {exc}"] += len(edits)
        break
    return linked, [], []


def rebind_helper_slots(link, bindings, choose_sites=None):
    src = bindings.source
    private = _private_sources(link)
    foreign = _external_arena_targets(src, link=link)
    native_foreign = None
    refusals = Counter()
    callees = Counter()
    destinations = Counter()
    affected = []
    proved = {}
    verifier = getattr(bindings, "verifier", None)
    changed = []
    output = []
    sites = 0
    for linked in link.units:
        try:
            unit = src.unit(linked.uid)
        except KeyError:
            output.append(linked)
            continue
        if linked.uid in private:
            output.append(linked)
            continue
        verified_splice = False
        source_tc = unit.tc_offset
        rewrites = getattr(link, "rewritten", {})
        rewritten = linked.uid in rewrites
        patches = rewrites.get(linked.uid, ()) if isinstance(rewrites, Mapping) else ()
        if linked.moved or rewritten:
            if ((choose_sites is None and not bindings.landed_targets)
                    or linked.uid in link.grown or (rewritten and not patches)):
                output.append(linked)
                continue
            unit, targets = _placed_helper_sites(unit, linked, bindings, choose_sites, refusals, patches)
        elif linked.record == unit.record and linked.body == unit.code + unit.search:
            targets = choose_sites(unit) if choose_sites is not None else None
        elif choose_sites is not None and linked.uid not in link.grown and linked.uid not in link.rewritten:
            effective = link.effective.get(linked.uid)
            targets = _residual_specializations(unit, linked, effective, bindings, choose_sites)
            if targets:
                unit = effective
                verified_splice = True
        else:
            targets = {}
        edits = (_slot_edits(unit, bindings, refusals, targets, verified_splice=verified_splice)
                 if targets is None or targets else [])
        if edits:
            refs = foreign
            check_final_code = verifier is not None or (choose_sites is None and (linked.moved or rewritten))
            if verified_splice or linked.moved or rewritten or verifier is not None:
                if native_foreign is None:
                    if not check_final_code:
                        native_foreign = _with_native_targets(foreign, src, link)
                    else:
                        from .validate_sym.helper_rebinding import foreign_targets

                        native_foreign = foreign_targets(src, link)
                refs = native_foreign
            # At final placement an absolute reference can enter this block even
            # if its target was outside the original block's address range.
            source_address = src.header.code_address + source_tc
            if check_final_code:
                interior = refs.enters(source_address, linked.delta, len(linked.body))
            else:
                interior = any(_interior_reference(refs, address, len(linked.body))
                               for address in {source_address, src.header.code_address + unit.tc_offset})
            if interior:
                refusals["external_interior_reference"] += len(edits)
                edits = []
        if edits:
            if verifier is None:
                candidate = _apply_helper_edits(linked, edits)
            else:
                candidate, edits, calls_proved = _prove_helper_edits(
                    verifier, unit, linked, edits, refs, patches, refusals)
                if not edits:
                    output.append(linked)
                    continue
                proved[unit.uid] = {"caller_sha256": sha256_id(candidate.record + candidate.body),
                                    "calls": calls_proved}
            for slot, calls, target in edits:
                callees[target.wrapper] += len(calls)
                destinations[target.destination] += len(calls)
                sites += len(calls)
                changed.append((linked.uid, slot, calls, target.wrapper, target.destination, target.address))
            linked = candidate
            affected.append(linked.uid)
        output.append(linked)
    link.units = tuple(output)
    link.folded_helper_slots = getattr(link, "folded_helper_slots", 0) + len(changed)
    if changed and link.ext is not None:
        link.ext = replace(link.ext, checksum=None, artifact_id8=_artifact_id8(link.ext, link.units, link.variants))
    return {"affected": sorted(affected), "public_sites": sites, "pool_slots": len(changed),
            **({"proved_callers": proved} if verifier is not None else {}),
            "wrappers": dict(callees), "destinations": dict(destinations), "refusals": dict(refusals),
            "edit_digest": sha256_id(canonical_json(changed))}
