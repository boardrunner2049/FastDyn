"""Private member specialization on nested calls, joins, barriers and residuals."""
from types import SimpleNamespace as NS

import pytest

from scopt.analysis import firmware_member_cleanup as m
from scopt.analysis.hostops import EnvAccess, HostOp, OpKind as K, UnitHostOps
from scopt.formats.enums import SiteKind
from scopt.model.firmware_region import FirmwareRegionEdge


FLAGS = frozenset(("CF", "PF", "AF", "ZF", "SF", "OF"))
JUMP = bytes.fromhex("e900000000")


def edge(i, j, ident="x0"):
    return FirmwareRegionEdge(i, ident, "side_exit" if j is None else "call", j, None)


def plan(uids, edges, **kwargs):
    return NS(members=[NS(source_uid=u) for u in uids], edges=edges, entry_member=0,
              trusted=True, complete=True, trusted_entry_offset=0, **kwargs)


def op(off, sz, text, kind, **kwargs):
    return HostOp(off, sz, text, kind, "insn", 0, **kwargs)


def source(uid, code, ops, *, sites=()):
    exit_off = len(code)
    code += JUMP
    ops += [op(exit_off, len(JUMP), "jmp", K.JMP, sites=("GOTO_TB",), site_auxs=(0,))]
    u = NS(uid=uid, code=code, native_fragments=(), splice_applied=False,
           insn0_start=0, body_end=len(code), ldst=(), sites=sites, meta_status="ok",
           bindings=NS(helpers=()), recovery=(), pool=(), opmarks=(), insns=[NS(host_start=0, host_end=len(code))],
           reloc=NS(fixups=()), exit_field=exit_off+1)
    h = UnitHostOps(uid, "ok", (), tuple(ops), (), 0, len(code), len(code), None,
                    len(code), 1, 0, None)
    return u, h


def producer(uid, value):
    val = int(value).to_bytes(4, "little")
    return source(uid, bytes.fromhex("c78500010000") + val, [
        op(0, 10, "mov dword ptr [rbp+0x100],imm", K.ENV_STORE_IMM, imm=value,
           env=(EnvAccess("regs[0]", 256, 4, "w", True),))])


def consumer(uid, *, observe_flags=False, zero=False):
    # Both successors of the folded JNE redefine the flags before exit unless
    # observe_flags is set. The test must preserve CMP if an exit sees flags.
    final = b"\x90\x90" if observe_flags else bytes.fromhex("31d2")
    test = 0 if zero else 7
    code = bytes.fromhex("8b8500010000 83f8")+bytes([test])+bytes.fromhex("7502 31d2")+final
    jcc = NS(kind=SiteKind.LABEL_JCC, insn_off=9, field_off=10, width=1)
    ops = [
        op(0, 6, "mov eax,dword ptr [rbp+0x100]", K.ENV_LOAD, dst_reg="eax",
           env=(EnvAccess("regs[0]", 256, 4, "r", True),), regs_written=frozenset({"rax"})),
        op(6, 3, "cmp eax,imm", K.FLAGS, regs_read=frozenset({"rax"}), flags_written=FLAGS),
        op(9, 2, "jne", K.JCC, sites=("LABEL_JCC",), target=13, flags_read=frozenset({"ZF"})),
        op(11, 2, "xor edx,edx", K.OPAQUE, flags_written=FLAGS),
    ]
    if observe_flags:
        ops.extend([op(13, 1, "nop", K.NOP), op(14, 1, "nop", K.NOP)])
    else:
        ops.append(op(13, 2, "xor edx,edx", K.OPAQUE, flags_written=FLAGS))
    return source(uid, code, ops, sites=(jcc,))


def engine(monkeypatch, *units):
    decoded = {u.uid: h for u,h in units}
    monkeypatch.setattr(m, "build_hostops", lambda u, *_: decoded[u.uid])
    monkeypatch.setattr(m, "unit_exits_at", lambda u: [(u.exit_field, NS(kind=NS(value="goto_tb"), id="x0"))])
    return m.FirmwareMemberCleanup({u.uid: u for u,_ in units}, NS(), 0)


