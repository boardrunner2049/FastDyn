from dataclasses import replace

import pytest

from scopt.analysis.native_edge import _register_move
from scopt.validate_sym.equiv import check_native_successor, native_exit_states
from scopt.validate_sym.program import Program, patched

JUMP = bytes.fromhex("e9 00 00 00 00")


def block(code, *, base=0x2000, slots=None):
    if isinstance(code, str):
        code = bytes.fromhex(code)
    if slots is None:
        slots = {len(code): 0}
        code += JUMP
    return Program("fixture", code, base, base - 0x80, base + len(code), 0, None, goto_tb=slots)


def test_predecessor_register_forwarding_is_edge_specific():
    # test ecx,ecx; jz second; mov eax,[rbp+8]; slot 0; mov eax,5; slot 1
    src = block(bytes.fromhex("85 c9 74 08 8b 45 08") + JUMP + bytes.fromhex("b8 05 00 00 00") + JUMP,
                base=0x1000, slots={7: 0, 17: 1})
    dst = block("8b 5d 08")
    trial = patched(dst, [(0, _register_move("eax", "ebx", 3))])
    for slot, expected in ((0, "equivalent"), (1, "mismatch")):
        paths, refusal = native_exit_states(src, slot)
        assert refusal is None and len(paths) == 1
        assert check_native_successor(paths, dst, trial).status == expected


@pytest.mark.parametrize("body, offset, replacement", [
    ("b8 05 00 00 00 8b 5d 08", 5, "89 c3 90"),  # intervening register overwrite
    ("89 44 24 20", 0, "0f 1f 40 00"),           # outgoing frame
    ("89 4d 08", 0, "0f 1f 00"),                 # outgoing CPU state
    ("89 c2", 0, "66 90"),                        # outgoing host register
    ("39 c0", 0, "85 c0"),                        # outgoing zero flag
])
def test_composed_proof_keeps_later_continuation_state(body, offset, replacement):
    paths, failure = native_exit_states(block("8b 45 08", base=0x1000), 0)
    assert failure is None
    dst = block(body)
    trial = patched(dst, [(offset, bytes.fromhex(replacement))])
    assert check_native_successor(paths, dst, trial).status == "mismatch"


def test_distinguish_unit_local_addresses_across_edge():
    # Both LEAs designate offset zero of their own TB. These are different addresses.
    lea = "48 8d 05 79 ff ff ff"
    paths, failure = native_exit_states(block(lea, base=0x1000), 0)
    assert failure is None
    dst = block(lea)
    assert check_native_successor(paths, dst, patched(dst, [(0, bytes.fromhex("0f1f8000000000"))])).status == "mismatch"


def test_unsupported_unreached_or_duplicate_slots_fail_closed():
    unsupported = block("0f 0b")
    duplicate = block(JUMP + JUMP, slots={0: 0, 5: 0})
    unreached = replace(duplicate, goto_tb={0: 0, 5: 1})
    for src, slot in ((unsupported, 0), (duplicate, 0), (unreached, 1)):
        states, refusal = native_exit_states(src, slot)
        assert not states and refusal.status == "inconclusive"
    states, _ = native_exit_states(block("", base=0x1000), 0)
    assert check_native_successor(states, unsupported, unsupported).status == "inconclusive"


def test_all_incoming_paths_and_budget():
    # The two sides of the branch join before the same native slot.
    src = block("85 c9 74 03 8b 45 08", base=0x1000)
    states, failure = native_exit_states(src, 0)
    assert failure is None and len(states) == 2
    dst = block("8b 5d 08")
    assert check_native_successor(states, dst, dst, max_paths=1).status == "inconclusive"
    assert check_native_successor(states, dst, dst, max_paths=2).ok
    assert check_native_successor(states, dst, patched(dst, [(0, bytes.fromhex("89 c3 90"))])).rejected


@pytest.mark.parametrize("src,dst,size,expect", [
    ("r12d", "ebx", 3, "4489e3"), ("eax", "r13d", 3, "4189c5"),
    ("r15d", "r12d", 3, "4589fc"), ("ebx", "eax", 3, "89d890"),
    ("r12d", "ebx", 2, None),
])
def test_register_encoding(src, dst, size, expect):
    code = _register_move(src, dst, size)
    assert (code.hex() if code else None) == expect


def test_registered_jump_bytes_and_identity_are_observable():
    paths, _ = native_exit_states(block("", base=0x1000), 0)
    dst = block("")
    assert check_native_successor(paths, dst, patched(dst, [(1, b"\x01")])).rejected
    assert check_native_successor(paths, dst, replace(dst, goto_tb={0: 1})).rejected


def test_32_bit_self_copy_clears_high_bits_even_when_low_word_matches():
    # Source only writes the low word to env, preserving the original RAX.
    paths, _ = native_exit_states(block("89 45 08", base=0x1000), 0)
    dst = block("8b 45 08")
    assert check_native_successor(paths, dst, patched(dst, [(0, bytes.fromhex("89 c0 90"))])).ok
    assert check_native_successor(paths, dst, patched(dst, [(0, bytes.fromhex("0f 1f 00"))])).rejected


