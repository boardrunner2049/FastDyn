"""Prove when a private helper RET can branch directly to the caller continuation."""

import capstone
from capstone import x86 as X

from ..analysis.hostops import reg_family
from ..decode.x86 import decoder
from ..model.native import NativeFrameBody


# None of these instructions has an implicit memory write. Explicit memory
# stores and changes to RSP receive separate checks below.
_SCALAR = frozenset("""
    endbr64 nop mov movabs movzx movsx movsxd lea xor and or not
    add sub cmp test bt shl shr sar setne sete sbb cmove cmovne
""".split())


def _stack_after(insn, offset):
    ops = insn.operands
    if any(op.type == X.X86_OP_REG and reg_family(insn.reg_name(op.reg)) is None for op in ops):
        return None
    if insn.mnemonic in ("push", "pop"):
        if (len(ops) != 1 or ops[0].type != X.X86_OP_REG or ops[0].size != 8
                or ops[0].reg == X.X86_REG_RSP):
            return None
        return offset - 8 if insn.mnemonic == "push" else offset + 8
    if insn.mnemonic not in _SCALAR:
        return None
    for reg in insn.regs_access()[1]:
        family = reg_family(insn.reg_name(reg))
        if family and family[0] == "rsp":
            if (insn.mnemonic not in ("add", "sub") or len(ops) != 2
                    or ops[0].type != X.X86_OP_REG or ops[0].reg != X.X86_REG_RSP
                    or ops[1].type != X.X86_OP_IMM):
                return None
            return offset + (ops[1].imm if insn.mnemonic == "add" else -ops[1].imm)
    for op in ops:
        if op.type != X.X86_OP_MEM:
            continue
        if insn.mnemonic in ("nop", "lea") or op.access == capstone.CS_AC_READ:
            continue
        mem = op.mem
        if (op.access & capstone.CS_AC_WRITE == 0 or op.size <= 0 or insn.addr_size != 8
                or mem.base != X.X86_REG_RSP or mem.index or mem.segment
                or offset + mem.disp < offset or offset + mem.disp + op.size > 0):
            return None
    return offset


def has_intact_return_word(body: NativeFrameBody) -> bool:
    """Check every private return sees the incoming stack pointer and return word.

    A jump into shared QEMU still uses the original synthetic frame. Unknown
    writes (including a store through a helper argument) may alias the return
    word. Different stack depths at a join also rule out the transformation.
    """
    insns = tuple(decoder().disasm(body.code, body.address))
    end = body.address + len(body.code)
    if not insns or insns[-1].address + insns[-1].size != end:
        return False
    by_pc = {i.address: i for i in insns}
    offsets = {body.address: 0}
    pending = [body.address]
    saw_return = False
    while pending:
        pc = pending.pop()
        i = by_pc[pc]
        offset = offsets[pc]
        if i.bytes == b"\xc3":
            if offset != 0:
                return False
            saw_return = True
            continue
        if i.group(capstone.CS_GRP_JUMP):
            if len(i.operands) != 1 or i.operands[0].type != X.X86_OP_IMM:
                return False
            target = i.operands[0].imm
            if i.mnemonic == "jmp" and not body.address <= target < end:
                continue
            edges = (target,) if i.mnemonic == "jmp" else (target, pc + i.size)
        else:
            offset = _stack_after(i, offset)
            if offset is None or not -(1 << 31) <= offset <= 0:
                return False
            edges = (pc + i.size,)
        for edge in edges:
            if edge not in by_pc:
                return False
            if edge not in offsets:
                offsets[edge] = offset
                pending.append(edge)
            elif offsets[edge] != offset:
                return False
    return saw_return