def test_nested_contexts_have_independent_callee_code(monkeypatch):
    spec = engine(monkeypatch, producer("set7", 7), producer("set9", 9), consumer("work"))
    p = plan(["set7", "work", "set9", "work"], [edge(0,1), edge(1,2), edge(2,3)])
    patches, stats = spec.analyze(p)
    assert stats["members_changed"] == 2
    assert {q.template_id for q in patches[1]} == {"cp_mov_imm", "bf_jcc_to_nop", "dho_nop"}
    assert {q.template_id for q in patches[3]} == {"cp_mov_imm", "bf_jcc_to_jmp", "dho_nop"}
    assert patches[1][0].new_bytes[:5] == bytes.fromhex("b807000000")
    assert patches[3][0].new_bytes[:5] == bytes.fromhex("b809000000")


def test_backedge_loses_conflicting_fact_and_never_specializes_public_entry(monkeypatch):
    spec = engine(monkeypatch, producer("initial", 7), consumer("work"), producer("next", 9))
    p = plan(["initial", "work", "next"], [edge(0,1), edge(1,2), edge(2,1), edge(2,0), edge(2,None)])
    assert spec.analyze(p)[0] == {}
    assert spec.analyze(plan(["work","initial"], [edge(0,1), edge(1,0)]))[0] == {}


def test_unsupported_exit_has_no_facts_and_residual_is_not_a_predecessor(monkeypatch):
    spec = engine(monkeypatch, producer("set", 7), consumer("work"))
    assert spec.analyze(plan(["set","work"], [edge(0,1,"unmatched")]))[0] == {}
    assert spec.analyze(plan(["set","work"], [edge(0,None)]))[0] == {}


@pytest.mark.parametrize("kind", [K.CALL, K.GUEST_ACCESS, K.HOST_ABS_STORE, K.OPAQUE])
def test_observations_kill_inherited_constants(monkeypatch, kind):
    barrier = source("unknown", b"\x90", [op(0,1,"opaque",kind)])
    spec = engine(monkeypatch, producer("set", 7), barrier, consumer("work"))
    assert spec.analyze(plan(["set","unknown","work"], [edge(0,1),edge(1,2)]))[0] == {}


def test_folded_branch_still_preserves_observable_cmp_flags(monkeypatch):
    spec = engine(monkeypatch, producer("set", 7), consumer("work", observe_flags=True))
    rows, _ = spec.analyze(plan(["set","work"], [edge(0,1)]))
    assert {p.template_id for p in rows[1]} == {"cp_mov_imm","bf_jcc_to_nop"}


def test_refused_branch_patch_keeps_compare(monkeypatch):
    u,h = consumer("work")
    u.opmarks = (NS(host_off=9,kind=None),)
    spec = engine(monkeypatch, producer("set", 7), (u,h))
    rows, _ = spec.analyze(plan(["set","work"], [edge(0,1)]))
    assert {p.template_id for p in rows[1]} == {"cp_mov_imm"}


def test_redundant_store_requires_same_value_on_every_arrival(monkeypatch):
    spec = engine(monkeypatch, producer("a", 7), producer("b", 7), producer("change", 9))
    changes, _ = spec.analyze(plan(["a", "b"], [edge(0, 1)]))
    assert [p.template_id for p in changes[1]] == ["cp_redundant_env_store"]
    assert spec.analyze(plan(["a", "b", "change"],
                             [edge(0, 1), edge(1, 2), edge(2, 1)]))[0] == {}


def test_short_load_uses_rex_register_copy_and_zero_extends(monkeypatch):
    # R9's high half is set.  mov r12d,r9d must zero-extend the loaded low word.
    code = bytes.fromhex("49 c7 c1 ff ff ff ff 44 8b 65 00")
    dst = frozenset({"r12"})
    ops = [
        op(0, 7, "mov r9,0xffffffffffffffff", K.CONST, regs_written=frozenset({"r9"})),
        op(7, 4, "mov r12d,dword ptr [rbp]", K.ENV_LOAD, regs_written=dst, dst_reg="r12d",
           env=(EnvAccess("regs[0]", 0, 4, "r", True),)),
    ]
    spec = engine(monkeypatch, producer("set", 0xffffffff), source("target", code, ops))
    changes, _ = spec.analyze(plan(["set", "target"], [edge(0, 1)]))
    assert any(p.new_bytes == bytes.fromhex("4589cc90") and p.template_id == "cp_from_register"
               for p in changes[1])


def test_dead_register_move_requires_an_overwrite_before_observation(monkeypatch):
    code = bytes.fromhex("89d8 89c8")
    dest = frozenset({"rax"})
    ops = [op(0, 2, "mov eax,ebx", K.COPY, regs_read=frozenset({"rbx"}), regs_written=dest),
           op(2, 2, "mov eax,ecx", K.COPY, regs_read=frozenset({"rcx"}), regs_written=dest)]
    spec = engine(monkeypatch, source("copy", code, ops))
    changes, _ = spec.analyze(plan(["copy"], []))
    assert [(p.host_off, p.template_id) for p in changes[0]] == [(0, "dho_nop")]


