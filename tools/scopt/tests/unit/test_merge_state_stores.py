from dataclasses import replace
from types import SimpleNamespace

import pytest

from scopt.analysis.exit_facts import _transfer
from scopt.analysis.hconst import _State, _step, decode_one
from scopt.analysis.hostops import EnvAccess, HostOp, OpKind, _Builder
from scopt.formats.envlayout_v1 import EnvField, EnvLayout
from scopt.passes.merge_state_stores import merged_pair, store_pairs
from scopt.validate_sym.equiv import check_equiv
from scopt.validate_sym.mutants import MINI_EXE, MINI_LAYOUT, SynthContract, SynthUnit
from scopt.validate_sym.program import patched


def store(off, field, disp, val):
    addr = bytes((0x45, disp)) if 0 <= disp < 128 else b"\x85" + disp.to_bytes(4, "little", signed=True)
    raw = b"\xc7" + addr + val.to_bytes(4, "little")
    op = HostOp(off, len(raw), "", OpKind.ENV_STORE_IMM, "insn", 0, imm=val,
                env=(EnvAccess(field, disp, 4, "w", True),))
    return raw, op


def words(low, high, reverse=False, disp=0x210):
    values = [("CF", disp, low), ("VF", disp + 4, high)]
    if reverse:
        values.reverse()
    a, first = store(0, *values[0])
    b, second = store(len(a), *values[1])
    return a + b, first, second


@pytest.mark.parametrize("reverse", (False, True))
@pytest.mark.parametrize("low,high", [(1, 0), (0, 0), (0x7fffffff, 0),
                                      (0x80000000, 0xffffffff), (0xffffffff, 0xffffffff)])
def test_merge_and_prove_both_words_for_all_entries(reverse, low, high):
    raw, a, b = words(low, high, reverse)
    new = merged_pair(raw, a, b)
    assert len(new) == len(raw)
    u = SynthUnit("two-stores")
    u.a.raw(raw)
    u.goto_tb(0, 0x8000)
    original = u.build()
    check = dict(layout=MINI_LAYOUT, contract=SynthContract(True))
    assert check_equiv(original, patched(original, [(0, new)]), {}, **check).status == "equivalent"
    wrong = bytearray(new)
    wrong[7] ^= 1
    assert check_equiv(original, patched(original, [(0, wrong)]), {}, **check).status == "mismatch"


def test_rejects_wrong_sign_extension_alignment_address_and_fields():
    for low, high in [(1, 1), (0x80000000, 0), (0x7fffffff, 0xffffffff)]:
        assert merged_pair(*words(low, high)) is None
    assert merged_pair(*words(0, 0, disp=4)) is None
    code, a, b = words(0, 0, disp=8)
    assert merged_pair(code, a, b)
    assert merged_pair(code, a, replace(b, insn=1)) is None
    assert merged_pair(code, a, replace(b, log=0)) is None
    for change in ({"field": "regs[15]"}, {"width": 2}, {"disp": 16}, {"exact": False}):
        assert merged_pair(code, a, replace(b, env=(replace(b.env[0], **change),))) is None
    assert merged_pair(b"\x64" + code[1:], a, b) is None


def test_anchors_and_alternate_entries_preserved():
    raw, a, b = words(1, 0)
    host = SimpleNamespace(ok=True, ops=(a,b))
    graph = SimpleNamespace(ok=True, successors=lambda *args, **kwargs: (1,),
                            predecessors=lambda *args, **kwargs: (0,))
    u = SimpleNamespace(uid="T", meta_status="ok", tc_offset=0, tc_size=len(raw), pool_start=None,
                        code=raw, sites=(), opmarks=(), recovery=(), reloc=SimpleNamespace(
                            relocatable=True, fixups=()), insns=(SimpleNamespace(host_start=0, host_end=len(raw)),))
    assert len(list(store_pairs(u, host, graph, 0, set()))) == 1
    assert not list(store_pairs(u, host, graph, 4096, {4096 + a.end}))
    u.opmarks = (SimpleNamespace(host_off=a.end),)
    assert not list(store_pairs(u, host, graph, 0, set()))
    u.opmarks = ()
    graph.predecessors = lambda *args, **kwargs: (0, 3)
    assert not list(store_pairs(u, host, graph, 0, set()))


def test_subsequent_local_and_exit_analyses_see_both_constant_values():
    low, high = 0x81234567, 0xffffffff
    code = merged_pair(*words(low, high))
    layout = EnvLayout.build(exe_sha256=MINI_EXE, sizes={}, env_offset_in_cpu=0, neg_offset_in_cpustate=0,
                             fields=(EnvField("CF", "env", 0x210, 4, 4), EnvField("VF", "env", 0x214, 4, 4)))
    unit = SimpleNamespace(tc_offset=0, bindings=SimpleNamespace(helpers=()))
    decoder = _Builder(unit, layout, 0)
    ins = decode_one(code, 0, len(code))
    op = decoder._type(ins, 0, "insn", 0, None, None, None, (), {}, {})
    assert op.kind == OpKind.ENV_STORE_PAIR_IMM and op.store_field is None
    assert not decoder.reasons
    assert [(a.field, op.immediate_word(a)) for a in op.env] == [("CF", low), ("VF", high)]
    state, _ = _step(SimpleNamespace(ops=[op]), 0, code, _State(), frozenset(("CF", "VF")))
    assert dict(state.env) == {"CF": low, "VF": high}
    env = {}
    _transfer(op, {}, env, [])
    assert {k: v[1] for k, v in env.items()} == dict(state.env)


@pytest.mark.parametrize("facts,removed", [({"CF": 1, "VF": 0}, True), ({"CF": 1}, False),
                                           ({"VF": 0}, False), ({"CF": 1, "VF": 4}, False)])
def test_private_copy_needs_both_incoming_values_to_elide_wide_store(facts, removed):
    from scopt.analysis.hcfg import build_hcfg
    from scopt.analysis.hconst import build_hconst
    from scopt.analysis.hostops import UnitHostOps
    from scopt.passes.region_cleanup import RegionStateForward

    wide = merged_pair(*words(1, 0))[:11]
    code = wide + bytes.fromhex("e900000000")
    writes = (EnvAccess("CF", 0x210, 4, "w", True), EnvAccess("VF", 0x214, 4, "w", True))
    ops = (HostOp(0, len(wide), "mov", OpKind.ENV_STORE_PAIR_IMM, "insn", 0, imm=1, env=writes),
           HostOp(len(wide), 5, "jmp", OpKind.EXIT_JMP, "exit_stub", 0, sites=("EXIT_TB_EPI_JMP",)))
    host = UnitHostOps("dst", "ok", (), ops, (), 0, len(code), len(code), None, len(code), 1, 0, None)
    cfg = build_hcfg(host)
    state = build_hconst(host, cfg, facts, code=code)
    vv = SimpleNamespace(src=SimpleNamespace(uid="dst"), variant_id="private", factrefs=(), code=code,
                         analyses=lambda: (host, cfg, None, state))
    region = SimpleNamespace(allows=lambda a, b: True)
    ctx = SimpleNamespace(params={}, analysis=lambda *args: SimpleNamespace(value=region))
    patches = []
    RegionStateForward().run(vv, ctx, SimpleNamespace(pure_rewrite=lambda patch, **kw: patches.append(patch)))
    assert len(patches) == int(removed)
