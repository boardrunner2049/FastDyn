"""Order private firmware-region members using estimated internal edge traffic."""

from collections.abc import Mapping
from dataclasses import replace

from ..link import MEMBER_CODE_ALIGN
from ..model.firmware_region import FirmwareRegionPlan
from ..model.unit import TBUnit
from .firmware_profit import RegionEstimate


def place_region_members(plan: FirmwareRegionPlan, estimate: RegionEstimate,
                         units: Mapping[str, TBUnit]) -> tuple[FirmwareRegionPlan, int]:
    """Keep the public entry first. Move members only for a lower weighted distance.

    Sizes are source-code extents rounded to member alignment. Return guards
    can grow during final linking, so the distance is a selection estimate.
    Member identities and logical edges survive the physical permutation.
    """
    count = len(plan.members)
    successors = [[] for _ in plan.members]
    transfers = []
    for edge_index, flow, _ in estimate.edge_saved:
        edge = plan.edges[edge_index]
        src, dst = edge.source_member, edge.target_member
        if flow > 0 and dst is not None and src != dst:
            successors[src].append((-flow, dst))
            transfers.append((src, dst, flow))
    if not transfers:
        return plan, 0
    for edges in successors:
        edges.sort()
    seeds = sorted(range(count), key=lambda i: (-estimate.member_flow[i], i))
    order = []
    seen = set()
    for seed in [plan.entry_member, *seeds]:
        current = seed
        while current not in seen:
            order.append(current)
            seen.add(current)
            following = next((dst for _, dst in successors[current] if dst not in seen), None)
            if following is None:
                break
            current = following

    def distance(sequence):
        positions = [0] * count
        offset = 0
        for i in sequence:
            positions[i] = offset
            size = units[plan.members[i].source_uid].tc_size
            offset += (size + MEMBER_CODE_ALIGN - 1) // MEMBER_CODE_ALIGN * MEMBER_CODE_ALIGN
        return sum(flow * abs(positions[dst] - positions[src]) for src, dst, flow in transfers)

    if distance(order) >= distance(range(count)):
        return plan, 0
    new_index = {old: new for new, old in enumerate(order)}
    edges = tuple(replace(edge, source_member=new_index[edge.source_member],
                          target_member=new_index[edge.target_member] if edge.target_member is not None else None)
                  for edge in plan.edges)
    result = replace(plan, members=tuple(plan.members[i] for i in order), edges=edges,
                     entry_member=new_index[plan.entry_member])
    return result, sum(i != old for i, old in enumerate(order))