def test_forwarded_load_keeps_previously_dead_register_definition(monkeypatch):
    # r9 is redefined after the load. Only the rewritten private load reads
    # the first r9 definition, so original-code liveness alone is insufficient.
    code = bytes.fromhex("41b907000000 448b6500 41b908000000")
    r9 = frozenset({"r9"})
    ops = [op(0, 6, "mov r9d,7", K.CONST, regs_written=r9),
           op(6, 4, "mov r12d,dword ptr [rbp]", K.ENV_LOAD, dst_reg="r12d",
              regs_written=frozenset({"r12"}), env=(EnvAccess("regs[0]", 0, 4, "r", True),)),
           op(10, 6, "mov r9d,8", K.CONST, regs_written=r9)]
    spec = engine(monkeypatch, producer("set", 7), source("copy", code, ops))
    changes, _ = spec.analyze(plan(["set", "copy"], [edge(0, 1)]))
    assert [(p.host_off, p.template_id) for p in changes[1]] == [(6, "cp_from_register")]


@pytest.mark.parametrize("prefix", ["64", "65", "67"])
def test_segment_or_address_size_override_is_an_alias_barrier(monkeypatch, prefix):
    raw = bytes.fromhex(prefix + "8b8500010000")
    alias = source("alias", raw, [op(0, len(raw), "mov eax,dword ptr [rbp+0x100]",
                                     K.ENV_LOAD, dst_reg="eax", regs_written=frozenset({"rax"}),
                                     env=(EnvAccess("regs[0]", 256, 4, "r", True),))])
    spec = engine(monkeypatch, producer("set", 7), alias, consumer("after"))
    changes, _ = spec.analyze(plan(["set", "alias", "after"], [edge(0, 1), edge(1, 2)]))
    assert not changes


def extend_source(*, mark=None, recovery=None, other_entry=False):
    raw = bytes.fromhex("8b5d04 0fb7db 895d04")
    ebx = frozenset({"rbx"})
    access = EnvAccess("regs[1]", 4, 4, "r", True)
    ops = [op(0, 3, "mov ebx,dword ptr [rbp+4]", K.ENV_LOAD, regs_written=ebx,
              dst_reg="ebx", env=(access,)),
           op(3, 3, "movzx ebx,bx", K.OPAQUE, regs_read=ebx, regs_written=ebx),
           op(6, 3, "mov dword ptr [rbp+4],ebx", K.ENV_STORE_REG, src_reg="ebx",
              regs_read=ebx, env=(EnvAccess("regs[1]", 4, 4, "w", True),))]
    if other_entry:
        ops.append(op(9, 2, "jne", K.JCC, target=3, flags_read=frozenset({"ZF"})))
        raw += bytes.fromhex("75f8")
    u,h = source("work", raw, ops)
    if mark is not None:
        u.opmarks = (NS(host_off=mark, kind=None),)
    if recovery is not None:
        u.recovery = (NS(host_return_offset=recovery),)
    return u,h


@pytest.mark.parametrize("value,options,expect", [
    (33124, {}, True), (0x10007, {}, False),
    (33124, {"mark": 3}, False), (33124, {"recovery": 3}, False),
    (33124, {"other_entry": True}, False),
])
def test_consumer_fusion_obeys_entry_recovery_and_value_boundaries(monkeypatch, value, options, expect):
    raw = bytes.fromhex("c74504") + value.to_bytes(4, "little")
    prod = source("producer", raw, [op(0, 7, "mov dword ptr [rbp+4],imm", K.ENV_STORE_IMM,
                  imm=value, env=(EnvAccess("regs[1]", 4, 4, "w", True),))])
    spec = engine(monkeypatch, prod, extend_source(**options))
    changes, stats = spec.analyze(plan(["producer", "work"], [edge(0, 1)]))
    fused = [p for p in changes.get(1, ()) if p.template_id == "cp_load_and_zero_extend"]
    assert bool(fused) == expect
    if expect:
        assert fused[0].old_bytes.hex() == "8b5d040fb7db"
        assert fused[0].new_bytes.hex() == "bb6481000090"
        assert stats["patches_requiring_entry_facts"] == 2
