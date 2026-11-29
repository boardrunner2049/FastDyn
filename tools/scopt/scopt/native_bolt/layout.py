"""Native layout passes over WHOPR region and member identities, using the scopt linker."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from scopt.formats.sc_records import ScRecord
from scopt.link import NativeLinkerV2, round_up
from scopt.model.firmware_region import FirmwareRegionMember
from scopt.passes.bolt_copy_layout import reorder_region
from scopt.passes.cluster import pettis_hansen


def cluster(nodes, edges, heat):
    weights = {pair: (count, 0) for pair, count in edges.items() if pair[0] != pair[1]}
    chains, _ = pettis_hansen(nodes, weights, heat)
    return [n for chain in chains for n in chain]


def two_block_loops(region, weight):
    succ = [set() for _ in region.members]
    pred = [set() for _ in region.members]
    for e in region.edges:
        succ[e.source_member].add(e.target_member)
        if e.target_member is not None:
            pred[e.target_member].add(e.source_member)
    order = list(range(len(succ)))
    swaps = 0
    for body in range(1, len(succ)):
        if len(succ[body]) != 1 or pred[body] != succ[body]:
            continue
        head = next(iter(succ[body]))
        if head is None or head in (0, body) or len(succ[head]) != 2:
            continue
        leave = next(n for n in succ[head] if n != body)
        b, h = order.index(body), order.index(head)
        if (weight[head, body] >= weight[head, leave]) == (b > h):
            order[b], order[h] = order[h], order[b]
            swaps += 1
    return order, swaps


class AlignHotMembers(NativeLinkerV2):
    """Reserve padding *inside* the previous body as required by the v7 contiguous ABI."""

    def _layout_firmware_region(
        self, plan, effective, guarded_fields, start, by_uid, *, alias
    ):
        if alias or not plan.trusted:
            raise ValueError(
                "native alignment requires independently described trusted members"
            )
        units = list(effective)
        cursor = round_up(start + len(units) * self.header.tb_size, 16)
        for idx, u in enumerate(units[:-1]):
            cursor = round_up(cursor, 16)
            end = cursor + u.tc_size
            if (plan.callsite.callsite_id, idx + 1) in self.hot:
                size = round_up(end, 64) - round_up(end, 16)
                if size:
                    rec = ScRecord.from_bytes(u.record)
                    rec = rec.replace(
                        tc_size=u.tc_size + size, end_offset=u.end_offset + size
                    ).with_checksum()
                    units[idx] = replace(
                        u,
                        code=u.code + b"\x90" * size,
                        tc_size=u.tc_size + size,
                        end_offset=u.end_offset + size,
                        record=rec.to_bytes(),
                    )
                    self.stats["padding_bytes"] += size
                    self.stats["aligned_members"] += 1
                    end += size
            cursor = end
        return super()._layout_firmware_region(
            plan, units, guarded_fields, start, by_uid, alias=alias
        )


class TrimUnreachable(NativeLinkerV2):
    def _layout_firmware_region(
        self, plan, effective, guarded_fields, start, by_uid, *, alias
    ):
        from .opportunities import reachable_size

        args = (plan, effective, guarded_fields, start, by_uid)
        members, end = super()._layout_firmware_region(*args, alias=alias)
        if alias or not plan.trusted:
            return members, end
        sizes = [
            reachable_size(
                m,
                ScRecord.from_bytes(by_uid[m.source_uid].record),
                self.header.code_address,
                self.stats,
            )
            for m in members
        ]
        if all(m.tc_size == size for m, size in zip(members, sizes)):
            return members, end
        packed, new_end = super()._layout_firmware_region(
            *args, alias=alias, code_sizes=sizes
        )
        self.stats["region_span_bytes_saved"] += end - new_end
        return packed, new_end


@dataclass(frozen=True, slots=True)
class TailReplica(FirmwareRegionMember):
    predecessor: int

    @property
    def identity(self):
        return self.source_uid, self.inline_context, self.predecessor

    def to_json(self):
        return {
            **FirmwareRegionMember.to_json(self),
            "replica_predecessor": self.predecessor,
        }


def duplicate_tails(region, weights, stats, sizes):
    pred = defaultdict(set)
    for e in region.edges:
        if e.target_member is not None:
            pred[e.target_member].add(e.source_member)
    candidates = sorted(
        (
            (count, a, b)
            for (a, b), count in weights.items()
            if a != b and b != 0 and len(pred[b]) > 1 and sizes[b] <= 192
        ),
        reverse=True,
    )
    members = list(region.members)
    edges = list(region.edges)
    order = list(range(len(members)))
    used = set()
    for count, a, b in candidates:
        if a in used or b in used or order.index(b) == order.index(a) + 1:
            continue
        if not any(e.source_member == a and e.target_member == b for e in edges):
            continue
        original = members[b]
        replica = TailReplica(
            original.source_uid,
            original.source_hash,
            original.source_key,
            original.inline_context,
            original.role,
            a,
        )
        k = len(members)
        members.append(replica)
        edges = [
            replace(e, target_member=k)
            if e.source_member == a and e.target_member == b
            else e
            for e in edges
        ]
        edges.extend(
            replace(e, source_member=k) for e in region.edges if e.source_member == b
        )
        order.insert(order.index(a) + 1, k)
        used.update((a, b))
        stats["duplicated_members"] += 1
        if len(used) >= 4:
            break
    if len(members) == len(region.members):
        return region
    return reorder_region(
        replace(region, members=tuple(members), edges=tuple(edges)), order
    )


def fold_equivalent_members(region, stats):
    """Fold leaves with identical source, guards, guest targets and successor identities."""
    exits = defaultdict(list)
    for e in region.edges:
        exits[e.source_member].append(
            (
                e.exit_id,
                e.kind,
                e.target_member,
                e.guest_target,
                e.guarded,
                e.refusal_reason,
            )
        )
    representatives = {}
    mapped = {}
    keep = []
    for i, m in enumerate(region.members):
        # Linker guard selection is per (source, exit ID, guest destination).
        key = (m.source_uid, m.source_hash, tuple(sorted(exits[i], key=repr)))
        if key in representatives:
            mapped[i] = representatives[key]
            stats["folded_members"] += 1
        else:
            mapped[i] = representatives[key] = len(keep)
            keep.append(i)
    if len(keep) == len(region.members):
        return region
    keep_set = set(keep)
    edges = tuple(
        replace(
            e,
            source_member=mapped[e.source_member],
            target_member=None if e.target_member is None else mapped[e.target_member],
        )
        for e in region.edges
        if e.source_member in keep_set
    )
    return replace(region, members=tuple(region.members[i] for i in keep), edges=edges)


def native_layout(snapshot, plan, offsets, graph, name):
    from .compact import CompactPrivateMembers

    groups = defaultdict(dict)
    owner = {}
    heat = {}
    for n, node in enumerate(graph["nodes"]):
        ident = node["id"]
        if ident[0] == "member":
            _, region, i = ident
            groups[region][i] = n
            owner[n] = region
        heat[n] = node["count"]
    weights = defaultdict(Counter)
    transfers = Counter()
    for e in graph["edges"]:
        a, b = e["src"], e["dst"]
        if a not in owner or b not in owner:
            continue
        ra, rb = owner[a], owner[b]
        if ra == rb:
            weights[ra][graph["nodes"][a]["id"][2], graph["nodes"][b]["id"][2]] += e[
                "count"
            ]
        else:
            transfers[ra, rb] += e["count"]
    regions = []
    stats = Counter()
    for region in plan.firmware_regions:
        site = region.callsite.callsite_id
        loc = groups[site]
        h = {idx: heat[n] for idx, n in loc.items()}
        orig = list(range(len(loc)))
        order = orig
        if name == "IdenticalCodeFolding":
            region = fold_equivalent_members(region, stats)
        if name == "TailDuplication":
            region = duplicate_tails(
                region,
                weights[site],
                stats,
                {i: graph["nodes"][n]["size"] for i, n in loc.items()},
            )
        if name == "ReorderBasicBlocks":
            unlocked = orig[1:]
            w = {p: c for p, c in weights[site].items() if 0 not in p}
            order = [0] + cluster(unlocked, w, h)
        elif name == "SplitFunctions":
            cutoff = max(h.values()) / 100
            order = (
                [0]
                + [i for i in orig[1:] if h[i] >= cutoff]
                + [i for i in orig[1:] if h[i] < cutoff]
            )
            stats["cold_members"] += sum(h[i] < cutoff for i in orig[1:])
        elif name == "LoopInversionPass":
            order, swaps = two_block_loops(region, weights[site])
            stats["swaps"] += swaps
        stats["positions_changed"] += sum(i != j for i, j in zip(order, orig))
        regions.append(reorder_region(region, order) if order != orig else region)
    if name in ("ReorderFunctions", "WholeCacheReorderFunctions"):
        # Equal public entry keys share activation priority. Keep each list in input order.
        roots = defaultdict(list)
        for r in regions:
            roots[r.members[0].source_uid].append(r)
        root_of = {
            r.callsite.callsite_id: uid for uid, group in roots.items() for r in group
        }
        edges = Counter()
        for (s, d), count in transfers.items():
            edges[root_of[s], root_of[d]] += count
        h = {
            uid: sum(heat[groups[r.callsite.callsite_id][0]] for r in group)
            for uid, group in roots.items()
        }
        regions = [r for uid in cluster(roots, edges, h) for r in roots[uid]]
        stats["regions_reordered"] = sum(
            r != orig for r, orig in zip(regions, plan.firmware_regions)
        )
    placement = None
    if name == "WholeCacheReorderFunctions":
        from scopt.model.snapshot import WorkingSet

        units = {u.slot: u for u in snapshot.units()}
        public = {
            i: units[n["id"][1]].uid
            for i, n in enumerate(graph["nodes"])
            if n["id"][0] == "public"
            and units[n["id"][1]].reloc.relocatable
            and not units[n["id"][1]].native_fragments
            and not units[n["id"][1]].splice_applied
        }
        transfers = Counter()
        for e in graph["edges"]:
            a, b = e["src"], e["dst"]
            if a in public and b in public:
                transfers[a, b] += e["count"]
        ordered = tuple(public[i] for i in cluster(public, transfers, heat))
        placement = WorkingSet(snapshot, sections={"hot": ordered})
        stats["public_ordered"] = len(ordered)
    cls = {
        "AlignerPass": AlignHotMembers,
        "CompactRemoveNops": CompactPrivateMembers,
        "CompactShortenInstructions": CompactPrivateMembers,
        "EliminateUnreachableBlocks": TrimUnreachable,
        "IndirectCallPromotion": PromoteHelperCalls,
        "RetpolineInsertion": RetpolineHelperCalls,
    }.get(name, NativeLinkerV2)
    linker = cls(
        snapshot,
        replace(plan, firmware_regions=tuple(regions)),
        offsets=offsets,
        placement=placement,
        derive_captures=False,
    )
    linker.mode = name
    linker.stats = stats
    if name == "AlignerPass":
        threshold = sorted(heat[n] for n in owner)[int(len(owner) * 0.9)]
        linker.hot = {
            (site, i)
            for site, items in groups.items()
            for i, n in items.items()
            if heat[n] >= threshold
        }
        linker.stats = stats
    link = linker.link()
    if not link.ok:
        raise ValueError(str(link.failures))
    return link, stats


class PromoteHelperCalls(NativeLinkerV2):
    """Keep the helper return PC fixed and give each bound callee one regional veneer."""

    def _layout_firmware_region(
        self, plan, effective, guarded_fields, start, by_uid, *, alias
    ):
        import struct

        import iced_x86 as ix

        from .instructions import pool_constant

        args = (plan, effective, guarded_fields, start, by_uid)
        members, end = super()._layout_firmware_region(*args, alias=alias)
        if alias or not plan.trusted:
            return members, end
        sites = []
        for idx, m in enumerate(members):
            u = m.effective_unit
            if u.native_fragments or u.splice_applied or u.stub_start is not None:
                continue
            ip = self.header.code_address + m.tc_offset
            for i in ix.Decoder(64, m.code[: u.ldst_end], ip=ip):
                if i.code == ix.Code.CALL_RM64 and i.len == 6:
                    target = pool_constant(i, m.code, ip, u)
                    if target is not None:
                        sites.append((idx, i.ip - ip, target))
        if not sites:
            return members, end
        literals = list(dict.fromkeys(target for _, _, target in sites))
        last = effective[-1]
        thunks = [self.thunk(target) for target in literals]
        extra = sum(map(len, thunks))
        rec = (
            ScRecord.from_bytes(last.record)
            .replace(tc_size=last.tc_size + extra, end_offset=last.end_offset + extra)
            .with_checksum()
        )
        grown = replace(
            last,
            record=rec.to_bytes(),
            code=last.code + bytes(extra),
            tc_size=last.tc_size + extra,
            end_offset=last.end_offset + extra,
        )
        members, end = super()._layout_firmware_region(
            plan, [*effective[:-1], grown], guarded_fields, start, by_uid, alias=alias
        )
        code = [bytearray(m.code) for m in members]
        island = members[-1].tc_offset + last.tc_size
        veneer = {}
        cursor = 0
        for target, thunk in zip(literals, thunks):
            veneer[target] = island + cursor
            off = last.tc_size + cursor
            code[-1][off : off + len(thunk)] = thunk
            cursor += len(thunk)
        for idx, off, target in sites:
            src = members[idx].tc_offset + off
            code[idx][off : off + 6] = b"\x90\xe8" + struct.pack(
                "<i", veneer[target] - (src + 6)
            )
        self.stats["promoted_calls"] += len(sites)
        self.stats["veneer_bytes"] += extra
        return tuple(replace(m, code=bytes(b)) for m, b in zip(members, code)), end

    @staticmethod
    def thunk(target):
        return bytes.fromhex("ff2500000000") + target.to_bytes(8, "little")


class RetpolineHelperCalls(PromoteHelperCalls):
    @staticmethod
    def thunk(target):
        # CALL setup. Speculation returns into PAUSE/LFENCE/JMP. Architecturally
        # replace that return slot with the bound target, preserving r11 and flags.
        return (
            bytes.fromhex("e807000000 f390 0faee8 ebf9 4153 49bb")
            + target.to_bytes(8, "little")
            + bytes.fromhex("4c895c2408 415b c3")
        )
