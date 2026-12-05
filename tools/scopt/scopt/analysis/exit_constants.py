"""Constant final CPU fields on an independently proved normal-return path.

Callers prove the memory/control effects and identify returning memory-helper
paths. Their joins preserve guest fields and callee-saved host registers.
"""
import capstone as cs
from capstone import x86 as X
from .hostops import reg_family


def proves_exit_constants(ops, layout, expected, *, entry_pc, memory_helper_joins=()):
    regs = {}
    env = {"regs[15]": entry_pc}

    def reg_value(name):
        family = reg_family(name)
        if not family or family[1] not in (4, 8):
            return None
        value = regs.get(family[0])
        return None if value is None else value & ((1 << (8 * family[1])) - 1)

    def value(op, operand):
        if operand.type == X.X86_OP_IMM:
            return operand.imm
        if operand.type == X.X86_OP_REG:
            return reg_value(op.reg_name(operand.reg))
        if (operand.type == X.X86_OP_MEM and operand.mem.base == X.X86_REG_RBP
                and operand.mem.index == 0 and operand.mem.segment == 0):
            ref = layout.classify(operand.mem.disp, operand.size)
            if ref is not None and ref.exact:
                return env.get(ref.name)
        return None

    for op in ops:
        if op.address in memory_helper_joins:
            for reg in ("rax", "rcx", "rdx", "rsi", "rdi", "r8", "r9", "r10", "r11"):
                regs.pop(reg, None)
        operands = op.operands
        if op.mnemonic.startswith('call'):
            regs.clear()
            env.clear()
            continue
        known = None
        if len(operands) == 2:
            a, b = (value(op, operand) for operand in operands)
            if op.mnemonic in ('mov', 'movabs', 'movzx'):
                known = b
            elif op.mnemonic == 'lea' and operands[1].type == X.X86_OP_MEM:
                mem = operands[1].mem
                base = reg_value(op.reg_name(mem.base)) if mem.base else 0
                index = reg_value(op.reg_name(mem.index)) if mem.index else 0
                if base is not None and index is not None and not mem.segment:
                    known = base + index * mem.scale + mem.disp
            elif op.mnemonic in ('add', 'sub', 'and', 'or', 'xor') and a is not None and b is not None:
                known = {'add': lambda: a + b, 'sub': lambda: a - b,
                         'and': lambda: a & b, 'or': lambda: a | b,
                         'xor': lambda: a ^ b}[op.mnemonic]()
            elif (op.mnemonic == 'xor' and operands[0].type == X.X86_OP_REG
                  and operands[1].type == X.X86_OP_REG and operands[0].reg == operands[1].reg):
                known = 0
        _, written = op.regs_access()
        for reg in written:
            family = reg_family(op.reg_name(reg))
            if family:
                regs.pop(family[0], None)
        if operands and operands[0].type == X.X86_OP_REG and known is not None:
            family = reg_family(op.reg_name(operands[0].reg))
            if family and family[1] in (4, 8) and operands[0].reg in written:
                regs[family[0]] = known & ((1 << (8 * family[1])) - 1)
        for index, operand in enumerate(operands):
            if (operand.type != X.X86_OP_MEM or not operand.access & cs.CS_AC_WRITE
                    or operand.mem.base != X.X86_REG_RBP):
                continue
            # Any overlapping write invalidates a field, including partial writes.
            for name in tuple(env.keys() | expected.keys()):
                field = layout.field(name)
                if operand.mem.disp < field.off + field.size and field.off < operand.mem.disp + operand.size:
                    env.pop(name, None)
            if (index == 0 and op.mnemonic == 'mov' and known is not None
                    and not operand.mem.index and not operand.mem.segment):
                ref = layout.classify(operand.mem.disp, operand.size)
                if ref is not None and ref.exact:
                    env[ref.name] = known & ((1 << (8 * operand.size)) - 1)
    return all(env.get(name) == expected_value for name, expected_value in expected.items())
