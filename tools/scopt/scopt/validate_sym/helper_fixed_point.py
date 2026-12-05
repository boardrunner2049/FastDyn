"""Bounded inline/simplify fixed point for closed, stack-independent x86 helpers.

Every round decodes the newly emitted code. Only direct calls to proved closed
bodies are expanded; unresolved calls remain barriers. The final selected-root
checker still proves stack independence and closed control flow. No memory
value is propagated, and facts are discarded at every CFG join and call.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from capstone import x86 as X

from ..analysis.hostops import reg_family
from ..decode.x86 import decoder, sweep, tiles
from ..model.native import NativeFrameBody


@dataclass(frozen=True)
class FixedPointResult:
    """Emitted source graph and bounded convergence evidence."""

    bodies: tuple[NativeFrameBody, ...]
    rounds: int
    inlined_calls: int
    folded_branches: int
    growth_bytes: int
    stop_reason: str
    root_inlined_calls: int = 0
    root_folded_branches: int = 0


def _render(body, replacements):
    """Rebase all direct edges after replacing instruction-sized source nodes."""
    from .native_helper_graph import _direct_template

    insns = sweep(body.code, body.address)
    if not tiles(insns, body.address, body.address + len(body.code)):
        return None
    addresses = {i.address for i in insns}
    if any(i.bad or
           (i.is_jump and i.branch_target not in addresses) or
           (i.is_call and i.branch_target is not None and
            (i.raw[:1] != b'\xe8' or i.size != 5)) for i in insns):
        return None
    plans, offsets, cursor = [], {}, body.address
    for i in insns:
        offsets[i.address] = cursor
        if i.address in replacements:
            raw, target = replacements[i.address]
        elif i.is_jump:
            try:
                raw, target = _direct_template(i), i.branch_target
            except ValueError:
                return None
        else:
            raw, target = i.raw, i.branch_target if i.is_call else None
        plans.append((raw, target, i.is_call and i.address not in replacements,
                      i if i.address not in replacements else None))
        cursor += len(raw)
    out = bytearray()
    for raw, target, external, original in plans:
        pos = body.address + len(out)
        raw = bytearray(raw)
        if target is not None:
            dest = target if external else offsets[target]
            width = 4
            delta = dest - (pos + len(raw))
            if not -(1 << 31) <= delta < (1 << 31):
                return None
            raw[-width:] = delta.to_bytes(width, 'little', signed=True)
        if original is not None and original.rip_target is not None:
            # RIP data references keep their original address, independently
            # of the local instruction-offset map. No live value is assumed.
            delta = original.rip_target - (pos + len(raw))
            if not -(1 << 31) <= delta < (1 << 31):
                return None
            field = original.disp_offset
            if field <= 0 or field + 4 > len(raw) - original.imm_size:
                return None
            raw[field:field + 4] = delta.to_bytes(4, 'little', signed=True)
        out.extend(raw)
    return NativeFrameBody(body.address, bytes(out))


def _simplify(body):
    """Propagate full GPR constants locally; fold JE/JNE and remove dead CFG nodes."""
    insns = sweep(body.code, body.address)
    targets = {i.branch_target for i in insns if i.is_jump}
    values, zf, edits, folds = {}, None, {}, 0
    for i in insns:
        if i.address in targets:
            values, zf = {}, None
        decoded = tuple(decoder().disasm(i.raw, i.address))
        if len(decoded) != 1:
            return body, 0
        d = decoded[0]
        ops = d.operands

        def value(op):
            if op.type == X.X86_OP_IMM:
                return op.imm & ((1 << (8 * op.size)) - 1)
            if op.type == X.X86_OP_REG:
                fam = reg_family(d.reg_name(op.reg))
                if fam and fam[1] in (4, 8) and fam[0] in values:
                    return values[fam[0]] & ((1 << (8 * fam[1])) - 1)
            return None

        known = None
        if d.mnemonic in ('mov', 'movabs') and len(ops) == 2:
            known = value(ops[1])
        if d.mnemonic == 'xor' and len(ops) == 2 and all(o.type == X.X86_OP_REG for o in ops) and ops[0].reg == ops[1].reg:
            known = 0
        next_zf = None
        if d.mnemonic in ('add', 'sub', 'and', 'or', 'xor') and len(ops) == 2:
            a, b = value(ops[0]), value(ops[1])
            if a is not None and b is not None:
                operations = {'add': lambda: a + b, 'sub': lambda: a - b,
                              'and': lambda: a & b, 'or': lambda: a | b, 'xor': lambda: a ^ b}
                known = operations[d.mnemonic]() & ((1 << (8 * ops[0].size)) - 1)
                next_zf = known == 0
        # Removing a redundant full-width register MOV cannot fault or alter
        # flags. Compare the complete destination family, including EAX's
        # zero extension, so a partial write is never mistaken for a no-op.
        if d.mnemonic in ('mov', 'movabs') and known is not None and ops[0].type == X.X86_OP_REG:
            fam = reg_family(d.reg_name(ops[0].reg))
            if fam and fam[1] in (4, 8):
                full = known & ((1 << (8 * fam[1])) - 1)
                if values.get(fam[0]) == full:
                    edits[i.address] = (b'', None)
        if d.mnemonic in ('test', 'cmp') and len(ops) == 2:
            a, b = value(ops[0]), value(ops[1])
            if a is not None and b is not None:
                next_zf = (a & b) == 0 if d.mnemonic == 'test' else a == b
        if d.mnemonic == 'xor' and known == 0:
            next_zf = True
        if i.mnemonic in ('je', 'jne') and zf is not None:
            taken = zf if i.mnemonic == 'je' else not zf
            edits[i.address] = (b'\xe9' + bytes(4), i.branch_target) if taken else (b'', None)
            folds += 1
        _, writes = d.regs_access()
        for reg in writes:
            fam = reg_family(d.reg_name(reg))
            if fam:
                values.pop(fam[0], None)
            if d.reg_name(reg) in ('eflags', 'rflags'):
                zf = None
        if known is not None and ops and ops[0].type == X.X86_OP_REG:
            fam = reg_family(d.reg_name(ops[0].reg))
            if fam and fam[1] in (4, 8):
                values[fam[0]] = known & ((1 << (8 * fam[1])) - 1)
        if next_zf is not None:
            zf = next_zf
        if i.is_call or i.is_jump or i.is_ret:
            values, zf = {}, None
    folded = _render(body, edits)
    if folded is None:
        return body, 0
    insns = sweep(folded.code, folded.address)
    by_addr = {i.address: i for i in insns}
    reached, pending = set(), [folded.address]
    while pending:
        addr = pending.pop()
        if addr in reached:
            continue
        i = by_addr.get(addr)
        if i is None:
            return body, 0
        reached.add(addr)
        if i.is_ret:
            continue
        if i.is_jump:
            pending.append(i.branch_target)
            if i.mnemonic == 'jmp':
                continue
        pending.append(i.end)
    # Leave no instruction referencing a removed node. Unreachable nodes may
    # contain direct calls but are never interpreted as roots or executed.
    dead = {i.address: (b'', None) for i in insns if i.address not in reached}
    cleaned = _render(folded, dead)
    return (cleaned or folded), folds


@lru_cache(maxsize=32)
def optimize_helpers(graph: tuple[NativeFrameBody, ...], growth_budget: int) -> FixedPointResult:
    """Alternate expansion and fresh native analysis until stable or budgeted out.

    Growth is cumulative positive emitted growth across all graph bodies, not a
    per-round allowance. Recursive/open callees cannot become closed leaves.
    """
    from .native_helper_graph import _closed_fallthrough_code

    if type(growth_budget) is not int or growth_budget <= 0:
        raise ValueError('fixed-point growth budget must be a positive integer')
    bodies = graph
    rounds = calls = folds = growth = 0
    root_calls = root_folds = 0
    budget_blocked = False
    while True:
        rounds += 1
        leaves = {b.address: code for b in bodies
                  if (code := _closed_fallthrough_code(None, b, {})) is not None}
        next_bodies = []
        changed = False
        for body in bodies:
            edits = {i.address: (leaves[i.branch_target], None)
                     for i in sweep(body.code, body.address)
                     if i.is_call and i.branch_target != body.address and i.branch_target in leaves}
            expanded = _render(body, edits)
            candidate, folded = _simplify(expanded or body)
            extra = max(0, len(candidate.code) - len(body.code))
            if growth + extra > growth_budget:
                budget_blocked = True
                next_bodies.append(body)
                continue
            growth += extra
            calls += len(edits) if expanded is not None else 0
            folds += folded
            if body.address == graph[0].address:
                root_calls += len(edits) if expanded is not None else 0
                root_folds += folded
            changed |= candidate.code != body.code
            next_bodies.append(candidate)
        bodies = tuple(next_bodies)
        if not changed:
            return FixedPointResult(bodies, rounds, calls, folds, growth,
                                    'growth_budget' if budget_blocked else 'fixed_point',
                                    root_calls, root_folds)
