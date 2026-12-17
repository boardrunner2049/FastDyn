"""Bounded inline/simplify fixed point for closed, stack-independent x86 helpers.

Every round decodes the newly emitted code. Only direct calls to proved closed
bodies are expanded; unresolved calls remain barriers. The final selected-root
checker still proves stack independence and closed control flow. No memory
value is propagated, and facts are discarded at every CFG join and call.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from operator import and_, or_, xor

from capstone import CS_GRP_INT, CS_GRP_IRET, CS_GRP_PRIVILEGE, x86 as X

from ..analysis.hconst import _add_flags, _logic_flags, jcc_condition
from ..analysis.hostops import FLAG_NAMES, REG_FAMILIES, _flags, _regs, reg_family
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


def _render(body, replacements, *, keep_encoding=False):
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
    if keep_encoding and not replacements:
        return body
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


def _lea_constant(insn, values):
    """A LEA is pure address arithmetic. RIP changes when the body moves."""
    operand = insn.operands[1]
    if operand.type != X.X86_OP_MEM or operand.mem.segment or any(insn.prefix) or insn.addr_size != 8:
        return None
    address = operand.mem.disp
    for reg, scale in ((operand.mem.base, 1), (operand.mem.index, operand.mem.scale)):
        if reg:
            name = insn.reg_name(reg)
            if name not in values:
                return None
            address += values[name] * scale
    return address


def _straight_line(body):
    """Lay out a single acyclic register-only path and delete overwritten results."""
    insns = {ins.address: ins for ins in decoder().disasm(body.code, body.address)}
    pc = body.address
    visited = set()
    path = []
    while pc in insns and pc not in visited:
        ins = insns[pc]
        visited.add(pc)
        if ins.mnemonic == 'ret' and bytes(ins.bytes) == b'\xc3':
            break
        if ins.mnemonic == 'jmp' and ins.operands[0].type == X.X86_OP_IMM:
            pc = ins.operands[0].imm
            continue
        if any(p not in (0, 0x66) for p in ins.prefix) and ins.mnemonic != 'endbr64':
            return body
        if ins.mnemonic not in ('endbr64', 'nop', 'lea', 'mov', 'movabs', 'movsx', 'movsxd', 'movzx',
                                'add', 'sub', 'cmp', 'test', 'and', 'or', 'xor'):
            return body
        if any(op.type == X.X86_OP_MEM and (ins.mnemonic not in ('lea', 'nop')
               or op.mem.base == X.X86_REG_RIP or op.mem.segment) for op in ins.operands):
            return body
        if any(reg_family(ins.reg_name(op.reg)) is None for op in ins.operands if op.type == X.X86_OP_REG):
            return body
        reads, writes, partial, other = _regs(ins)
        if other or 'rsp' in reads | writes | partial:
            return body
        flag_reads, flag_writes = _flags(ins)
        path.append((ins, reads | flag_reads, writes | flag_writes, partial))
        pc += ins.size
    else:
        return body
    live = set(REG_FAMILIES) | set(FLAG_NAMES)
    kept = [b'\xc3']
    for ins, reads, writes, partial in reversed(path):
        if ins.mnemonic != 'endbr64' and not live.intersection(writes | partial):
            continue
        kept.append(bytes(ins.bytes))
        live.difference_update(writes)
        live.update(reads)
    return NativeFrameBody(body.address, b''.join(reversed(kept)))


def _simplify(body, entry_facts=(), *, range_folding=False):
    """Propagate full GPR constants locally; fold decided conditions and remove dead CFG nodes."""
    insns = sweep(body.code, body.address)
    targets = {i.branch_target for i in insns if i.is_jump}
    values, flags, edits, folds = dict(entry_facts), {}, {}, 0
    indices = {i.address: n for n, i in enumerate(insns)} if entry_facts else {}
    for index, i in enumerate(insns):
        if i.address in targets:
            values, flags = {}, {}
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
        handles_condition = range_folding and (i.is_jump or d.mnemonic.startswith('set'))
        if entry_facts and not handles_condition and d.mnemonic not in (
                'mov', 'movabs', 'xor', 'add', 'sub', 'and', 'or', 'test', 'cmp',
                'push', 'pop', 'lea', 'movzx', 'movsx', 'movsxd',
                'nop', 'endbr64', 'je', 'jne'):
            values, flags = {}, {}
        known = None
        if d.mnemonic in ('mov', 'movabs') and len(ops) == 2:
            known = value(ops[1])
        if d.mnemonic == 'xor' and len(ops) == 2 and all(o.type == X.X86_OP_REG for o in ops) and ops[0].reg == ops[1].reg:
            known = 0
        if range_folding and d.mnemonic == 'lea' and len(ops) == 2:
            known = _lea_constant(d, values)
        if range_folding and d.mnemonic.startswith('set') and len(ops) == 1 and ops[0].type == X.X86_OP_REG:
            outcome = jcc_condition(d.mnemonic, flags)
            if outcome is not None:
                from .native_helper_graph import _asm

                edits[i.address] = (_asm(f"mov {d.reg_name(ops[0].reg)}, {int(outcome)}"), None)
        next_flags = {}
        if d.mnemonic in ('add', 'sub', 'and', 'or', 'xor', 'cmp', 'test') and len(ops) == 2:
            a, b = value(ops[0]), value(ops[1])
            bits = 8 * ops[0].size
            if a is not None and b is not None:
                if d.mnemonic in ('add', 'sub', 'cmp'):
                    result, next_flags = _add_flags(a, b, bits, d.mnemonic != 'add')
                else:
                    operation = {'xor': xor, 'or': or_, 'and': and_, 'test': and_}[d.mnemonic]
                    result = operation(a, b)
                    next_flags = _logic_flags(result, bits)
                if d.mnemonic not in ('cmp', 'test'):
                    known = result
            elif d.mnemonic == 'xor' and known == 0:
                next_flags = _logic_flags(0, bits)
        # Removing a redundant full-width register MOV cannot fault or alter
        # flags. Compare the complete destination family, including EAX's
        # zero extension, so a partial write is never mistaken for a no-op.
        if d.mnemonic in ('mov', 'movabs') and known is not None and ops[0].type == X.X86_OP_REG:
            fam = reg_family(d.reg_name(ops[0].reg))
            if fam and fam[1] in (4, 8):
                full = known & ((1 << (8 * fam[1])) - 1)
                if values.get(fam[0]) == full:
                    edits[i.address] = (b'', None)
        taken = jcc_condition(i.mnemonic, flags) if i.is_jump and (range_folding or i.mnemonic in ("je", "jne")) else None
        if taken is not None:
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
                flags.clear()
        if known is not None and ops and ops[0].type == X.X86_OP_REG:
            fam = reg_family(d.reg_name(ops[0].reg))
            if fam and fam[1] in (4, 8):
                values[fam[0]] = known & ((1 << (8 * fam[1])) - 1)
        flags.update(next_flags)
        # A proved untaken edge has exactly the current fallthrough state.
        # A join still discards it at the top of the next iteration.
        if i.is_call or i.is_ret or (i.is_jump and not (range_folding and taken is False)):
            values, flags = {}, {}
    folded = _render(body, edits, keep_encoding=range_folding)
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
    cleaned = _render(folded, dead, keep_encoding=range_folding)
    result = cleaned or folded
    return (_straight_line(result) if range_folding and entry_facts else result), folds


@lru_cache(maxsize=32)
def optimize_helpers(graph: tuple[NativeFrameBody, ...], growth_budget: int,
                     entry_facts: tuple[tuple[str, int], ...] = (), *, range_folding: bool = True) -> FixedPointResult:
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
    range_folding = range_folding and bool(entry_facts)
    root_address = graph[0].address if graph else None
    bodies = graph
    rounds = calls = folds = growth = 0
    root_calls = root_folds = 0
    budget_blocked = False
    while True:
        rounds += 1
        leaves = {b.address: code for b in bodies
                  if not (entry_facts and b.address == root_address)
                  and (code := _closed_fallthrough_code(None, b, {}, allow_final_jump=range_folding)) is not None}
        next_bodies = []
        changed = False
        for body in bodies:
            edits = {i.address: (leaves[i.branch_target], None)
                     for i in sweep(body.code, body.address)
                     if i.is_call and i.branch_target != body.address and i.branch_target in leaves}
            expanded = _render(body, edits, keep_encoding=range_folding)
            # These facts describe only this private root invocation. A child
            # may reach the original root recursively with different arguments.
            candidate, folded = _simplify(expanded or body,
                                          entry_facts if body.address == root_address else (),
                                          range_folding=range_folding)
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
