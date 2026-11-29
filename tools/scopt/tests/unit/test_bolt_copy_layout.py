"""Regression checks for constrained BOLT placement of O4's private code."""

from dataclasses import dataclass

import pytest
from experiments import bolt_layout_bridge
from scopt.model.firmware_region import FirmwareRegionEdge
from scopt.passes.bolt_copy_layout import reorder_region


@dataclass(frozen=True)
class Region:
    members: tuple
    edges: tuple
    entry_member: int = 0


def test_copy_reorder_preserves_side_exits_and_each_internal_target():
    edges = (
        FirmwareRegionEdge(0, "x0", "call", 1, 0x200),
        FirmwareRegionEdge(1, "x1", "return", 2, 0x120),
        FirmwareRegionEdge(2, "x0", "side_exit", None, None),
    )
    source = Region(("entry", "callee", "continuation"), edges)
    result = reorder_region(source, [0, 2, 1])
    assert result.members == ("entry", "continuation", "callee")
    for before, after in zip(edges, result.edges, strict=True):
        assert source.members[before.source_member] == result.members[after.source_member]
        if before.target_member is None:
            assert after.target_member is None
        else:
            assert source.members[before.target_member] == result.members[after.target_member]
    for invalid in ([1, 0, 2], [0, 2, 2], [0, 1], [False, 1, 2]):
        with pytest.raises(ValueError, match="order"):
            reorder_region(source, invalid)


def test_bridge_passes_only_placeable_functions_and_edges_to_each_elf(tmp_path, monkeypatch):
    nodes = [{"size": 64, "count": n} for n in (23, 18, 9, 2, 1)]
    graph = {
        "nodes": nodes,
        "operation": "cache-directed-layout",
        "placement_groups": [[2, 0], [4, 1]],
        "edges": [{"src": 0, "dst": dst, "offset": 8, "count": 1} for dst in (1, 2, 3)],
    }
    requests = []

    def order(request, directory, bolt):
        requests.append(request)
        return [1, 0]

    monkeypatch.setattr(bolt_layout_bridge, "function_order", order)
    assert bolt_layout_bridge.placement_order(graph, tmp_path, "unused") == [0, 2, 1, 4, 3]
    assert requests[0]["edges"] == [{"src": 1, "dst": 0, "offset": 8, "count": 1}]
    assert requests[1]["edges"] == []
    assert requests[0]["nodes"] == [nodes[2], nodes[0]]
