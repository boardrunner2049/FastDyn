"""Independently compare two final x86-64 scalar helper bodies under a SysV signature."""
import argparse
import hashlib
import io
import itertools
import json
import sys
from pathlib import Path

import angr
from angr import claripy
import capstone
from capstone import x86 as X
from elftools.elf.elffile import ELFFile


GPRS = "rax rbx rcx rdx rsi rdi rbp rsp r8 r9 r10 r11 r12 r13 r14 r15".split()
ARGUMENTS = "rdi rsi rdx rcx r8 r9".split()
PRESERVED = "rbx rbp rsp r12 r13 r14 r15".split()
INTEGER_REGISTERS = set(GPRS) | set(
    "eax ebx ecx edx esi edi ebp esp ax bx cx dx si di bp sp al bl cl dl "
    "ah bh ch dh sil dil bpl spl".split()
) | {f"r{i}{suffix}" for i in range(8, 16) for suffix in ("d", "w", "b")}
SCALAR = frozenset("nop endbr64 mov movabs movzx movsx movsxd xor and or cmp test add sub "
                   "shr shl sar xchg inc dec neg not lea".split())
BASE = 0x100000


class Unsupported(ValueError):
    pass


def function_bytes(elf, name):
    if elf['e_machine'] != 'EM_X86_64' or elf.elfclass != 64 or not elf.little_endian:
        raise Unsupported("requires a little-endian x86-64 image")
    symbols = elf.get_section_by_name('.symtab')
    rows = symbols.get_symbol_by_name(name) if symbols else None
    if not rows or len(rows) != 1:
        raise Unsupported(f"missing or ambiguous function {name}")
    symbol, = rows
    if symbol['st_info']['type'] != 'STT_FUNC' or not isinstance(symbol['st_shndx'], int):
        raise Unsupported(f"not a defined function: {name}")
    section = elf.get_section(symbol['st_shndx'])
    off, size = symbol['st_value'] - section['sh_addr'], symbol['st_size']
    if (section['sh_flags'] & 7 != 6 or section['sh_type'] != 'SHT_PROGBITS'
            or not 0 < size <= 65536 or not 0 <= off <= section['sh_size'] - size):
        raise Unsupported(f"invalid executable extent for {name}")
    elf.stream.seek(section['sh_offset'] + off)
    return elf.stream.read(size)


def instructions(code):
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
    md.detail = True
    insns = {i.address: i for i in md.disasm(code, BASE)}
    if not insns or sum(i.size for i in insns.values()) != len(code):
        raise Unsupported("incomplete decode")
    for ins in insns.values():
        if any(p not in (0, 0x66) for p in ins.prefix) and ins.mnemonic not in ('nop', 'endbr64'):
            raise Unsupported("semantic instruction prefix")
        if ins.mnemonic == 'ret':
            if bytes(ins.bytes) != b'\xc3':
                raise Unsupported("return with nonstandard stack effect")
        elif ins.group(capstone.CS_GRP_JUMP):
            if (not ins.mnemonic.startswith('j') or len(ins.operands) != 1 or ins.operands[0].type != X.X86_OP_IMM
                    or ins.operands[0].imm not in insns):
                raise Unsupported("nonlocal branch")
        elif ins.mnemonic not in SCALAR and not ins.mnemonic.startswith(('cmov', 'set')):
            raise Unsupported(ins.mnemonic)
        read, written = ins.regs_access()
        if any(ins.reg_name(r) not in INTEGER_REGISTERS and ins.reg_name(r) not in ("rflags", "eflags", "rip")
               for r in (*read, *written)):
            raise Unsupported("non-scalar architectural state")
        for op in ins.operands:
            if op.type == X.X86_OP_REG and ins.reg_name(op.reg) not in INTEGER_REGISTERS:
                raise Unsupported("non-integer register operand")
            if ins.mnemonic == 'nop' or op.type != X.X86_OP_MEM:
                continue
            if (op.mem.base == X.X86_REG_RIP or op.mem.segment or
                    not (ins.mnemonic == 'lea' or ins.mnemonic == 'mov' and op.access == capstone.CS_AC_WRITE)):
                raise Unsupported("requires a memory model beyond ordered stores")
    return insns


