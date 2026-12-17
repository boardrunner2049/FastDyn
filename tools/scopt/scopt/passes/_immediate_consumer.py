"""Encode a known 32-bit CPU-state load directly into its sole native consumer."""

from capstone import x86 as X

from ..analysis.hconst import decode_one
from ..analysis.hostops import OpKind, reg_family
from ..analysis.obs_contract import D1_FIELDS
from ._b3util import REG32


_GROUP1 = {"add": 0, "or": 1, "adc": 2, "sbb": 3, "and": 4, "sub": 5, "xor": 6, "cmp": 7}


def _register_immediate(name, dest, value, budget):
    reg = REG32[dest]
    rex = b"\x41" if reg >= 8 else b""
    rm = reg & 7
    imm = value.to_bytes(4, "little")
    if name == "mov":
        candidates = [rex + bytes((0xb8 + rm,)) + imm, rex + bytes((0xc7, 0xc0 | rm)) + imm]
    elif name == "test":
        candidates = [rex + bytes((0xf7, 0xc0 | rm)) + imm]
        if reg == 0:
            candidates.append(b"\xa9" + imm)
    else:
        group = _GROUP1.get(name)
        if group is None:
            return None
        modrm = 0xc0 | group << 3 | rm
        candidates = [rex + bytes((0x81, modrm)) + imm]
        if reg == 0:
            candidates.append(bytes((0x05 + group * 8,)) + imm)
        if value < 0x80 or value >= 0xffffff80:
            candidates.append(rex + bytes((0x83, modrm, value & 0xff)))
    # Every operand is 32 bits. A bare REX prefix is inert on these low
    # register forms. Select an exact one-instruction fit before adding NOPs.
    for encoded in candidates:
        if len(encoded) == budget:
            return encoded
    if not rex:
        for encoded in candidates:
            if len(encoded) + 1 == budget:
                return b"\x40" + encoded
    return min(candidates, key=len)


def _immediate_store(op, dest, value):
    if (op.kind != OpKind.ENV_STORE_REG or op.store_field not in D1_FIELDS
            or len(op.env) != 1 or not op.env[0].exact or op.env[0].width != 4
            or op.env[0].disp != dest.mem.disp
            or dest.mem.base != X.X86_REG_RBP or dest.mem.index or dest.mem.segment):
        return None
    disp = dest.mem.disp
    if -128 <= disp <= 127:
        addr = bytes((0x45, disp & 255))
    else:
        addr = b"\x85" + disp.to_bytes(4, "little", signed=True)
    return b"\xc7" + addr + value.to_bytes(4, "little")


def fold_consumer(unit, code, host, cfg, live, i, reg, value):
    """Return (end offset, replacement) for a single-entry pair in one guest insn."""
    value &= 0xffffffff
    if reg not in REG32 or reg in ("esp", "ebp") or i + 1 >= len(host.ops):
        return None
    load, op = host.ops[i:i + 2]
    if (load.kind != OpKind.ENV_LOAD or load.block != "insn" or load.insn is None
            or op.block != "insn" or load.insn != op.insn or op.off != load.end
            or load.log is not None or op.log is not None or load.sites or op.sites
            or cfg.successors(i, atomic=False) != (i + 1,) or cfg.predecessors(i + 1, atomic=False) != (i,)):
        return None
    first = decode_one(code, load.off, load.size)
    ci = decode_one(code, op.off, op.size)
    if (first is None or first.mnemonic != "mov" or first.size != load.size or any(first.prefix)
            or len(first.operands) != 2 or first.operands[0].type != X.X86_OP_REG
            or first.reg_name(first.operands[0].reg) != reg or first.operands[1].type != X.X86_OP_MEM
            or first.operands[1].size != 4 or first.operands[1].mem.base != X.X86_REG_RBP
            or first.operands[1].mem.index or first.operands[1].mem.segment
            or ci is None or ci.size != op.size
            or len(ci.operands) != 2 or any(ci.prefix)):
        return None
    dest, operand = ci.operands
    if ci.mnemonic == "test" and dest.type == X.X86_OP_REG and ci.reg_name(dest.reg) == reg:
        dest, operand = operand, dest
    if operand.type != X.X86_OP_REG or operand.size != 4 or ci.reg_name(operand.reg) != reg or dest.size != 4:
        return None
    if reg_family(reg)[0] in live.live_out[i + 1]:
        return None
    budget = op.end - load.off
    if dest.type == X.X86_OP_REG:
        dst = ci.reg_name(dest.reg)
        if dst not in REG32 or dst in (reg, "esp", "ebp"):
            return None
        encoded = _register_immediate(ci.mnemonic, dst, value, budget)
    elif dest.type == X.X86_OP_MEM and ci.mnemonic == "mov":
        encoded = _immediate_store(op, dest, value)
    else:
        return None
    if encoded is None or len(encoded) > budget:
        return None
    if (any(load.off <= m.host_off < op.end for m in unit.opmarks)
            or any(load.off < r.host_return_offset <= op.end for r in unit.recovery)
            or any(load.off < f.field_off + f.width and f.field_off < op.end for f in unit.reloc.fixups)):
        return None
    return op.end, encoded
