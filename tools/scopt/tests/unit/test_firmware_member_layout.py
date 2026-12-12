from types import SimpleNamespace

from scopt.analysis.firmware_member_layout import place_region_members
from scopt.ids import TBKey
from scopt.model.firmware_region import (
    FirmwareCallSite, FirmwareRegionEdge, FirmwareRegionMember, FirmwareRegionPlan,
)


def region():
    key = TBKey(0, None, 0, 0, 0)
    call = FirmwareCallSite("entry", "hash", key, "bl", 0, 4, bytes(4), 16, 8, "image", (), ())
    members = (
        FirmwareRegionMember("entry", "hash", key, (), "caller"),
        FirmwareRegionMember("shared", "hash", key, ("cold",), "callee"),
        FirmwareRegionMember("shared", "hash", key, ("hot",), "callee"),
    )
    edges = (
        FirmwareRegionEdge(0, "call", "call", 2, 16),
        FirmwareRegionEdge(2, "loop", "branch", 2, 16),
        FirmwareRegionEdge(2, "return", "return", 1, 8, guarded=True),
        FirmwareRegionEdge(1, "exit", "side_exit", None, None, refusal_reason="missing_capture"),
    )
    return FirmwareRegionPlan(call, members, edges, 0, trusted=True)


def test_places_hot_successor_next_to_entry_and_preserves_all_edge_contexts():
    plan = region()
    estimate = SimpleNamespace(edge_saved=((0, 50, 50), (1, 100, 100), (2, 1, 1)), member_flow=(50, 1, 100))
    units = {uid: SimpleNamespace(tc_size=23) for uid in plan.source_uids}
    placed, moved = place_region_members(plan, estimate, units)
    assert moved == 2
    assert placed.members == (plan.members[0], plan.members[2], plan.members[1])
    assert placed.members[placed.entry_member] == plan.members[plan.entry_member]
    for old, new in zip(plan.edges, placed.edges, strict=True):
        assert placed.members[new.source_member] == plan.members[old.source_member]
        if old.target_member is None:
            assert new.target_member is None
        else:
            assert placed.members[new.target_member] == plan.members[old.target_member]
        assert (old.kind, old.exit_id, old.guest_target, old.guarded, old.refusal_reason) == (
            new.kind, new.exit_id, new.guest_target, new.guarded, new.refusal_reason)


def test_retains_input_order_on_equal_distance_and_without_internal_flow():
    plan = region()
    units = {uid: SimpleNamespace(tc_size=16) for uid in plan.source_uids}
    for flows in (((2, 1, 1),), (), ((1, 40, 40), (3, 1, 1))):
        estimate = SimpleNamespace(edge_saved=flows, member_flow=(0, 1, 5))
        placed, moved = place_region_members(plan, estimate, units)
        assert placed is plan and moved == 0
