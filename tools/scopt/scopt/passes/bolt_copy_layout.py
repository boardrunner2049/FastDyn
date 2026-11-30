"""Synthetic layout profile for the distinct native bodies in a composed O4 cache."""

import subprocess
import time
from collections import Counter, defaultdict
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from ..analysis.firmware_calls import (
    compatible_units,
    firmware_compatibility_index,
    selected_firmware_units,
)
from ..formats.region_v1 import unit_exits_at
from ..formats.sc_records import ScRecord
from .base import Budgets, EditKind, Outcome, PassDescriptor, PassResult
from .llvm_layout import _bridge_order

ORDER_KEY = "bolt_member_orders"


def reorder_region(region, order):
    """Keep the loader's entry at index zero and retarget every local edge."""
    if (
        len(order) != len(region.members)
        or any(type(index) is not int for index in order)
        or sorted(order) != list(range(len(order)))
        or order[0] != region.entry_member
    ):
        raise ValueError("invalid BOLT private member order")
    indices = {old: new for new, old in enumerate(order)}
    edges = tuple(
        replace(
            e,
            source_member=indices[e.source_member],
            target_member=None if e.target_member is None else indices[e.target_member],
        )
        for e in region.edges
    )
    return replace(
        region, members=tuple(region.members[i] for i in order), entry_member=0, edges=edges
    )


