"""Bind offline-proven public lookup calls to capture-matched QEMU functions."""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from .analysis.envlayout import envlayout_for_runtime
from .canon import canonical_json, sha256_id
from .decode.x86 import sweep
from .helper_spec.collect import mapped_vaddr, signatures, symbols
from .formats.envlayout_v1 import EnvLayout
from .link import _artifact_id8, lookup_tails, verified_whole_tb_move
from .model.cache_snapshot import CacheSnapshot

_WRAPPER = re.compile(r"scopt_lookup_tb_ptr_arm(_live_thumb)?_f([0-9a-f]{8})_b([0-9a-f]{16})")


@dataclass
class LookupStateBindings:
    source: CacheSnapshot
    layout: EnvLayout
    cpu_model: str
    module: str
    helper: int
    wrappers: dict[tuple[int, int, bool], tuple[int, str]]


def lookup_state_functions(image):
    """Find the named function bodies the offline linker can bind in this QEMU."""
    candidates = [(item, match) for item in image.funcs() if (match := _WRAPPER.fullmatch(item.name))]
    if not candidates:
        raise ValueError(f"{image.path} lacks ARM lookup-state-reuse functions required by --lookup-state-reuse")
    for item, _ in candidates:
        if item.size <= 0:
            raise ValueError(f"lookup-state-reuse function has no body: {item.name}")
    return candidates


def prepare_bindings(snapshot, qemu=None, *, require_wrappers=True):
    """Authenticate the executable, its mappings and the original lookup ABI."""
    from .analysis.lookup_state import LOOKUP_STATE_CPUS

    runtime = snapshot.runtime or {}
    model = (runtime.get("admission") or {}).get("cpu_model")
    if model not in LOOKUP_STATE_CPUS or ((snapshot.bundle or {}).get("target") or {}).get("cpu") != model:
        raise ValueError("public lookup optimization requires a Cortex-M3/M4 capture and matching runtime")
    bound = envlayout_for_runtime(runtime)
    if not bound["bound"]:
        raise ValueError(f"public lookup optimization needs a bound CPU layout ({bound['reason']})")
    module = (runtime.get("qemu_exe_stat") or {}).get("path")
    if not module:
        raise ValueError("public lookup optimization requires the capturing QEMU identity")
    image = symbols(Path(qemu or module), runtime)
    candidates = lookup_state_functions(image) if require_wrappers else []
    directory = Path(snapshot.path)
    meta = json.loads((directory / "snapshot.json").read_bytes())
    if meta["snapshot_id"] != snapshot.snapshot_id:
        raise ValueError("public lookup optimization needs the original capture")
    masks, maps = signatures(directory, meta, runtime, image)
    biases = {mapping.load_bias(module, image) for mapping in maps}
    original = image.symbol("helper_lookup_tb_ptr")
    if len(biases) != 1 or None in biases or original is None or original.type != "STT_FUNC":
        raise ValueError("capture does not identify a single lookup helper binding")
    bias = biases.pop()
    helper = bias + original.value
    # cptr and env both have QEMU helper typecode 6.
    if masks.get(("lookup_tb_ptr", helper)) != (6 | (6 << 3), original.value):
        raise ValueError("capture does not identify the expected lookup(env) pointer ABI")
    wrappers = {}
    for item, match in candidates:
        if any(
            mapped_vaddr(m, bias + addr, module, image) != addr
            for m in maps for addr in (item.value, item.value + item.size - 1)
        ):
            raise ValueError(f"lookup-state-reuse wrapper outside captured executable: {item.name}")
        key = (int(match[2], 16), int(match[3], 16), bool(match[1]))
        wrappers[key] = (bias + item.value, item.name)
    return LookupStateBindings(snapshot, bound["layout"], model, Path(module).name, helper, wrappers)


def _private_sources(link):
    # A private TB may copy code or verify the public member's original bytes.
    result = {member.source_uid for region in link.firmware_regions for member in region.members}
    result.update(v.src_uid for v in link.variants)
    return result