def record_write(state):
    attrs = state.inspect.attrs
    value, size = attrs.mem_write_expr, attrs.mem_write_length
    if type(size) != int or value.size() != size * 8:
        raise Unsupported("unresolved store width")
    state.globals['writes'] += ((attrs.mem_write_address, value),)
    # No data reads are admitted. Retain the exact symbolic address in the
    # observable trace and keep the executor from concretizing that address.
    attrs.mem_write_address = claripy.BVV(0x300000, 64)


def reject_read(_state):
    raise Unsupported("unexpected data read")


def return_states(code, arguments, inputs):
    insns = instructions(code)
    project = angr.load_shellcode(code, arch='amd64', load_address=BASE)
    state = project.factory.blank_state(addr=BASE)
    for name, value in inputs.items():
        setattr(state.regs, name, value)
    for index, width, value in arguments:
        state.add_constraints(getattr(state.regs, ARGUMENTS[index])[width - 1:0] == value)
    state.globals['writes'] = ()
    state.inspect.b('mem_write', when=angr.BP_BEFORE, action=record_write)
    state.inspect.b('mem_read', when=angr.BP_BEFORE, action=reject_read)
    pending, returns = [state], []
    steps = 0
    while pending:
        st = pending.pop()
        steps += 1
        if steps > 1200 or st.regs.rip.symbolic or st.addr not in insns:
            raise Unsupported("path bound or unresolved control flow")
        ins = insns[st.addr]
        # VEX assigns concrete expressions to architecturally undefined flags.
        # Admit conditional uses only after an instruction that defines every
        # condition-code input. Shifts with a zero or variable count may
        # preserve earlier flags, so a shift always clears this proof.
        conditional = ins.mnemonic.startswith(('cmov', 'set')) or (ins.group(capstone.CS_GRP_JUMP) and ins.mnemonic != 'jmp')
        if conditional and not st.globals.get('condition_flags_defined', False):
            raise Unsupported("conditional use of unproved flags")
        if ins.mnemonic in ('add', 'sub', 'cmp', 'test', 'and', 'or', 'xor', 'neg'):
            st.globals['condition_flags_defined'] = True
        elif ins.mnemonic in ('shr', 'shl', 'sar'):
            st.globals['condition_flags_defined'] = False
        if ins.mnemonic == 'ret':
            returns.append(st)
            continue
        successors = project.factory.successors(st, num_inst=1, opt_level=0)
        if successors.unconstrained_successors or not successors.flat_successors:
            raise Unsupported("unresolved successor")
        pending.extend(successors.flat_successors)
    return returns


