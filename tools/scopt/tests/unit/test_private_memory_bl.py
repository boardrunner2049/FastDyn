from dataclasses import replace

from scopt.analysis.firmware_calls import discover_firmware_calls
from tests.synth.firmware_regions import build_firmware_region
from scopt.link import B3Plan, VariantSpec
from scopt.private_memory_bl import route_terminal_sources, terminal_sources

from .test_firmware_region_format import _snapshot


def test_shared_terminal_identity_requires_every_copy_to_be_eligible():
    snapshot, image = _snapshot()
    calls = discover_firmware_calls(snapshot, image)
    region = replace(build_firmware_region(snapshot, image, calls, calls.calls[0]), trusted=True)
    terminal = region.members[2].source_uid
    plan = B3Plan(firmware_regions=(region,))
    assert terminal_sources(plan) == {terminal}
    for pinned in (
        replace(plan, firmware_regions=(region, replace(region, trusted=False))),
        replace(plan, firmware_regions=(region, replace(region, entry_member=2))),
        replace(plan, variants=(VariantSpec(terminal, "pred", 0),)),
        replace(plan, grow={terminal: ()}),
    ):
        assert not terminal_sources(pinned)

    # The same UID still has a working internal successor in another context.
    second = replace(region, edges=(*region.edges, replace(region.edges[0], source_member=2)))
    assert not terminal_sources(replace(plan, firmware_regions=(region, second)))


def test_routing_restores_the_original_predecessor_exit():
    snapshot, image = _snapshot()
    calls = discover_firmware_calls(snapshot, image)
    region = replace(build_firmware_region(snapshot, image, calls, calls.calls[0]), trusted=True)
    terminal = region.members[2].source_uid
    plan, removed, incoming = route_terminal_sources(B3Plan(firmware_regions=(region,)), {terminal})
    new, = plan.firmware_regions
    assert new.members == region.members[:2] and new.entry_member == region.entry_member
    assert new.edges[0] == region.edges[0]
    assert new.edges[1] == replace(region.edges[1], guarded=False, kind="side_exit", target_member=None,
                                   refusal_reason="recoverable_public_memory_call")
    assert removed == {terminal: 1}
    assert incoming == [(region.region_id, region.members[1].source_uid, region.edges[1].exit_id, terminal)]
