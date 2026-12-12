"""Bounded inline/simplify fixed point for closed, stack-independent x86 helpers.

Every round decodes the newly emitted code. Only direct calls to proved closed
bodies are expanded; unresolved calls remain barriers. The final selected-root
checker still proves stack independence and closed control flow. No memory
value is propagated, and facts are discarded at every CFG join and call.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from capstone import CS_GRP_INT, CS_GRP_IRET, CS_GRP_PRIVILEGE, x86 as X

from ..analysis.hostops import reg_family
from ..decode.x86 import decoder, sweep, tiles
from ..model.native import SYSV_INTEGER_ARGUMENTS, NativeFrameBody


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


@lru_cache(maxsize=256)
def _check_context_root(body):
    """Require a single private entry with a fully decoded original local CFG."""
    from .native_helper_graph import _direct_template
    from .native_inline import NativeInlineError

    insns = sweep(body.code, body.address)
    end = body.address + len(body.code)
    by_address = {i.address: i for i in insns}

    def refuse():
        raise NativeInlineError("helper_argument_cfg",
                                "argument specialization requires a closed original helper CFG")

    if not tiles(insns, body.address, end):
        refuse()
    pending, reachable = [body.address], set()
    while pending:
        address = pending.pop()
        if address in reachable:
            continue
        i = by_address.get(address)
        if i is None:
            refuse()
        reachable.add(address)
        if i.rip_target is not None and body.address <= i.rip_target < end:
            refuse()  # address-taken code or an interleaved literal
        if i.is_ret:
            if i.raw != b'\xc3':
                refuse()
            continue
        if i.is_jump:
            if i.branch_target not in by_address:
                refuse()
            try:
                _direct_template(i)
            except NativeInlineError:
                refuse()
            pending.append(i.branch_target)
            if i.mnemonic == "jmp":
                continue
        elif i.is_call:
            if i.branch_target is None or body.address < i.branch_target < end:
                refuse()
        elif i.branch_target is not None:
            refuse()  # LOOP, XBEGIN and other unsupported relative transfers
        else:
            decoded, = decoder().disasm(i.raw, i.address)
            if (any(group in decoded.groups for group in (CS_GRP_INT, CS_GRP_IRET, CS_GRP_PRIVILEGE))
                    or i.mnemonic in ("syscall", "sysenter", "ud0", "ud1", "ud2")):
                refuse()
        pending.append(i.end)
    if any(i.address not in reachable and i.mnemonic != "nop" for i in insns):
        refuse()


def _overwrites_flags_before_observation(insns, start):
    """Check the live successor of a folded comparison using straight-line GPR ops."""
    for index in range(start, len(insns)):
        insn = insns[index]
        if insn.mnemonic in ('nop', 'endbr64'):
            continue
        decoded, = decoder().disasm(insn.raw, insn.address)
        ops = decoded.operands
        if (len(ops) != 2 or ops[0].type != X.X86_OP_REG
                or reg_family(decoded.reg_name(ops[0].reg)) is None
                or not (ops[1].type == X.X86_OP_IMM or ops[1].type == X.X86_OP_REG
                        and reg_family(decoded.reg_name(ops[1].reg)) is not None)):
            return False
        if insn.mnemonic in ('mov', 'movabs', 'movsx', 'movsxd', 'movzx'):
            continue
        # None consumes an incoming flag. Arithmetic sets all status flags.
        # Logical ops define SF/ZF/PF/CF/OF and leave AF architecturally undefined.
        return insn.mnemonic in ('cmp', 'test', 'add', 'sub', 'and', 'or', 'xor')
    return False


def _simplify(body, entry_facts=()):
    """Propagate full GPR constants locally; fold JE/JNE and remove dead CFG nodes."""
    insns = sweep(body.code, body.address)
    targets = {i.branch_target for i in insns if i.is_jump}
    values, zf, edits, folds = dict(entry_facts), None, {}, 0
    indices = {i.address: n for n, i in enumerate(insns)} if entry_facts else {}
    for index, i in enumerate(insns):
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
                if fam and fam[0] in values and (entry_facts or fam[1] in (4, 8)):
                    shift = 8 if d.reg_name(op.reg) in ("ah", "bh", "ch", "dh") else 0
                    return (values[fam[0]] >> shift) & ((1 << (8 * op.size)) - 1)
            return None

        # Seeded values can affect guest-visible choices. Through unfamiliar
        # instructions conservatively drop facts, including flags. In particular
        # an implicit write or a returning helper must not inherit its inputs.
        if entry_facts and d.mnemonic not in (
                'mov', 'movabs', 'xor', 'add', 'sub', 'and', 'or', 'test', 'cmp',
                'push', 'pop', 'lea', 'movzx', 'movsx', 'movsxd',
                'nop', 'endbr64', 'je', 'jne'):
            values, zf = {}, None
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
            # Only the immediately preceding register compare is removable.
            # Other producers may have live register results, perform a load,
            # or have an intervening flag consumer on the way to this Jcc.
            if entry_facts and index and insns[index - 1].mnemonic in ('cmp', 'test'):
                cmp = insns[index - 1]
                source, = decoder().disasm(cmp.raw, cmp.address)
                successor = indices.get(i.branch_target if taken else i.end)
                if (successor is not None
                        and all(op.type in (X.X86_OP_REG, X.X86_OP_IMM) for op in source.operands)
                        and _overwrites_flags_before_observation(insns, successor)):
                    edits[cmp.address] = (b'', None)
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
def optimize_helpers(graph: tuple[NativeFrameBody, ...], growth_budget: int,
                     entry_facts: tuple[tuple[str, int], ...] = ()) -> FixedPointResult:
    """Alternate expansion and fresh native analysis until stable or budgeted out.

    Growth is cumulative positive emitted growth across all graph bodies, not a
    per-round allowance. Recursive/open callees cannot become closed leaves.
    """
    from .native_helper_graph import _closed_fallthrough_code

    if type(growth_budget) is not int or growth_budget <= 0:
        raise ValueError('fixed-point growth budget must be a positive integer')
    if (len(dict(entry_facts)) != len(entry_facts)
            or any(reg not in SYSV_INTEGER_ARGUMENTS or type(value) is not int
                   or not 0 <= value < 1 << 64 for reg, value in entry_facts)):
        raise ValueError("helper entry facts require unique full SysV integer argument values")
    if entry_facts:
        _check_context_root(graph[0])
    root_address = graph[0].address if graph else None
    bodies = graph
    rounds = calls = folds = growth = 0
    root_calls = root_folds = 0
    budget_blocked = False
    while True:
        rounds += 1
        leaves = {b.address: code for b in bodies
                  if not (entry_facts and b.address == root_address)
                  and (code := _closed_fallthrough_code(None, b, {})) is not None}
        next_bodies = []
        changed = False
        for body in bodies:
            edits = {i.address: (leaves[i.branch_target], None)
                     for i in sweep(body.code, body.address)
                     if i.is_call and i.branch_target != body.address and i.branch_target in leaves}
            expanded = _render(body, edits)
            # These facts describe only this private root invocation. A child
            # may reach the original root recursively with different arguments.
            candidate, folded = _simplify(expanded or body,
                                          entry_facts if body.address == root_address else ())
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
