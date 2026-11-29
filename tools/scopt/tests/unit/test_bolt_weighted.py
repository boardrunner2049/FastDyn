"""Focused checks at the BOLT/QEMU control-flow and profile boundaries."""

from types import SimpleNamespace

import pytest
from experiments.bolt_relink import Unsupported, correspondence
from experiments.bolt_weighted import Body, branch_bias, chain_symbol, emit
from scopt.decode.x86 import sweep
from scopt.formats.enums import SiteKind


def fork_body():
    # test eax,eax; jne right; inc ebx; jmp rax; right: dec ebx; jmp rdx
    raw = bytes.fromhex("85c07504ffc3ffe0ffcbffe2")
    sites = {off: SimpleNamespace(kind=SiteKind.GOTO_PTR) for off in (6, 10)}
    return Body(SimpleNamespace(slot=0), SimpleNamespace(), sweep(raw, 0), sites, ())


def test_full_body_inversion_and_indirect_exits():
    rewritten = bytes.fromhex("85c07403ffcbc3ffc3c3")
    nodes, reverse, _ = correspondence(fork_body(), rewritten, 0x1000, {}, {})
    assert nodes[reverse[2]].taken == reverse[4]
    assert nodes[reverse[2]].fall == reverse[8]
    assert nodes[reverse[6]].source.reg_target == "rax"
    assert nodes[reverse[10]].source.reg_target == "rdx"


def test_branch_condition_mutation_is_rejected():
    rewritten = bytes.fromhex("85c07c03ffcbc3ffc3c3")
    with pytest.raises(Unsupported, match="different branch condition"):
        correspondence(fork_body(), rewritten, 0x1000, {}, {})


def test_self_chain_is_visible_as_mutable_exit():
    marker, external = chain_symbol(7, 1, {(7, 1): 7})
    assert external and marker != "sc_public_7"
    assert chain_symbol(7, 1, {(7, 1): 8}) == ("sc_public_8", False)


def test_profile_counts_the_fast_fallthrough_into_a_merge(tmp_path):
    # test; jne slow; inc eax; join: jmp rax; slow: dec eax; jmp join.
    code = bytes.fromhex("85c07504ffc0ffe0ffc8ebfa")
    sites = {
        2: SimpleNamespace(kind=SiteKind.LDST_FAST_JCC),
        6: SimpleNamespace(kind=SiteKind.GOTO_PTR),
    }
    tb = SimpleNamespace(vaddr=0, ldst_end=len(code), insn0_start=0, static_exits=())
    unit = SimpleNamespace(slot=0, record=SimpleNamespace(cs_base=0, flags=0, cflags=0))
    body = Body(unit, tb, sweep(code, 0), sites, ())
    emit([body], tmp_path)
    data = set((tmp_path / "heuristic.fdata").read_text().splitlines())
    assert "1 sc_public_0 2 1 sc_public_0 8 0 1" in data
    assert "1 sc_public_0 4 1 sc_public_0 6 0 1023" in data


def test_guest_backedge_bias_follows_the_exit_destination():
    body = fork_body()
    body.tb.vaddr = 32
    body.tb.static_exits = [
        SimpleNamespace(slot=0, dest_vaddr=16),
        SimpleNamespace(slot=1, dest_vaddr=64),
    ]
    body.sites = {
        6: SimpleNamespace(kind=SiteKind.GOTO_TB, aux=0),
        10: SimpleNamespace(kind=SiteKind.GOTO_TB, aux=1),
    }
    assert branch_bias(body)[2] == 0.2


def test_static_lookup_heat_does_not_replace_the_runtime_jump(tmp_path):
    from experiments.bolt_weighted import guest_graph

    record = SimpleNamespace(cs_base=0, flags=0, cflags=0)
    source = Body(
        SimpleNamespace(slot=2, record=record),
        SimpleNamespace(
            vaddr=32, static_exits=[SimpleNamespace(slot=255, dest_vaddr=16)], ldst_end=2, insn0_start=0
        ),
        sweep(b"\xff\xe0", 0),
        {0: SimpleNamespace(kind=SiteKind.GOTO_PTR)},
        (),
    )
    dest = Body(
        SimpleNamespace(slot=3, record=record),
        SimpleNamespace(vaddr=16, static_exits=(), ldst_end=2, insn0_start=0),
        sweep(b"\xff\xe2", 0),
        {0: SimpleNamespace(kind=SiteKind.GOTO_PTR)},
        (),
    )
    targets, heat = guest_graph([source, dest])
    assert targets == {(2, 255): 3} and heat[3] > heat[2]
    emit([source, dest], tmp_path)
    assert "1 sc_public_2 0 1 sc_public_3 0" in (tmp_path / "heuristic.fdata").read_text()
    nodes, _, _ = correspondence(source, b"\xc3", 0x1000, {}, targets)
    assert nodes[0x1000].source.raw == b"\xff\xe0"
