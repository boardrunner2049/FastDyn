from dataclasses import replace
from types import SimpleNamespace

from capstone import x86 as X
import pytest

from scopt.analysis.hcfg import build_hcfg
from scopt.analysis.hconst import decode_one
from scopt.analysis.hostops import EnvAccess, HostOp, OpKind, UnitHostOps
from scopt.passes._immediate_consumer import fold_consumer
from scopt.passes._b3util import nops
from scopt.passes.base import Patch
from scopt.manager_b3 import _compose


def pair(use, *, short=False, load_hex=None):
    load = bytes.fromhex(load_hex or ("448b6504" if short else "448ba504000000"))
    code = load + bytes.fromhex(use)
    off = len(load)
    ci = decode_one(code, off, len(code) - off)
    dst = ci.operands[0]
    kind, env = OpKind.OPAQUE, ()
    if dst.type == X.X86_OP_MEM:
        kind, env = OpKind.ENV_STORE_REG, (EnvAccess("regs[0]", dst.mem.disp, 4, "w", True),)
    ops = (HostOp(0, off, "", OpKind.ENV_LOAD, "insn", 0),
           HostOp(off, ci.size, "", kind, "insn", 0, env=env),
           HostOp(len(code), 5, "", OpKind.EXIT_JMP, "exit_stub", 0, sites=("EXIT_TB_EPI_JMP",)))
    code += bytes.fromhex("e900000000")
    host = UnitHostOps("C", "ok", (), ops, (), 0, len(code), len(code), None, len(code), 1, 0, None)
    unit = SimpleNamespace(opmarks=(), recovery=(), reloc=SimpleNamespace(fixups=()))
    live = SimpleNamespace(live_out=[set(), {"CF", "ZF", "OF"}, set()])
    return unit, code, host, build_hcfg(host), live


@pytest.mark.parametrize("use,name,dst", [
    ("4401e3","add","ebx"), ("4509e3","or","r11d"), ("4411e0","adc","eax"),
    ("4519e3","sbb","r11d"), ("4421e3","and","ebx"), ("4529e1","sub","r9d"),
    ("4431e0","xor","eax"), ("4439e3","cmp","ebx"), ("4485e3","test","ebx"),
    ("4585cc","test","r9d"), ("4589e3","mov","r11d"),
])
@pytest.mark.parametrize("value", [1, 127, 128, 0xffffff7f, 0xffffff80, 0xffffffff])
def test_register_immediate_decodes_to_same_operation_and_full_value(use, name, dst, value):
    args = pair(use)
    _, raw = fold_consumer(*args, 0, "r12d", value)
    ci = decode_one(raw, 0, len(raw))
    assert ci.size == len(raw) and ci.mnemonic == name and ci.reg_name(ci.operands[0].reg) == dst
    assert ci.operands[1].type == X.X86_OP_IMM and ci.operands[1].imm & 0xffffffff == value


@pytest.mark.parametrize("store,disp", [("44896500",0), ("448965fc",-4), ("4489a510020000",0x210)])
def test_store_immediate_preserves_width_and_address(store, disp):
    args = pair(store)
    end, raw = fold_consumer(*args, 0, "r12d", 0x80000000)
    ci = decode_one(raw, 0, len(raw))
    assert ci.mnemonic == "mov" and ci.size <= end
    dest, imm = ci.operands
    assert dest.size == 4 and dest.mem.base == X.X86_REG_RBP and dest.mem.disp == disp
    assert imm.imm & 0xffffffff == 0x80000000


def test_refuses_live_temp_aliased_registers_and_observation_boundaries():
    unit, code, host, cfg, live = pair("4401e3", short=True)
    start = host.ops[1].off
    def fold(h=host, g=cfg):
        return fold_consumer(unit, code, h, g, live, 0, "r12d", 1)
    assert fold()
    live.live_out[1].add("r12")
    assert fold() is None
    live.live_out[1].remove("r12")
    unit.opmarks = [SimpleNamespace(host_off=start)]
    assert fold() is None
    unit.opmarks = []
    unit.recovery = [SimpleNamespace(host_return_offset=start)]
    assert fold() is None
    unit.recovery = []
    unit.reloc.fixups = [SimpleNamespace(field_off=1, width=4)]
    assert fold() is None
    unit.reloc.fixups = []
    first, second, exit_op = host.ops
    for changed in [replace(second, block="ldst_fast"), replace(second, insn=1),
                    replace(second, log=0), replace(second, sites=("LABEL_JMP",))]:
        assert fold(replace(host, ops=(first, changed, exit_op))) is None
    assert fold(g=replace(cfg, succ_full=((1,), (2,), (1,)))) is None
    assert fold_consumer(*pair("4501e4"), 0, "r12d", 1) is None


def test_keeps_pair_together_when_a_later_rewrite_edits_its_new_instruction():
    unit, code, host, cfg, live = pair("44896500", short=True)
    end, raw = fold_consumer(unit, code, host, cfg, live, 0, "r12d", 1)
    first = Patch("C", 0, code[:end], raw + nops(end - len(raw)), "cp_consumer_imm", "")
    second = Patch("C", 0, raw, nops(len(raw)), "region_same_store", "")
    final = second.new_bytes + first.new_bytes[len(raw):] + code[end:]
    patch, = _compose(code, final, host, [("cp", first), ("dse", second)], "C")
    assert patch.old_bytes == code[:end] and patch.new_bytes == final[:end]


def test_short_load_requires_opt_in_and_full_pair_must_fit():
    from scopt.passes.constant_propagation import constant_rewrite

    args = pair("4401e3", short=True)
    assert constant_rewrite(*args, 0, "r12d", 1, fold_consumers=False) is None
    assert constant_rewrite(*args, 0, "r12d", 1, fold_consumers=True) == (
        7, bytes.fromhex("4081c301000000"), "cp_consumer_imm")
    # A three-byte load plus a three-byte store cannot fit the seven-byte store.
    assert fold_consumer(*pair("895d00", load_hex="8b5d0c"), 0, "ebx", 1) is None


def test_immediate_add_preserves_result_and_carry_only_with_proven_fact():
    from scopt.validate_sym.equiv import check_equiv
    from scopt.validate_sym.mutants import MINI_LAYOUT, OFF_R, SynthContract, SynthUnit
    from scopt.validate_sym.program import patched

    args = pair("4401e3", short=True)
    end, encoded = fold_consumer(*args, 0, "r12d", 1)
    unit = SynthUnit("immediate-add")
    unit.a.mov_r_env("rbx", OFF_R[2])
    start = unit.a.raw(args[1][:end])
    unit.a.mov_env_r(OFF_R[0], "rbx")
    unit.a.jcc("b", "carry")
    unit.goto_tb(0, 0x1000)
    unit.a.label("carry")
    unit.goto_tb(1, 0x2000)
    original = unit.build()
    candidate = patched(original, [(start, encoded)])
    check = dict(layout=MINI_LAYOUT, contract=SynthContract(True))
    assert check_equiv(original, candidate, {(OFF_R[1], 4): 1}, **check).status == "equivalent"
    assert check_equiv(original, candidate, {}, **check).status == "mismatch"
