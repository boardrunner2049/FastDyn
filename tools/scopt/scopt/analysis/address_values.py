"""Available low-word address expressions on the full captured native CFG."""
from collections import deque

from capstone import x86 as X

from .hconst import decode_one
from .hlive import CALLER_SAVED
from .hostops import OpKind, REG_FAMILIES, reg_family

_REGS = tuple(r for r in REG_FAMILIES if r not in ('rsp', 'rbp'))
_MASK = (1 << 32) - 1


def _reg(ins, operand):
    if operand.type == X.X86_OP_REG and operand.size in (4, 8):
        fam = reg_family(ins.reg_name(operand.reg))
        if fam and fam[0] in _REGS:
            return fam[0]
    return None


def _expression(ins):
    """Return (destination, base, displacement) in Z/(2**32)."""
    if ins is None or any(ins.prefix) or len(ins.operands) != 2:
        return None
    dst, src = ins.operands
    dest = _reg(ins, dst)
    if dest is None:
        return None
    if ins.mnemonic == 'lea' and src.type == X.X86_OP_MEM:
        m = src.mem
        base = ins.reg_name(m.base)
        if ins.addr_size == 8 and base in _REGS and not m.index and not m.segment:
            return dest, base, m.disp
    if ins.mnemonic in ('add', 'sub') and src.type == X.X86_OP_IMM:
        return dest, dest, src.imm if ins.mnemonic == 'add' else -src.imm
    if ins.mnemonic == 'mov' and (source := _reg(ins, src)) is not None:
        return dest, source, 0
    return None


def _order(graph, roots):
    """Visit only reachable nodes whose complete incoming states are available."""
    seen, todo = set(), list(roots)
    while todo:
        i = todo.pop()
        if i not in seen:
            seen.add(i)
            todo.extend(graph.successors(i, atomic=False))
    incoming = {i: sum(p in seen for p in graph.predecessors(i, atomic=False)) for i in seen}
    ready = deque(i for i in sorted(seen) if not incoming[i])
    while ready:
        i = ready.popleft()
        yield i
        for nxt in graph.successors(i, atomic=False):
            incoming[nxt] -= 1
            if not incoming[nxt]:
                ready.append(nxt)


def _register_values(code, ops, graph, entries):
    """Yield incoming register state before transferring the decoded instruction.

    Each unknown definition has a unique origin. A join keeps an expression
    only when every reaching predecessor agrees. Cycles and their descendants
    are excluded. No CPU-state field, TLB entry or guest memory is cached.
    """
    if not graph.ok or not ops:
        return
    after = {}
    zero_after = {}
    roots = {0} | {i for i, op in enumerate(ops) if op.off in entries}
    for i in _order(graph, roots):
        op = ops[i]
        preds = [p for p in graph.predecessors(i, atomic=False) if p in after]
        states = [after[p] for p in preds]
        state = dict(states[0]) if states else {}
        zero = set.intersection(*(zero_after[p] for p in preds)) if preds else set()
        if op.off in entries:
            state.clear()
            zero.clear()
        elif len(states) > 1:
            state = {r: value for r, value in state.items() if all(s.get(r) == value for s in states[1:])}
        # Fresh input names at independent definitions and joins cannot compare
        # equal on another dynamic execution because this graph slice is acyclic.
        for r in _REGS:
            if r not in state:
                state[r] = (i, r, 0)
        ci = decode_one(code, op.off, op.size)
        expr = _expression(ci)
        value = None
        if expr:
            dest, base, delta = expr
            origin, reg, displacement = state[base]
            value = (origin, reg, (displacement + delta) & _MASK)
        yield i, ci, state, zero, expr, value
        for r in op.regs_written | op.regs_partial:
            state.pop(r, None)
            zero.discard(r)
        if op.kind == OpKind.CALL and op.block == 'ldst_slow':
            for r in CALLER_SAVED:
                state.pop(r, None)
                zero.discard(r)
        elif ci is None or op.kind == OpKind.CALL or (op.kind == OpKind.OPAQUE and not op.alu):
            state.clear()
            zero.clear()
        if value is not None:
            state[dest] = value
        if (ci is not None and ci.mnemonic in ('lea', 'mov', 'movzx', 'movsx', 'add', 'sub')
                and ci.operands and ci.operands[0].size == 4
                and (written := _reg(ci, ci.operands[0])) is not None):
            zero.add(written)
        after[i] = state
        zero_after[i] = zero


def available_addresses(code, ops, graph, *, entries=()):
    """Yield available low-word replacements and the destination's zero-extension fact."""
    for i, ci, state, zero, expr, value in _register_values(code, ops, graph, entries):
        if expr and ci.operands[0].size == 4 and ci.mnemonic != 'mov':
            dest = expr[0]
            sources = tuple(r for r in _REGS if state[r] == value)
            if sources:
                yield i, dest, sources, dest in zero


def zero_extended_inputs(code, ops, graph, reads, *, entries=()):
    """Value numbers for full-width register reads with a proven zero high word.

    The shift that computes a software TLB index reads all 64 bits, before
    narrowing the result. Equality of just the low words is insufficient.
    Keys in reads are byte offsets. Unreachable or unproved reads are omitted.
    """
    values = {}
    for i, _, state, zero, _, _ in _register_values(code, ops, graph, entries):
        offset = ops[i].off
        reg = reads.get(offset)
        if reg in zero:
            values[offset] = state[reg]
    return values
