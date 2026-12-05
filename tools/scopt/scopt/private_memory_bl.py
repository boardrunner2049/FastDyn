"""Route residual memory calls at a private-region boundary through public TBs.

The trusted v7 member entry skips the IRQ poll and I/O setup and has no
host-PC recovery table. A public memory slot needs those facilities. Retire a
terminal copy only when its public implementation can install the slot. All
incoming edges revert to the ordinary captured transfer, so the public TB
remains subject to normal lookup, entry, MMIO replay, and link retirement.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

from .formats.region_v1 import unit_exits
from .formats.sc_records import ScRecord
from .memory_bl import _memory_calls, chain_memory_public
from .multi_bl import chain_public


def terminal_sources(plan):
    """An identity may appear in many regions. Every copy must be replaceable."""
    candidates = set()
    pinned = set(plan.grow) | set(plan.rewrites) | {v.src_uid for v in plan.variants}
    for region in plan.firmware_regions:
        internal = {e.source_member for e in region.edges if e.target_member is not None}
        for i, member in enumerate(region.members):
            if region.trusted and i != region.entry_member and i not in internal:
                candidates.add(member.source_uid)
            else:
                pinned.add(member.source_uid)
    return candidates - pinned


def route_terminal_sources(plan, selected):
    """Restore original exits to each removed member and renumber survivor edges."""
    regions = []
    removed = Counter()
    incoming = []
    for region in plan.firmware_regions:
        keep = [i for i, m in enumerate(region.members) if m.source_uid not in selected]
        if len(keep) == len(region.members):
            regions.append(region)
            continue
        index = {old: new for new, old in enumerate(keep)}
        edges = []
        for edge in region.edges:
            if edge.source_member not in index:
                assert edge.target_member is None
                continue
            if edge.target_member is not None and edge.target_member not in index:
                target = region.members[edge.target_member].source_uid
                incoming.append((region.region_id, region.members[edge.source_member].source_uid,
                                 edge.exit_id, target))
                edge = replace(edge, kind="side_exit", target_member=None, guarded=False,
                               refusal_reason="recoverable_public_memory_call")
            edges.append(replace(edge, source_member=index[edge.source_member],
                                 target_member=index.get(edge.target_member)))
        removed.update(m.source_uid for m in region.members if m.source_uid in selected)
        regions.append(replace(region, members=tuple(region.members[i] for i in keep),
                               entry_member=index[region.entry_member], edges=tuple(edges)))
    # Required to enforce the memory-specialization admission bit with SC7.
    return replace(plan, firmware_regions=tuple(regions), force_semantic_table=True), removed, incoming


def link_private_frontier(plan, original, binding, relink, multi_bl=None):
    def preview(link):
        copy = replace(link)
        if multi_bl is not None:
            chain_public(copy, multi_bl)
        return copy

    candidates = terminal_sources(plan)
    if candidates:
        # This hypothetical link is never published. Preserve all occupied
        # private spans, external references and placement checks during pricing.
        trial = _memory_calls(preview(original), binding, preflight_frontier=candidates)
        candidates.intersection_update(trial["affected"])
    while candidates:
        proposed, removed, incoming = route_terminal_sources(plan, candidates)
        linked = relink(proposed)
        if not linked.ok:
            break
        # Final geometry can differ after removing members. Only publish sources
        # whose slot fits the final layout with every normal check enabled.
        final = preview(linked)
        emitted = set(chain_memory_public(final, binding)["affected"])
        if candidates <= emitted:
            by_uid = {u.uid: u for u in final.units}
            sites = []
            for uid in sorted(candidates):
                record = ScRecord.from_bytes(by_uid[uid].record)
                src = binding.source.unit(uid)
                sites.append({"uid": uid, "guest_pc": src.vaddrs[0],
                              "guest_target": src.static_exits[0].dest_vaddr,
                              "copies_removed": removed[uid],
                              "public_tc_offset": record.tc_offset,
                              "jump_opcode_offset": record.tc_offset + record.jmp_insn_offset[0] - 1})
            edges = []
            for region_id, uid, exit_id, target in incoming:
                source = binding.source.unit(uid)
                kind = next(e.kind.value for e in unit_exits(source) if e.id == exit_id)
                edges.append({"original_region": region_id, "source": uid, "exit": exit_id,
                              "original_transfer": kind, "public_target": target})
            region_changes = [{"original": old.region_id, "published": new.region_id}
                              for old, new in zip(plan.firmware_regions, proposed.firmware_regions)
                              if old is not new]
            return proposed, linked, {"sites": sites, "incoming_edges": edges,
                                      "changed_regions": region_changes}
        candidates.intersection_update(emitted)
    return plan, original, {"sites": [], "incoming_edges": [], "changed_regions": []}