def test_unknown_path_stays_in_the_universal_proof():
    # Branch on a real helper's opaque return. One arm overwrites eax while
    # the other loads the field. The solver cannot decide that predicate.
    from hostsym.solver import check_path
    from scopt.validate_sym.program import HelperRef

    raw = bytes.fromhex("e8 fb ff 00 00 85 c0 74 03 8b 45 08") + JUMP
    src = replace(block(raw, base=0x1000, slots={12: 0}), helpers={0x11000: HelperRef(1, "helper", 0)})
    states, failure = native_exit_states(src, 0)
    assert failure is None and len(states) == 2 and all(check_path(st.cond) == "unknown" for st in states)
    dst = block("8b 5d 08")
    assert check_native_successor(states, dst, dst).ok
    assert check_native_successor(states, dst, patched(dst, [(0, bytes.fromhex("89 c3 90"))])).rejected


def test_rank_native_slots_by_normal_exact_counts():
    from scopt.analysis.native_edge import ranked_native_slots

    edge = dict(src="a", dst="b", phase=1, kind="chain1", status="exact", count=17, flags=[])
    data = [edge, dict(edge, dst="irq", flags=["irq"]), dict(edge, phase=0, count=200),
            dict(edge, src="b", dst="x"), dict(edge, src="b", dst="y"),
            dict(edge, src="c", status="lower_bound"), dict(edge, src="d", count=23),
            dict(edge, src=None), dict(edge, kind="lookup")]
    assert ranked_native_slots(data, 1) == [(23, "d", 1, "b"), (17, "a", 1, "b")]


def test_only_plain_unreferenced_guest_field_moves_are_proposed():
    from types import SimpleNamespace

    from scopt.analysis.hostops import EnvAccess, HostOp, OpKind
    from scopt.analysis.native_edge import _proposals
    from scopt.validate_sym.state import State

    raw = bytes.fromhex("89 45 08")
    op = HostOp(0, 3, "mov [rbp+8],eax", OpKind.ENV_STORE_REG, "insn", 0,
                env=(EnvAccess("regs[2]", 8, 4, "w", True),))
    unit = SimpleNamespace(code=raw, tc_offset=0x80, tc_size=3, pool_start=None, sites=(),
                           reloc=SimpleNamespace(relocatable=True, fixups=()), meta_status="ok",
                           recovery=(), opmarks=(), insns=(SimpleNamespace(host_start=0, host_end=3),))
    regs = State.initial().regs
    samples = {0: [(regs["rax"], regs, ())]}

    def proposals(ops=(op,), targets=()):
        return list(_proposals(unit, SimpleNamespace(ops=ops), samples, 0x1000, set(targets)))

    assert [(r[1], r[2], r[3]) for r in proposals()] == [("redundant-store", "eax", bytes.fromhex("0f1f00"))]
    assert not proposals(targets=(0x1081,))
    assert not proposals(ops=(replace(op, log=0),))
    assert not proposals(ops=(replace(op, env=(replace(op.env[0], field="regs[15]"),)),))
    unit.reloc.fixups = (SimpleNamespace(field_off=1, width=2, target_abs=None),)
    assert not proposals()
    unit.reloc.fixups = ()
    unit.code = bytes.fromhex("89 45 0c")
    assert not proposals()  # captured field offset and actual operand disagree


def test_destination_identity_includes_pc_context_and_recorded_slot(monkeypatch):
    from types import SimpleNamespace

    from scopt.analysis import native_edge
    from scopt.ids import TBKey
    from scopt.model.unit import StaticExit

    src = SimpleNamespace(key=TBKey(0x2020, None, 0x100, 4, 0), meta_status="ok",
                          reloc=SimpleNamespace(relocatable=True), native_fragments=(), stub_start=None,
                          splice_applied=False, static_exits=(StaticExit(1, True, 0, 0x1008),), vaddrs=(0x1020,))
    dst = SimpleNamespace(**vars(src))
    dst.uid, dst.key, dst.vaddrs = "dst", replace(src.key, page_addr0=0x2008), (0x1008,)
    snap = SimpleNamespace(unit=lambda _: dst, header=SimpleNamespace(target_page_bits=12))
    row = {"exit": {"kind": "goto_tb", "slot": 1}, "resolution": "candidates_unique",
           "candidates": ["dst"], "dest_vaddr": "0x1008"}
    monkeypatch.setattr(native_edge, "static_edges", lambda *_: [row])
    assert native_edge._destination(snap, src, 1) is dst
    original = src.key
    for key in (replace(original, cs_base=8), replace(original, flags=0), replace(original, cflags=1),
                replace(original, page_addr1=0x3000), replace(original, page_addr0=0x4020)):
        src.key = key
        with pytest.raises(ValueError):
            native_edge._destination(snap, src, 1)
    src.key = original
    src.static_exits = (StaticExit(1, False, 0, 0x1008),)
    with pytest.raises(ValueError):
        native_edge._destination(snap, src, 1)
