from collections import Counter
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

ix = pytest.importorskip("iced_x86")
from scopt.model.firmware_region import (
    FirmwareRegionEdge,
    FirmwareRegionMember,
    FirmwareRegionPlan,
)
from scopt.native_bolt.compact import compact
from scopt.native_bolt.instructions import encode, short_form
from scopt.native_bolt.layout import (
    PromoteHelperCalls,
    RetpolineHelperCalls,
    fold_equivalent_members,
)
from scopt.native_bolt.opportunities import live_after, rename_dead_range, reorder_pool


def test_short_branch_keeps_target_and_signed_range():
    for raw, expected in [("0f840a000000", 2), ("0f8400010000", 6)]:
        original = ix.Decoder(64, bytes.fromhex(raw), ip=0x1000).decode()
        new = encode(short_form(original), original.ip)
        assert len(new) == expected
        assert (
            ix.Decoder(64, new, ip=original.ip).decode().near_branch_target
            == original.near_branch_target
        )


def test_literal_permutation_rebinds_every_user():
    # Cold slot first. Two immutable CALL operands share the hotter slot.
    code = (
        bytes.fromhex("ff151a000000 ff1514000000 ff1506000000")
        + bytes(6)
        + b"COOLslotHOT-slot"
    )
    unit = NS(
        stub_start=None,
        inline_start=None,
        native_fragments=(),
        body_end=18,
        ldst_end=18,
        pool=[NS(nlong=1, addend=-4, slot_off=x) for x in (24, 32)],
    )
    counts = Counter()
    new = reorder_pool(code, 0x1000, unit, counts)
    assert new[24:] == b"HOT-slotCOOLslot"
    for left, right in zip(
        ix.Decoder(64, code[:18], ip=0x1000), ix.Decoder(64, new[:18], ip=0x1000)
    ):
        old = left.ip_rel_memory_address - 0x1000
        dest = right.ip_rel_memory_address - 0x1000
        assert code[old : old + 8] == new[dest : dest + 8]
    assert counts["retargeted_pool_users"] == 3


def test_register_rename_requires_dead_low_register():
    code = bytes.fromhex("41b801000000 4589c2 4531c0 31c0 4531d2 c3")
    ops = list(ix.Decoder(64, code, ip=0x1000))
    live = live_after(ops, 0x1000)
    edits = rename_dead_range(ops[:2], 0x1000, live, Counter())
    assert edits and all(n.op0_register != ix.Register.R8D for n in edits.values())
    assert not rename_dead_range(
        ops[:2],
        0x1000,
        {k: set(range(ix.Register.RAX, ix.Register.R15 + 1)) for k in live},
        Counter(),
    )


def test_physical_compaction_retargets_local_control_flow_and_preserves_slot():
    ip = 0x1000
    code = bytes.fromhex("90" * 15 + "e900000000" + "90" + "ffe0")
    unit = NS(
        pool=(),
        ldst=(),
        stub_start=None,
        native_fragments=(),
        splice_applied=False,
        inline_start=None,
        ldst_end=len(code),
        pool_start=None,
        recovery=(),
        reloc=NS(fixups=()),
    )
    empty = NS(jmp_reset_offset=(), jmp_insn_offset=())
    assert (
        len(compact(code, ip, unit, empty, [], "CompactShortenInstructions"))
        == len(code) - 3
    )
    pinned = NS(jmp_reset_offset=(), jmp_insn_offset=(16,))
    assert compact(code, ip, unit, pinned, [], "CompactShortenInstructions") == code
    shortened = compact(code, ip, unit, pinned, [], "CompactRemoveNops")
    assert shortened[:20] == code[:20] and shortened[20:] == bytes.fromhex("ffe0")


