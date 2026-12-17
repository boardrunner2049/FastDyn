"""Specialize a direct scalar predicate and rejoin its original caller."""

from dataclasses import replace

from capstone import x86 as X

from ..analysis.hostops import _regs, reg_family
from ..decode.x86 import decoder, sweep, tiles
from ..model.native import NativeFrameBody, SYSV_INTEGER_ARGUMENTS
from .helper_fixed_point import optimize_helpers
from .helper_switch import _condition, _transfer
from .native_helper_graph import _asm, _compile_graph, _direct_template, _signed
from .native_inline import NativeInlineError


def _register_operands(ins):
    return all(op.type == X.X86_OP_IMM or
               (op.type == X.X86_OP_REG and reg_family(ins.reg_name(op.reg)))
               for op in ins.operands)


def _prefix_instruction(ins):
    if ins.mnemonic == 'endbr64' or bytes(ins.bytes) == b'\x90':
        return True
    if any(ins.prefix) or not _register_operands(ins):
        return False
    if ins.mnemonic in ('push', 'pop'):
        operand, = ins.operands
        return operand.type == X.X86_OP_REG and operand.size == 8 and operand.reg != X.X86_REG_RSP
    return ins.mnemonic in ('mov', 'movabs', 'sub', 'add')


def _scalar_instruction(ins):
    if ins.mnemonic == 'endbr64' or bytes(ins.bytes) == b'\x90':
        return True
    if any(p not in (0, 0x66) for p in ins.prefix):
        return False
    if ins.mnemonic == 'lea':
        operand = ins.operands[1]
        if (ins.addr_size != 8 or operand.type != X.X86_OP_MEM or operand.mem.segment
                or operand.mem.base in (X.X86_REG_RIP, X.X86_REG_EIP)):
            return False
    elif (ins.mnemonic not in ('mov', 'movabs', 'movzx', 'movsx', 'movsxd',
                               'add', 'sub', 'cmp', 'test', 'and', 'or', 'xor')
          and not ins.mnemonic.startswith('set')) or not _register_operands(ins):
        return False
    reads, writes, partial, other = _regs(ins)
    return not other and 'rsp' not in reads | writes | partial


def _scalar_leaf(child):
    rows = sweep(child.code, child.address)
    if not tiles(rows, child.address, child.address + len(child.code)):
        return False
    addresses = {row.address for row in rows}
    for row in rows:
        if row.raw == b'\xc3':
            continue
        if row.is_jump and row.branch_target in addresses:
            _direct_template(row)
            continue
        ins, = decoder().disasm(row.raw, row.address)
        if not _scalar_instruction(ins):
            return False
    return True


def _child_path(child, budget, facts):
    arguments = tuple((reg, facts[reg]) for reg in SYSV_INTEGER_ARGUMENTS if reg in facts)
    if not arguments or not _scalar_leaf(child):
        return None
    result = optimize_helpers((child,), budget, arguments)
    if not result.folded_branches:
        return None
    body, = result.bodies
    insns = tuple(decoder().disasm(body.code, body.address))
    if not insns or bytes(insns[-1].bytes) != b'\xc3' or not all(map(_scalar_instruction, insns[:-1])):
        return None
    # Preserve the original CALL's write below RSP. A scratch is available
    # only if the emitted path fully overwrites it before any read.
    used = set()
    scratch = None
    for ins in insns[:-1]:
        reads, writes, _, _ = _regs(ins)
        used.update(reads)
        if scratch is None:
            scratch = next((reg for reg in ('rax', 'rcx', 'rdx', 'rsi', 'rdi', 'r8', 'r9', 'r10', 'r11')
                            if reg in writes and reg not in used), None)
        facts = _transfer(ins, facts)
        if (ins.mnemonic == 'xor' and len(ins.operands) == 2
                and ins.operands[0].type == X.X86_OP_REG and ins.operands[1].type == X.X86_OP_REG
                and ins.operands[0].reg == ins.operands[1].reg and ins.operands[0].size >= 4):
            facts[reg_family(ins.reg_name(ins.operands[0].reg))[0]] = 0
    if scratch is None:
        return None
    return body.code[:-1], scratch, facts, result


def specialize_predicate_call(root, children, target_abs, call_size, budget, arguments):
    """Return a private straight-line prefix with one exact shared successor."""
    rows = sweep(root.code, root.address)
    end = root.address + len(root.code)
    if not tiles(rows, root.address, end):
        return None
    facts = dict(arguments)
    for index, row in enumerate(rows):
        if row.is_call:
            break
        ins, = decoder().disasm(row.raw, row.address)
        if not _prefix_instruction(ins):
            return None
        facts = _transfer(ins, facts)
    else:
        return None
    call = row
    if call.size != 5 or call.raw[0] != 0xe8 or index + 2 >= len(rows):
        return None
    child = next((b for b in children if b.address == call.branch_target), None)
    if child is None or not (child.address >= end or child.address + len(child.code) <= root.address):
        return None
    test, branch = rows[index + 1:index + 3]
    ins, = decoder().disasm(test.raw, test.address)
    if (ins.mnemonic not in ('test', 'cmp') or any(ins.prefix) or not _register_operands(ins)
            or not branch.is_jump or branch.branch_target is None):
        return None
    _direct_template(branch)
    specialized = _child_path(child, budget, facts)
    if specialized is None:
        return None
    code, scratch, facts, result = specialized
    taken = _condition(branch.mnemonic, _transfer(ins, facts))
    if taken is None:
        return None
    successor = branch.branch_target if taken else branch.end
    if successor not in {row.address for row in rows}:
        return None
    bias = target_abs - root.address
    if not 0 < bias < 2**64 or not 0 <= bias + max(call.end, successor) < 2**64:
        return None
    private = bytearray(root.code[:call.address - root.address])
    private.extend(_asm(f'movabs {scratch}, {bias + call.end}; mov qword ptr [rsp-8], {scratch}'))
    private.extend(code)
    private.extend(test.raw)
    private.extend(b'\xe9' + _signed(successor - (end + len(private) + 5), 4))
    # The synthetic extent is disjoint from every possible original successor.
    body = NativeFrameBody(end, bytes(private))
    emitted, lowering = _compile_graph(end, bias + end, call_size, (body,),
                                       shared_references=True, switch_call_frame=True)
    growth = max(0, len(emitted) - call_size)
    if growth > budget:
        raise NativeInlineError('helper_growth_budget', 'specialized predicate exceeds the site budget')
    return emitted, (child,), replace(lowering, nested_calls_eliminated=1, shared_exits=1,
                                      folded_branches=result.folded_branches + 1, growth_bytes=growth,
                                      optimization_rounds=result.rounds, stop_reason='specialized_predicate')