def compare(old, new, arguments, return_bits, *, machine_outputs=False, omitted_arguments=()):
    if (return_bits not in (0, 32, 64) or len({a[0] for a in arguments}) != len(arguments)
            or any(not 0 <= i < len(ARGUMENTS) or w not in (32, 64) or not 0 <= v < 1 << w
                   for i, w, v in arguments)):
        raise Unsupported("invalid SysV scalar contract")
    omitted = set(omitted_arguments)
    if not omitted.issubset(i for i, _, _ in arguments):
        raise Unsupported("omitted candidate argument requires an original binding")
    inputs = {r: claripy.BVS(r, 64, explicit_name=True) for r in (*GPRS, 'eflags')}
    # Removing a caller definition can change the entire incoming GPR, even
    # when only the low 32 bits were bound by the original helper signature.
    candidate_inputs = inputs.copy()
    for i in omitted:
        r = ARGUMENTS[i]
        candidate_inputs[r] = claripy.BVS("candidate_" + r, 64, explicit_name=True)
    left = return_states(old, arguments, inputs)
    right = return_states(new, [a for a in arguments if a[0] not in omitted], candidate_inputs)
    pre = [inputs[ARGUMENTS[i]][width - 1:0] == val for i, width, val in arguments]
    # A nonempty path product alone does not establish coverage of the domain.
    for returns in (left, right):
        solver = claripy.Solver(timeout=3000)
        solver.add(tuple(pre))
        if not returns:
            raise Unsupported("no reached return")
        covered = claripy.Or(*(claripy.And(*st.solver.constraints) for st in returns))
        if solver.satisfiable(extra_constraints=(~covered,)):
            raise Unsupported("incomplete return coverage")
        for st in returns:
            if solver.satisfiable(extra_constraints=(*st.solver.constraints, claripy.Or(*(
                    getattr(st.regs, r) != inputs[r] for r in PRESERVED)))):
                raise Unsupported("function violates the SysV preserved-register contract")
    differing = set()
    writes = set()
    pairs = 0
    for a, b in itertools.product(left, right):
        solver = claripy.Solver(timeout=3000)
        solver.add(tuple(a.solver.constraints) + tuple(b.solver.constraints))
        if not solver.satisfiable():
            continue
        pairs += 1
        aw, bw = a.globals['writes'], b.globals['writes']
        if [v.size() for _, v in aw] != [v.size() for _, v in bw]:
            return {"status": "different", "reason": "ordered store widths or count"}
        observations = [(getattr(a.regs, r), getattr(b.regs, r)) for r in PRESERVED]
        if return_bits:
            observations.append((a.regs.rax[return_bits - 1:0], b.regs.rax[return_bits - 1:0]))
        for (addr_a, value_a), (addr_b, value_b) in zip(aw, bw):
            observations.extend(((addr_a, addr_b), (value_a, value_b)))
        if solver.satisfiable(extra_constraints=(claripy.Or(*(x != y for x, y in observations)),)):
            return {"status": "different", "reason": "return value, preserved registers or ordered stores"}
        if machine_outputs:
            for address, value in aw:
                offsets = solver.eval(address - inputs["rdi"], 2)
                if len(offsets) != 1 or offsets[0] >= 1 << 31:
                    raise Unsupported("store outside a fixed first-argument field")
                writes.add((offsets[0], value.size() // 8))
            for reg in ("rcx", "rdx", "rsi", "rdi", "r8", "r9", "r10", "r11"):
                if reg not in differing and solver.satisfiable(extra_constraints=(
                        getattr(a.regs, reg) != getattr(b.regs, reg),)):
                    differing.add(reg)
    if not pairs:
        raise Unsupported("no feasible return")
    return {"status": "equivalent", "feasible_path_pairs": pairs,
            **({"differing_registers": sorted(differing), "writes": sorted(writes)} if machine_outputs else {}),
            "original_returns": len(left), "variant_returns": len(right)}


def main():
    if sys.argv[1:] == ["--version"]:
        print(json.dumps({"schema": 1, "angr": angr.__version__}))
        return 0
    if sys.argv[1:] == ["--pair"]:
        data = json.load(sys.stdin)
        try:
            result = compare(bytes.fromhex(data["original"]), bytes.fromhex(data["candidate"]),
                             data["arguments"], 64, machine_outputs=True,
                             omitted_arguments=data.get("omitted_arguments", ()))
        except Unsupported as exc:
            result = {"status": "unsupported", "reason": str(exc)}
        print(json.dumps(result, sort_keys=True))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('elf', type=Path)
    parser.add_argument('original')
    parser.add_argument('variant')
    parser.add_argument('--argument', nargs=3, action='append', default=[],
                        metavar=('INDEX', 'WIDTH', 'VALUE'), type=lambda x: int(x, 0))
    parser.add_argument('--return-bits', required=True, type=int, choices=(0, 32, 64))
    parser.add_argument('--omit-candidate-argument', type=int, action='append', default=[],
                        metavar='INDEX', help='leave this bound argument unrestricted in the candidate')
    args = parser.parse_args()
    data = args.elf.read_bytes()
    elf = ELFFile(io.BytesIO(data))
    report = dict(elf_sha256=hashlib.sha256(data).hexdigest(), original=args.original,
                  variant=args.variant, arguments=args.argument, return_bits=args.return_bits)
    try:
        report.update(compare(function_bytes(elf, args.original), function_bytes(elf, args.variant),
                              args.argument, args.return_bits, machine_outputs=bool(args.omit_candidate_argument),
                              omitted_arguments=args.omit_candidate_argument))
    except Unsupported as exc:
        report.update(status='unsupported', reason=str(exc))
    if args.omit_candidate_argument:
        report['omitted_candidate_arguments'] = sorted(set(args.omit_candidate_argument))
    print(json.dumps(report, sort_keys=True))
    return {'equivalent': 0, 'different': 1, 'unsupported': 2}[report['status']]


if __name__ == '__main__':
    raise SystemExit(main())
