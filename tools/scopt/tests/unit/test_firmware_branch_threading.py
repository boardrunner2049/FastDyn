"""The Jcc may only bypass the unconditional edge already in its own inline context."""

from dataclasses import replace
from struct import pack, unpack_from
from types import SimpleNamespace

import pytest
from scopt.analysis.firmware_branch_threading import (
    condition_fields,
    plan_threads,
    thread_condition,
)
from scopt.formats.enums import Encoding, ExitKind, SiteKind
from scopt.model.firmware_region import (
    FirmwareMemberPatch,
    FirmwareRegionEdge,
    FirmwareRegionMember,
    FirmwareRegionPlan,
)
from scopt.model.unit import Site


def source():
    base, tc, off, slot = 0x4000_0000, 0x100, 0x20, 0x41
    code = bytearray(0x60)
    code[off : off + 6] = bytes.fromhex("0f8c") + pack("<i", slot - 1 - off - 6)
    code[slot - 1] = 0xE9
    site = Site(
        off + 2, off, 4, Encoding.REL32, SiteKind.LABEL_JCC, 0, base + tc + slot - 1, 0, slot - 1 - off - 6
    )
    unit = SimpleNamespace(
        tc_offset=tc,
        code=bytes(code),
        sites=(site,),
        meta_status="ok",
        insns=[SimpleNamespace(host_start=15, host_end=len(code))],
        native_fragments=(),
        splice_applied=False,
    )
    exit_ = SimpleNamespace(kind=ExitKind.GOTO_TB, id="x1", insn=0, insn_offset=slot)
    return unit, exit_, base


def test_threading_binds_context_and_preserves_every_other_byte():
    unit, exit_, base = source()
    member = FirmwareRegionMember("src", "", None, (), "caller")
    local = replace(member, source_uid="dst", inline_context=("call",), role="callee")
    taken = FirmwareRegionEdge(0, "x1", "branch", 1, 0x1234)
    public = replace(taken, target_member=None, kind="side_exit")
    guarded = replace(taken, guarded=True)
    plan = FirmwareRegionPlan(
        None, (member, local), (taken, public, guarded), 0, trusted=True, trusted_entry_offset=15
    )
    changed, count = plan_threads(plan, {"src": unit}, {}, lambda _: (exit_,), base)
    assert count == 1
    assert changed.edges[0].threaded_conditions == (0x22,)
    assert changed.edges[1:] == (public, guarded)
    code = bytearray(unit.code)
    slot = exit_.insn_offset
    struct_target = 12345
    code[slot : slot + 4] = pack("<i", struct_target - slot - 4)
    original = bytes(code)
    thread_condition(code, 0x22, slot)
    assert 0x22 + 4 + unpack_from("<i", code, 0x22)[0] == struct_target
    assert code[:0x22] == original[:0x22] and code[0x26:] == original[0x26:]
    patched = replace(
        member, patches=(FirmwareMemberPatch(0x20, original[0x20:0x26], bytes(6), "bf_jcc_to_nop"),)
    )
    assert (
        plan_threads(replace(plan, members=(patched, local)), {"src": unit}, {}, lambda _: (exit_,), base)[1]
        == 0
    )


def test_refuses_prefix_or_unverified_branch_or_wrong_slot():
    unit, exit_, base = source()
    (site,) = unit.sites
    for bad in [
        replace(site, insn_idx=None),
        replace(site, kind=SiteKind.LDST_FAST_JCC),
        replace(site, value=site.value + 1),
        replace(site, enc=Encoding.REL8),
    ]:
        unit.sites = (bad,)
        assert not condition_fields(unit, exit_, base)
    with pytest.raises(ValueError):
        thread_condition(bytearray(unit.code), 0x22, exit_.insn_offset + 1)
