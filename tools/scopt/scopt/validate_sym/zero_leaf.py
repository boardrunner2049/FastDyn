"""Fold a register-only x86 helper whose caller proves all its inputs are zero."""

from functools import lru_cache

from capstone import x86_const as X

from ..analysis.hostops import reg_family
from ..decode.x86 import decoder

# SysV volatile GPRs encodable by MOV r32, imm32. No SP or callee-saved state.
_REGS = {"rax": 0, "rcx": 1, "rdx": 2, "rsi": 6, "rdi": 7,
         "r8": 8, "r9": 9, "r10": 10, "r11": 11}
_ENDBR = bytes.fromhex("f3 0f 1e fa")


def _zero_inputs(insn, dst, operands):
    """GPRs that must be zero for this instruction to write zero without other effects."""
    name = insn.mnemonic
    if name == "bswap" and len(operands) == 1:
        return (dst,)
    if len(operands) != 2:
        return None
    src = operands[1]
    if src.type == X.X86_OP_REG and name in ("mov", "or", "and", "xor", "add", "sub"):
        other = reg_family(insn.reg_name(src.reg))
        if other is None or other[1] != 4 or other[0] not in _REGS:
            return None
        return (other[0],) if name == "mov" else (dst, other[0])
    if src.type == X.X86_OP_IMM and name in ("and", "shl", "shr", "sar"):
        return (dst,)
    if name == "lea" and src.type == X.X86_OP_MEM and not (src.mem.segment or src.mem.disp):
        # LEA uses the address registers without accessing memory.
        regs = tuple(insn.reg_name(r) for r in (src.mem.base, src.mem.index) if r)
        if regs and all(r in _REGS for r in regs):
            return regs
    return None


@lru_cache(maxsize=256)
def zero_leaf_recipe(code: bytes) -> tuple[frozenset[str], bytes] | None:
    """Return required zero GPRs and an equivalent body, including the original flag-setting tail."""
    # A register XOR just before RET must reproduce the original arithmetic flags.
    if len(code) < 3 or code[-1] != 0xC3 or code[-3] not in (0x31, 0x33):
        return None
    required, written, tail_clears = set(), set(), set()
    tail = None
    start = len(_ENDBR) if code.startswith(_ENDBR) else 0
    end = start
    for insn in decoder().disasm(code[start:-1], start):
        end = insn.address + insn.size
        ops = insn.operands
        if any(insn.prefix) or not ops or ops[0].type != X.X86_OP_REG:
            return None
        dst = reg_family(insn.reg_name(ops[0].reg))
        if dst is None or dst[1] != 4 or dst[0] not in _REGS:
            return None
        reg = dst[0]
        clear = (insn.mnemonic == "xor" and len(ops) == 2 and ops[1].type == X.X86_OP_REG
                 and ops[1].reg == ops[0].reg)
        if clear:
            if tail is None:
                tail = insn.address
            tail_clears.add(reg)
        else:
            reads = _zero_inputs(insn, reg, ops)
            if reads is None:
                return None
            required.update(r for r in reads if r not in written)
            tail = None
            tail_clears.clear()
        written.add(reg)
    if end != len(code) - 1 or tail is None or not required:
        return None
    body = bytearray(_ENDBR if start else b"")
    for reg in sorted(written - tail_clears, key=_REGS.get):
        number = _REGS[reg]
        if number >= 8:
            body.append(0x41)
        body.extend(bytes([0xB8 + number % 8]) + bytes(4))
    body.extend(code[tail:])
    return (frozenset(required), bytes(body)) if len(body) < len(code) else None