def _unit_edits(unit, bindings, reasons, *, full_key_only=False):
    from .analysis.lookup_state import prove_lookup_state

    tails = lookup_tails(unit)
    if not tails:
        return []
    if (unit.meta_status != "ok" or not unit.reloc.relocatable or unit.pool_start is None
            or unit.native_fragments or unit.stub_start is not None):
        reasons["unsupported_source"] += len(tails)
        return []
    fields = defaultdict(list)
    for p in unit.pool:
        fields[p.slot_off].append(p)
    helpers = {h.id: h for h in unit.bindings.helpers}
    tc = bindings.source.header.code_address + unit.tc_offset
    proposed = []
    for tail in tails:
        slot, call = tail.pool_slot_off, tail.off + 3
        binding = helpers[tail.helper_id]
        users = fields[slot]
        if (len(users) != 1 or users[0].user_field_off != call + 2 or users[0].nlong != 1
                or users[0].data0 != bindings.helper or (users[0].rtype, users[0].addend) != (2, -4)
                or not unit.pool_start <= slot <= unit.pool_end - 8 or (tc + slot) % 8
                or int.from_bytes(unit.code[slot:slot + 8], "little") != bindings.helper
                or call + 6 + int.from_bytes(tail.raw[5:9], "little", signed=True) != slot
                or tail.func != bindings.helper or binding.func != tail.func
                or binding.symbol != "helper_lookup_tb_ptr" or binding.module != bindings.module):
            reasons["ambiguous_pool_binding"] += 1
            continue
        proof = prove_lookup_state(unit, call, code_address=bindings.source.header.code_address,
                                   layout=bindings.layout, cpu_model=bindings.cpu_model)
        if proof is None or (full_key_only and proof.live_thumb):
            reasons["unproved_state"] += 1
            continue
        target = ((bindings.helper, "helper_lookup_tb_ptr") if full_key_only else
                  bindings.wrappers.get((proof.flags, proof.cs_base, proof.live_thumb)))
        if target is None:
            reasons["no_runtime_wrapper"] += 1
            continue
        proposed.append((slot, call, target))
    if not proposed:
        return []
    # Independently verify all native readers in the body and memory slow paths.
    # The capture's pool annotates uses, but an omitted/aliased use cannot share
    # a slot whose value is about to be replaced.
    code_end = unit.ldst_end
    if not 0 < code_end <= unit.pool_start:
        reasons["unknown_code_boundary"] += len(proposed)
        return []
    ops = sweep(unit.code[:code_end], tc)
    if not ops or any(i.bad for i in ops) or ops[-1].end != tc + code_end:
        reasons["unknown_code_boundary"] += len(proposed)
        return []
    edits = []
    for slot, call, target in proposed:
        users = [i for i in ops if i.rip_target is not None and
                 i.rip_target < tc + slot + 8 and
                 i.rip_target + max(1, i.rip_mem.size) > tc + slot]
        if len(users) != 1 or users[0].address != tc + call or users[0].rip_target != tc + slot:
            reasons["ambiguous_pool_binding"] += 1
            continue
        edits.append((slot, call, target))
    return edits


def _external_arena_targets(snapshot, *, link=None):
    """Respect captured references from any other unit into a public constant pool."""
    base = snapshot.header.code_address
    limit = base + snapshot.header.code_size
    targets = set()
    from itertools import chain

    changed = (u for u in getattr(link, "effective", {}).values()
               if u.content_hash != snapshot.unit(u.uid).content_hash)
    for unit in chain(snapshot.units(), changed):
        low = base + unit.tb_offset
        high = base + unit.end_offset
        # PC-relative references to the local pool stay within their own TB and
        # are verified independently against the disassembly in _unit_edits.
        for target in (row.value for row in unit.sites):
            if base <= target < limit and not low <= target < high:
                targets.add(target)
        for pool in unit.pool:
            if base <= pool.data0 < limit and not low <= pool.data0 < high:
                targets.add(pool.data0)
    return sorted(targets)


def _with_native_targets(targets, src, link):
    # Native graphs can introduce absolute relocations without a captured site.
    base = src.header.code_address
    end = base + src.header.code_size
    return sorted(set(targets).union(
        f.target_abs for other in link.effective.values() for f in other.reloc.fixups
        if f.target_abs is not None and base <= f.target_abs < end))


def _interior_reference(targets, address, size):
    i = bisect_right(targets, address)
    return i < len(targets) and targets[i] < address + size


def rebind_public(link, bindings):
    """Rewrite only the callee address in an exclusively owned lookup pool slot."""
    src = bindings.source
    private = _private_sources(link)
    external_targets = _external_arena_targets(src, link=link)
    native_targets = None
    reasons = Counter()
    symbols_used = Counter()
    rows = []
    outputs = []
    for linked in link.units:
        unit = src.unit(linked.uid)
        if (unit.uid in private
                or (linked.moved and (unit.uid in link.grown or unit.uid in link.rewritten))
                or (not linked.moved and (linked.record != unit.record
                                          or linked.body != unit.code + unit.search))):
            reasons["changed_or_private_units"] += 1
            outputs.append(linked)
            continue

        edits = _unit_edits(unit, bindings, reasons)
        placed = unit
        refs = external_targets
        if edits and linked.moved:
            placed = verified_whole_tb_move(unit, linked)
            if placed is None:
                reasons["changed_or_private_units"] += 1
                outputs.append(linked)
                continue
            original = set(edits)
            edits = [e for e in _unit_edits(placed, bindings, reasons) if e in original]
            if native_targets is None:
                native_targets = _with_native_targets(external_targets, src, link)
            refs = native_targets
        if not edits:
            outputs.append(linked)
            continue
        # A foreign entry can bypass the entry proof or alias the target word.
        offsets = (unit.tc_offset, placed.tc_offset) if linked.moved else (unit.tc_offset,)
        if any(_interior_reference(refs, src.header.code_address + off, len(linked.body))
               for off in offsets):
            reasons["external_interior_reference"] += len(edits)
            outputs.append(linked)
            continue
        body = bytearray(linked.body)
        for slot, call, (address, symbol) in edits:
            body[slot:slot + 8] = address.to_bytes(8, "little")
            symbols_used[symbol] += 1
            rows.append((unit.uid, call, slot, symbol))
        outputs.append(replace(linked, body=bytes(body), rebound_helper_slots=tuple(
            (slot, bindings.helper, target[0]) for slot, _, target in edits)))
    link.units = tuple(outputs)
    link.rebound_lookup_slots = len(rows)
    if rows and link.ext is not None:
        link.ext = replace(link.ext, checksum=None,
                           artifact_id8=_artifact_id8(link.ext, link.units, link.variants))
    affected = sorted({r[0] for r in rows})
    return {"affected": affected, "public_sites": len(rows),
            "public_units": len(affected), "wrappers": dict(sorted(symbols_used.items())),
            "refusals": dict(sorted(reasons.items())), "edit_digest": sha256_id(canonical_json(rows))}