def synthetic_graph(snapshot, linked):
    """Resolve the compiled private jumps first. Model residual and public transfers by TB key."""
    units = {u.uid: u for u in snapshot.units()}
    nodes, exits, unknown = [], [], []

    def node(label, size):
        i = len(nodes)
        nodes.append({"id": label, "size": size, "count": 0})
        exits.append([])
        unknown.append(0)
        return i

    public, code_bias = {}, {}
    destinations = firmware_compatibility_index(tuple(units.values()))
    for body in linked.units:
        u = units[body.uid]
        r = ScRecord.from_bytes(body.record)
        public[u.uid] = node(["public", body.slot], (r.end_offset - r.tb_offset + 63) // 64 * 64)
        code_bias[public[u.uid]] = r.tc_offset - r.tb_offset
    variants = {
        v.key: node(["variant", v.index], v.end_offset - v.tb_offset) for v in linked.variants
    }
    for v in linked.variants:
        code_bias[variants[v.key]] = v.tc_offset - v.tb_offset
    members = {}
    entries = defaultdict(list)
    for r in linked.firmware_regions:
        local = [
            node(["member", r.callsite_id, i], (m.tc_size + 15) // 16 * 16)
            for i, m in enumerate(r.members)
        ]
        members[r.region_id] = local
        entries[r.members[r.entry_member].source_uid].append(local[r.entry_member])

    def dispatch(uid):
        # QEMU installs the first region for each public source.
        targets = entries.get(uid)
        return targets[0] if targets else public[uid]

    variants_by_slot = {(v.pred_uid, v.slot_n): variants[v.key] for v in linked.variants}

    @lru_cache(None)
    def original_exits(uid):
        return unit_exits_at(units[uid])

    def edges_for(idx, uid, overrides, extra=()):
        u = units[uid]
        pc = u.vaddrs[0] if u.vaddrs else None

        def add(off, addr, target):
            if target is None:
                unknown[idx] += 1
            else:
                bias = 4 if addr is not None and pc is not None and addr <= pc else 1
                exits[idx].append((off + code_bias.get(idx, 0), target, bias))

        def resolve(addr):
            matches = compatible_units((), u, addr, index=destinations)
            return dispatch(matches[0]) if len(matches) == 1 else None

        for off, e in original_exits(uid):
            if e.id in overrides:
                field, dest = overrides[e.id]
                add(field - 1, e.static_dest_vaddr, dest)
            elif e.static_dest_vaddr is not None:
                add(off, e.static_dest_vaddr, resolve(e.static_dest_vaddr))
            elif e.kind.value in ("goto_ptr", "exit_null"):
                unknown[idx] += 1
        for off, addr, target in extra:
            add(off, addr, resolve(addr) if target is None else target)

    guarded = defaultdict(list)
    by_offset = {u.new_tb_offset: u.uid for u in linked.units}
    for s in (linked.ext.slots if linked.ext else ()):
        uid = by_offset[s.src_tb_offset]
        r = ScRecord.from_bytes(linked.units[public[uid]].record)
        guarded[uid].append(
            (r.jmp_insn_offset[s.slot_n] - 1, s.target_vaddr, variants_by_slot.get((uid, s.slot_n)))
        )
    for uid, idx in public.items():
        edges_for(idx, uid, {}, guarded[uid])
    for v in linked.variants:
        edges_for(variants[v.key], v.src_uid, {}, guarded[v.src_uid])
    for r in linked.firmware_regions:
        local = members[r.region_id]
        for i, m in enumerate(r.members):
            overrides = {eid: (field, local[target]) for eid, field, target in m.patched_edges}
            edges_for(local[i], m.source_uid, overrides)

    # Seed dispatchable public entries once, never give each clone a copy of its
    # source's count. Damping makes closed loops finite and unknown exits lose flow.
    seed = [0.0] * len(nodes)
    roots, _ = selected_firmware_units(tuple(units.values()))
    for u in roots:
        seed[dispatch(u.uid)] += 1
    # Give structurally possible cold edges a small prior. Divide one prior
    # per source among its copies so emitting more copies cannot multiply it.
    copies = {uid: [idx] for uid, idx in public.items()}
    for v in linked.variants:
        copies[v.src_uid].append(variants[v.key])
    for r in linked.firmware_regions:
        for idx, member in zip(members[r.region_id], r.members):
            copies[member.source_uid].append(idx)
    for instances in copies.values():
        for idx in instances:
            seed[idx] += 0.01 / len(instances)

    heat = seed[:]
    divisors = [max(1, unknown[i] + sum(w for _, _, w in row)) for i, row in enumerate(exits)]
    for _ in range(48):
        nxt = seed[:]
        for i, row in enumerate(exits):
            flow = 0.9 * heat[i] / divisors[i]
            for _, dst, weight in row:
                nxt[dst] += flow * weight
        heat = nxt
    edges = []
    for i, row in enumerate(exits):
        nodes[i]["count"] = round(heat[i] * 100000000)
        weights = Counter()
        for off, dst, w in row:
            weights[off, dst] += w
        for (off, dst), weight in sorted(weights.items()):
            count = round(0.9 * heat[i] * weight * 100000000 / divisors[i])
            if count:
                edges.append({"src": i, "dst": dst, "offset": off, "count": count})
    return (
        {"operation": "cache-directed-layout", "version": 1, "nodes": nodes, "edges": edges},
        public,
        members,
    )


class BoltCopyLayout:
    descriptor = PassDescriptor(
        name="bolt-copy-layout",
        version=1,
        capabilities=frozenset({EditKind.ANNOTATE, EditKind.LAYOUT_ORDER}),
        budgets=Budgets(max_wall_s=300),
        requires=(("annotations", 1),),
        invalidates=frozenset({"annotations", "layout"}),
        params_schema={"bridge": str, "place_public": bool},
    )

    def run(self, snap, ctx, edits):
        from ..link import NativeLinkerV2
        from ..manager_b3 import materialize

        if ctx.b3_state is None or not ctx.params.get("bridge"):
            raise ValueError("bolt-copy-layout needs a composed cache and a BOLT bridge")
        plan = materialize(ctx.b3_state, ctx.b3).plan
        if not plan.firmware_regions or not all(r.trusted for r in plan.firmware_regions):
            raise ValueError("bolt-copy-layout requires trusted firmware regions")
        # Member skip changes directory flags, while local patched jumps and sizes
        # come from the actual member units in either descriptor representation.
        from ..validate import member_slot_skip_decision

        plan.member_slot_skip, _ = member_slot_skip_decision(
            "on", ctx.b3.env.runtime or ctx.b3.snapshot.runtime, ctx.b3.env.member_skip_exes
        )
        if not plan.member_slot_skip:
            raise ValueError("bolt-copy-layout needs the O4 member-skip runtime")
        linked = NativeLinkerV2(
            ctx.b3.snapshot, plan, offsets=ctx.b3.offsets, derive_captures=False
        ).link()
        if not linked.ok or linked.ext is None:
            raise ValueError(f"could not preview composed cache: {linked.failures}")
        graph, public, members = synthetic_graph(ctx.b3.snapshot, linked)
        classes = ctx.analysis("annotations", snap).value
        movable = [
            uid
            for uid in public
            if classes.get(uid, {}).get("hotness") == "hot"
            and snap.is_relocatable(uid)
            and not snap.is_pinned(uid)
        ]
        place_public = ctx.params.get("place_public", True)
        if place_public and not movable:
            raise ValueError("bolt-copy-layout requires classified movable public TBs")
        # QEMU requires contiguous regions with the entry first. Give BOLT only
        # realizable degrees of freedom, keeping all other bodies in the flow model.
        groups = [[public[uid] for uid in movable] if place_public else []]
        for region in plan.firmware_regions:
            group = members[region.region_id]
            groups.append([idx for i, idx in enumerate(group) if i != region.entry_member])
        graph["placement_groups"] = groups
        try:
            order = _bridge_order(
                Path(ctx.params["bridge"]).resolve(strict=True),
                graph,
                max(1.0, ctx.deadline - time.monotonic()),
            )
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or b"").decode(errors="replace").strip()
            return PassResult(Outcome.FAILED, "bolt_bridge_failed", detail[-2000:])
        rank = {idx: pos for pos, idx in enumerate(order)}
        if place_public:
            edits.layout_order("hot", sorted(movable, key=lambda uid: rank[public[uid]]))
        by_root = defaultdict(dict)
        for region in plan.firmware_regions:
            local = members[region.region_id]
            root = region.members[region.entry_member].source_uid
            by_root[root][region.region_id] = [region.entry_member] + sorted(
                (i for i in range(len(local)) if i != region.entry_member),
                key=lambda i: rank[local[i]],
            )
        for uid, orders in by_root.items():
            edits.annotate(uid, ORDER_KEY, orders)
        return PassResult(
            Outcome.CANDIDATE,
            "synthetic_copy_layout",
            stats={
                "nodes": len(order),
                "edges": len(graph["edges"]),
                "public_ordered": len(groups[0]),
                "private_members": sum(map(len, members.values())),
                "variants": len(linked.variants),
            },
        )


PASSES = (BoltCopyLayout,)