def test_folding_preserves_distinct_guest_edges_and_the_entry():
    def m(uid, context):
        return FirmwareRegionMember(uid, "h", "key", (context,), "callee")

    members = (m("entry", "z"), m("same", "a"), m("same", "b"))
    edges = (
        FirmwareRegionEdge(0, "a", "branch", 1, 42),
        FirmwareRegionEdge(0, "b", "branch", 2, 42),
    )
    plan = FirmwareRegionPlan(None, members, edges, 0, trusted=True)
    folded = fold_equivalent_members(plan, Counter())
    assert folded.members == members[:2]
    assert [e.target_member for e in folded.edges] == [1, 1]
    different = replace(
        plan, edges=(*edges, FirmwareRegionEdge(2, "c", "return", 0, 42))
    )
    assert fold_equivalent_members(different, Counter()) is different


def test_bound_veneer_and_speculation_trap_have_the_requested_targets():
    target = 0x55555584AC70
    normal = PromoteHelperCalls.thunk(target)
    assert (
        normal[:6] == bytes.fromhex("ff2500000000")
        and int.from_bytes(normal[6:], "little") == target
    )
    ops = list(ix.Decoder(64, RetpolineHelperCalls.thunk(target), ip=0x1000))
    assert ops[0].near_branch_target == ops[4].ip
    assert ops[3].near_branch_target == ops[1].ip
    assert ops[5].immediate64 == target and ops[-1].mnemonic == ix.Mnemonic.RET


def test_wrapper_inlining_preserves_call_pc_and_requires_exclusive_call_users():
    from scopt.native_bolt.opportunities import inline_tail_wrappers

    old, new = 0x12345678, 0x87654321
    call = bytes.fromhex("ff150a000000")
    unit = NS(pool=[NS(slot_off=16, user_field_off=2, nlong=1)], native_fragments=(),
              splice_applied=False, inline_start=None, stub_start=None, ldst_end=16)
    code = call + b"\x90" * 10 + old.to_bytes(8, "little")
    counts = Counter()
    result = inline_tail_wrappers(code, 0x1000, unit, {old: new}, counts)
    assert result == code[:16] + new.to_bytes(8, "little")
    assert counts["inlined_wrapper_calls"] == 1
    # Another user takes the address of the wrapper. Its identity is observable.
    shared = call + bytes.fromhex("488d0503000000") + code[13:]
    assert inline_tail_wrappers(shared, 0x1000, unit, {old: new}, Counter()) == shared
    unit.pool[0].user_field_off = 3
    assert inline_tail_wrappers(code, 0x1000, unit, {old: new}, Counter()) == code


@pytest.mark.parametrize("middle,allowed", [
    ("90", True), ("ffc0", False), ("894c2412", False), ("eb00", False),
    ("4883ec08", False), ("8911", False), ("894c2418", True),
])
def test_frame_forwarding_requires_a_live_register_and_unmodified_slot(middle, allowed):
    from scopt.native_bolt.opportunities import forward_frame_loads

    code = bytes.fromhex("89442410" + middle + "8b542410")
    ops = list(ix.Decoder(64, code, ip=0x1000))
    edits = forward_frame_loads(ops, 0x1000, set(), Counter())
    assert bool(edits) == allowed
    assert not forward_frame_loads(ops, 0x1000, {len(code) - 4}, Counter())


def test_frame_reload_checks_the_slow_path_and_every_entry():
    from scopt.native_bolt.opportunities import forward_saved_spills

    # Both the TLB-hit path and the returning helper path reach offset 22.
    prefix = bytes.fromhex("4189c4 89442410 85ff 7503 90 eb08")
    suffix = bytes.fromhex("eb00 8b542410 c3")
    empty = (65535, 65535)
    rec = NS(jmp_reset_offset=empty)
    ld = NS(slow_start=14, slow_end=22, raddr_off=22, is_ld=True)
    unit = NS(bindings=NS(helpers=()), pool=(), sites=(), ldst=(ld,))
    def edits(cold):
        ops = list(ix.Decoder(64, prefix + bytes.fromhex(cold) + suffix, ip=0))
        return forward_saved_spills(ops, 0, unit, rec, Counter())
    assert edits("ff1500000000")[22].op1_register == ix.Register.R12D
    # A write to the low byte clobbers the saved 32-bit value.
    assert not edits("41b400 909090")
    # A side entry can skip the defining register copy.
    rec.jmp_reset_offset = (7, 65535)
    assert not edits("ff1500000000")
