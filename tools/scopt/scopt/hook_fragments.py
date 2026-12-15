"""Lower bounded ARM integer fragments to native C using SLEIGH register semantics."""
import re

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB
from capstone.arm import ARM_CC_AL

FLAGS = {"NG": 31, "ZR": 30, "CY": 29, "OV": 28}
OPS = {"INT_ADD": "+", "INT_SUB": "-", "INT_MULT": "*", "INT_AND": "&",
       "INT_OR": "|", "INT_XOR": "^", "INT_EQUAL": "==", "INT_NOTEQUAL": "!=",
       "INT_LESS": "<", "INT_LESSEQUAL": "<=", "BOOL_AND": "&", "BOOL_OR": "|",
       "BOOL_XOR": "^"}
MNEMONICS = set("adc add addw and asr bic cmn cmp eor lsl lsr mov movt movw mvn orr ror rsb sbc sub subw teq tst ubfx sbfx".split())


def expression(op, args):
    name = op.opcode.name
    x = args[0]
    bits = 8 * op.inputs[0].size
    y = args[1] if len(args) > 1 else None
    if name in OPS:
        return f"({x} {OPS[name]} {y})"
    if name in ("COPY", "INT_ZEXT", "CAST"):
        return x
    if name == "INT_SEXT":
        return f"(int{bits}_t){x}"
    if name in ("INT_SLESS", "INT_SLESSEQUAL"):
        sign = "<" if name == "INT_SLESS" else "<="
        return f"((int{bits}_t){x} {sign} (int{bits}_t){y})"
    if name == "INT_CARRY":
        return f"((uint{bits}_t)({x} + {y}) < {x})"
    if name in ("INT_SCARRY", "INT_SBORROW"):
        if name == "INT_SCARRY":
            return f"((~({x} ^ {y}) & ({x} ^ ({x} + {y}))) >> {bits-1} & 1)"
        return f"((({x} ^ {y}) & ({x} ^ ({x} - {y}))) >> {bits-1} & 1)"
    if name in ("INT_LEFT", "INT_RIGHT", "INT_SRIGHT"):
        if name == "INT_SRIGHT":
            return f"((int{bits}_t){x} >> ({y} >= {bits} ? {bits-1} : {y}))"
        operator = "<<" if name == "INT_LEFT" else ">>"
        return f"({y} >= {bits} ? 0 : ((uint64_t){x} {operator} {y}))"
    if name == "INT_NEGATE":
        return f"(~{x})"
    if name == "INT_2COMP":
        return f"(0u - {x})"
    if name == "BOOL_NEGATE":
        return f"(!{x})"
    if name == "SUBPIECE" and op.inputs[1].space.name == "const" and op.inputs[1].offset < bits // 8:
        return f"({x} >> {op.inputs[1].offset * 8})"
    raise ValueError(f"unsupported fragment operation {name}")


def lower_fragment(mode, code):
    try:
        import pypcode
    except ImportError as exc:
        raise ValueError("install scopt[hooks] to compile guest fragments") from exc
    if mode not in ("thumb", "a32") or not 0 < len(code) <= 2048:
        raise ValueError("fragment requires bounded little-endian Thumb or A32 code")
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB if mode == "thumb" else CS_MODE_ARM)
    md.detail = True
    insns = list(md.disasm(code, 0))
    if not 0 < len(insns) <= 128 or sum(i.size for i in insns) != len(code):
        raise ValueError("invalid or oversized fragment")
    ctx = pypcode.Context("ARM:LE:32:v7")
    ctx.setVariableDefault("TMode", int(mode == "thumb"))
    values, pending = {}, {}
    lines = []
    count = 0
    reads = writes = 0
    for insn in insns:
        mnemonic = insn.mnemonic.split(".")[0]
        if mnemonic not in MNEMONICS and mnemonic.removesuffix("s") not in MNEMONICS:
            raise ValueError(f"unsupported fragment instruction {insn.mnemonic}")
        if insn.cc != ARM_CC_AL:
            raise ValueError("predicated fragments require an explicit control-flow proof")
        temps = {}
        for op in ctx.translate(bytes(insn.bytes)).ops:
            if op.opcode.name == "IMARK":
                continue
            if not op.output:
                raise ValueError(f"fragment has a side effect: {op.opcode.name}")
            args = []
            for v in op.inputs:
                space, reg = v.space.name, v.getRegisterName()
                key = (space, v.offset, v.size)
                if space == "const":
                    arg = f"UINT64_C({v.offset})"
                elif key in temps:
                    arg = temps[key]
                elif space == "register" and reg in values:
                    arg = values[reg]
                elif space == "register" and re.fullmatch(r"r(?:[0-9]|1[0-2])", reg):
                    idx = int(reg[1:])
                    reads |= 1 << idx
                    arg = f"(uint32_t)regs[{idx}]"
                elif space == "register" and reg in FLAGS:
                    reads |= 1 << 16
                    arg = f"((regs[16] >> {FLAGS[reg]}) & 1u)"
                else:
                    raise ValueError(f"unbound fragment input {reg or space}")
                args.append(arg)
            dest = op.output
            if dest.size not in (1, 2, 4, 8):
                raise ValueError("unsupported fragment operand width")
            count += 1
            result = f"v{count}"
            lines.append(f"uint{dest.size*8}_t {result} = {expression(op, args)};")
            name = dest.getRegisterName()
            if dest.space.name == "unique" or name in ("shift_carry", "tmpNG", "tmpZR", "tmpCY", "tmpOV"):
                temps[(dest.space.name, dest.offset, dest.size)] = result
            elif dest.space.name == "register" and (re.fullmatch(r"r(?:[0-9]|1[0-2])", name) or name in FLAGS):
                values[name] = pending[name] = result
            else:
                raise ValueError(f"unsupported fragment output {name or dest.space.name}")
    for name, val in pending.items():
        if name in FLAGS:
            reads |= 1 << 16
            writes |= 1 << 16
            bit = FLAGS[name]
            lines.append(f"regs[16] = (regs[16] & ~(UINT64_C(1) << {bit})) | ((uint64_t)({val} & 1u) << {bit});")
        else:
            idx = int(name[1:])
            writes |= 1 << idx
            lines.append(f"regs[{idx}] = {val};")
    return lines + ["return 0;"], [reads, writes, len(insns)]
