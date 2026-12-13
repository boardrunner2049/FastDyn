"""Specialize native selector switches in a single private helper invocation.

An unknown operation side-exits to its original instruction with the original
frame and register state. In particular a call can invalidate spilled argument
facts. Returning to the shared helper before the call also retains its original
return PC. ELF addresses are labels and never treated as runtime constants.
"""
from collections import deque
from dataclasses import dataclass

from capstone import x86 as X

from ..analysis.hostops import reg_family
from ..decode.x86 import decoder, sweep, tiles
from ..model.native import NativeFrameBody, SYSV_INTEGER_ARGUMENTS
from .native_helper_graph import _asm, _direct_template, _signed
from .native_inline import NativeInlineError


@dataclass(frozen=True)
class SwitchResult:
    body: NativeFrameBody
    resolved_tables: int
    folded_branches: int
    shared_exits: int
    dead_return_clears: tuple[str, ...] = ()


# A passthrough instruction may kill tracked values; it never generates facts
# unless explicitly handled below. Other instructions transfer back to QEMU.
_COPY = frozenset("""
    endbr64 nop push pop mov movabs movzx movsx movsxd lea xor and or not
    add sub cmp test bt shl shr sar setne sete sbb cmove cmovne
""".split())


def _read(d, operand, facts):
    mask = (1 << (operand.size * 8)) - 1
    if operand.type == X.X86_OP_IMM:
        return operand.imm & mask
    if operand.type == X.X86_OP_REG:
        name = d.reg_name(operand.reg)
        if name in facts:
            return facts[name] & mask
        family = reg_family(name)
        if family and family[0] in facts:
            shift = 8 if name in ("ah", "bh", "ch", "dh") else 0
            return (facts[family[0]] >> shift) & mask
    return None


def _condition(mnemonic, facts):
    z, c = facts.get("zf"), facts.get("cf")
    if mnemonic in ("je", "jne") and z is not None:
        return bool(z) == (mnemonic == "je")
    if mnemonic in ("jb", "jae") and c is not None:
        return bool(c) == (mnemonic == "jb")
    if mnemonic in ("ja", "jbe") and c is not None and z is not None:
        return bool(c or z) == (mnemonic == "jbe")
    return None


def _assign(d, dst, value, facts, incoming):
    """Partial writes preserve upper bits; a 32-bit write zero-extends."""
    name = d.reg_name(dst.reg)
    family = reg_family(name)
    if family:
        reg, width = family
        mask = (1 << (8 * width)) - 1
        if width in (4, 8):
            facts[reg] = value & mask
        else:
            # Even if predecessors disagree on the upper lanes, the known
            # low byte remains available at the join.
            facts[name] = value & mask
            if reg in incoming:
                shift = 8 if name in ("ah", "bh", "ch", "dh") else 0
                facts[reg] = (incoming[reg] & ~(mask << shift)) | ((value & mask) << shift)


def _transfer(d, incoming):
    """Compute full-register and arithmetic-flag facts after one instruction."""
    facts = dict(incoming)
    for reg in d.regs_access()[1]:
        name = d.reg_name(reg)
        if name in ("rflags", "eflags"):
            facts.pop("zf", None)
            facts.pop("cf", None)
        family = reg_family(name)
        if family:
            # An unknown partial write kills the old full-register value.
            # Drop narrower aliases conservatively as well.
            for key in tuple(facts):
                alias = reg_family(key)
                if alias and alias[0] == family[0]:
                    facts.pop(key)
    ops = d.operands
    if d.mnemonic in ("sete", "setne") and ops[0].type == X.X86_OP_REG:
        outcome = _condition("je" if d.mnemonic == "sete" else "jne", incoming)
        if outcome is not None:
            _assign(d, ops[0], int(outcome), facts, incoming)
    if len(ops) != 2:
        return facts
    dst, src = ops
    a, b = _read(d, dst, incoming), _read(d, src, incoming)
    mnemonic = d.mnemonic
    value = None
    if mnemonic in ("mov", "movabs", "movzx"):
        value = b
    elif mnemonic == "lea" and src.type == X.X86_OP_MEM:
        m = src.mem
        # Anything dependent on the image load bias stays symbolic/unknown.
        if m.base and not m.index and not m.segment and d.addr_size == 8:
            base = incoming.get(d.reg_name(m.base))
            if base is not None:
                value = base + m.disp
    elif (mnemonic in ("and", "or", "xor", "add", "sub") and dst.type == X.X86_OP_REG
          and a is not None and b is not None):
        mask = (1 << (8 * dst.size)) - 1
        if mnemonic == "and":
            value = a & b
        elif mnemonic == "or":
            value = a | b
        elif mnemonic == "xor":
            value = a ^ b
        elif mnemonic == "sub":
            value = a - b
        else:
            value = a + b
        facts["cf"] = int(value < 0 or value > mask)
        value &= mask
        facts["zf"] = int(value == 0)
    elif mnemonic in ("test", "cmp") and a is not None and b is not None:
        facts["zf"] = int((a & b) == 0 if mnemonic == "test" else a == b)
        facts["cf"] = int(mnemonic == "cmp" and a < b)
    if value is not None and dst.type == X.X86_OP_REG:
        _assign(d, dst, value, facts, incoming)
    return facts


@dataclass(frozen=True)
class _Step:
    kind: str
    edges: tuple[int, ...]
    literal: int | None = None


def _dead_return_clears(pcs, detail, steps, dead):
    """Use caller liveness only in uninterrupted XOR-zero / RET suffixes.

    Keep the final XOR so the flags match on every entry into the suffix.
    """
    removed = {}
    if not dead:
        return removed
    suffix = set()
    for pc in sorted(pcs, reverse=True):
        insn = detail[pc]
        if steps[pc].kind != "copy" or insn.mnemonic != "xor" or len(insn.operands) != 2:
            continue
        dst, src = insn.operands
        if dst.type != X.X86_OP_REG or src.type != X.X86_OP_REG or dst.reg != src.reg:
            continue
        reg = reg_family(insn.reg_name(dst.reg))
        following, = steps[pc].edges
        if reg is None or reg[1] not in (4, 8):
            continue
        if following in suffix:
            if reg[0] in dead:
                removed[pc] = reg[0]
        elif steps[following].kind != "ret":
            continue
        suffix.add(pc)
    return removed


def specialize_helper_switch(root, caller_arguments, tables, *, dead_return_regs=()):
    """Return a compact, relocatable helper with resolved private switch edges."""
    source = sweep(root.code, root.address)
    if not tables or not caller_arguments or not tiles(source, root.address, root.address + len(root.code)):
        raise NativeInlineError("helper_switch_unavailable", "missing switch, caller facts or complete code")
    if (len(dict(caller_arguments)) != len(caller_arguments)
            or any(name not in SYSV_INTEGER_ARGUMENTS or type(v) is not int or not 0 <= v < 2**64
                   for name, v in caller_arguments)):
        raise NativeInlineError("helper_switch_arguments", "invalid integer caller facts")

    insns = {i.address: i for i in source}
    detail = {i.address: i for i in decoder().disasm(root.code, root.address)}
    starts = {t.start: t for t in tables}
    loads = {t.load: t for t in tables}
    jumps = {t.jump: t for t in tables}

    def visit(pc, facts):
        i = insns[pc]
        if pc in jumps:
            t = jumps[pc]
            index = facts.get("table_index")
            if facts.get("table") == t.jump and index is not None and 0 <= index < len(t.targets):
                return _Step("table", (t.targets[index],)), facts
            return _Step("shared", ()), facts
        if i.is_ret and i.raw == b"\xc3":
            return _Step("ret", ()), facts
        if i.is_jump and i.branch_target in insns:
            try:
                _direct_template(i)
            except NativeInlineError:
                return _Step("shared", ()), facts
            if i.mnemonic == "jmp":
                return _Step("jump", (i.branch_target,)), facts
            taken = _condition(i.mnemonic, facts)
            if taken is not None:
                return _Step("fold", (i.branch_target if taken else i.end,)), facts
            return _Step("conditional", (i.branch_target, i.end)), facts
        if (i.mnemonic not in _COPY or i.end not in insns
                or i.rip_target is not None and root.address <= i.rip_target < root.address + len(root.code)):
            return _Step("shared", ()), facts
        d = detail[pc]
        after = _transfer(d, facts)
        if i.mnemonic in ("sete", "setne") and d.operands[0].type == X.X86_OP_REG:
            value = _condition("je" if i.mnemonic == "sete" else "jne", facts)
            value = int(value) if value is not None else None
            if value is not None:
                return _Step("literal", (i.end,), value), after
        if pc in starts:
            after["table"] = starts[pc].jump
            after.pop("table_index", None)
        if pc in loads:
            t = loads[pc]
            index = facts.get(t.index_reg)
            if facts.get("table") == t.jump and index is not None:
                after["table_index"] = index
                if 0 <= index < len(t.targets):
                    # The original read is a sign-extended word from this
                    # bound ELF's immutable, mapped load segment. Preserve
                    # its value without any dependence on run-time load bias.
                    delta = t.targets[index] - t.table
                    return _Step("literal", (i.end,), delta), after
            else:
                after.pop("table_index", None)
        return _Step("copy", (i.end,)), after

    # Intersect facts at each join, including backedges into the entry.
    # Losing a fact can only add a branch arm or turn a switch into a side exit.
    states = {root.address: dict(caller_arguments)}
    pending = deque(states)
    steps = {}
    while pending:
        pc = pending.popleft()
        step, outgoing = visit(pc, states[pc])
        steps[pc] = step
        for edge in step.edges:
            if edge not in insns:
                raise NativeInlineError("helper_switch_target", "edge outside helper instructions")
            prior = states.get(edge)
            merged = outgoing if prior is None else {k: v for k, v in prior.items() if outgoing.get(k) == v}
            if prior != merged:
                states[edge] = merged
                pending.append(edge)

    # An edge previously proved constant can become an ordinary shared exit
    # after convergence. Remove its obsolete private successor from emission.
    reachable, pending = set(), [root.address]
    while pending:
        pc = pending.pop()
        if pc not in reachable:
            reachable.add(pc)
            pending.extend(steps[pc].edges)
    resolved = sum(steps[pc].kind == "table" for pc in reachable)
    if not resolved:
        raise NativeInlineError("helper_switch_unknown", "no reachable switch has one proven index")
    removed = set()
    for t in tables:
        if t.jump not in reachable or steps[t.jump].kind != "table":
            continue
        # In the admitted fallthrough arm, LEA and MOV consume no flags.
        # The original ADD overwrites all CMP flags, and the table word
        # becomes a literal. No flag observer remains before that overwrite.
        if t.guard in reachable and steps[t.branch] == _Step("fold", (t.start,)):
            removed.add(t.guard)
        suffix = [pc for pc in reachable if t.start <= pc < t.jump]
        outputs = {"flags"}
        for pc in suffix:
            dst = detail[pc].operands[0]
            outputs.add(reg_family(detail[pc].reg_name(dst.reg))[0])
        if _dead_before_observation(steps[t.jump].edges[0], outputs, detail, steps):
            removed.update(suffix)
    # Once a SETcc or branch becomes unconditional, its register-only
    # comparison may have no surviving consumer. Keep flag writes across
    # every memory observation, shared exit, or unresolved conditional.
    for pc in reachable:
        i, d = insns[pc], detail[pc]
        if (i.mnemonic in ("cmp", "test") and all(op.type in (X.X86_OP_IMM, X.X86_OP_REG)
                                                   for op in d.operands)
                and _dead_before_observation(i.end, {"flags"}, detail, steps)):
            removed.add(pc)
    dead_clears = _dead_return_clears(reachable, detail, steps, dead_return_regs)
    removed.update(dead_clears)
    body = _emit(root, insns, steps, reachable, removed)
    return SwitchResult(body, resolved, sum(steps[pc].kind == "fold" for pc in reachable),
                        sum(steps[pc].kind == "shared" for pc in reachable),
                        tuple(sorted(set(dead_clears.values()))))


def _dead_before_observation(pc, live, detail, steps):
    """Require every dispatch output to be overwritten before any read or exit."""
    seen = set()
    while pc not in seen:
        seen.add(pc)
        step = steps[pc]
        if step.kind in ("jump", "fold"):
            pc, = step.edges
            continue
        d = detail[pc]
        if step.kind == "literal":
            dst = reg_family(d.reg_name(d.operands[0].reg))
            if dst and dst[1] in (4, 8):
                live.discard(dst[0])
            if not live:
                return True
            pc, = step.edges
            continue
        if step.kind != "copy":
            return False
        if d.mnemonic in ("nop", "endbr64"):
            pc, = step.edges
            continue
        if d.mnemonic not in ("mov", "movabs", "movzx", "movsx", "xor", "and", "or",
                              "sub", "add", "test", "cmp"):
            return False
        ops = d.operands
        if any(op.type == X.X86_OP_MEM or op.type == X.X86_OP_REG
               and reg_family(d.reg_name(op.reg)) is None for op in ops):
            return False
        reads, writes = d.regs_access()
        zero = (d.mnemonic == "xor" and ops[0].type == ops[1].type == X.X86_OP_REG
                and ops[0].reg == ops[1].reg)
        for reg in reads:
            family = reg_family(d.reg_name(reg))
            if family and family[0] in live and not zero:
                return False
        for reg in writes:
            family = reg_family(d.reg_name(reg))
            if family and family[1] in (4, 8):
                live.discard(family[0])
        if d.mnemonic in ("xor", "and", "or", "sub", "add", "test", "cmp"):
            live.discard("flags")
        if not live:
            return True
        pc, = step.edges
    return False


def _emit(root, insns, steps, reachable, removed):
    # Rebase the symbolic body away from the complete original interval. An
    # exit to an original instruction must never alias a private instruction
    # during selected-frame lowering, regardless of private growth or shrink.
    base = root.address + len(root.code)
    pcs = sorted(reachable)
    plans, labels, cursor = [], {}, base
    for n, pc in enumerate(pcs):
        i, step = insns[pc], steps[pc]
        following = pcs[n + 1] if n + 1 < len(pcs) else None
        labels[pc] = cursor
        target = None
        if pc in removed:
            raw = b""
        elif step.kind in ("table", "fold", "jump"):
            target = step.edges[0]
            raw = b'' if following == target else b'\xe9' + bytes(4)
        elif step.kind == "shared":
            raw, target = b'\xe9' + bytes(4), pc
        elif step.kind == "literal":
            raw = _asm(f"mov {i.dst_reg}, {step.literal}")
        elif step.kind == "conditional":
            raw, target = _direct_template(i), step.edges[0]
        else:
            raw = i.raw
        plans.append((i, step.kind, raw, target))
        cursor += len(raw)
    out = bytearray()
    for i, kind, raw, target in plans:
        if not raw:
            continue
        end = base + len(out) + len(raw)
        code = bytearray(raw)
        if target is not None:
            dest = target if kind == "shared" else labels[target]
            code[-4:] = _signed(dest - end, 4)
        elif i.rip_target is not None:
            field = i.disp_offset
            if field <= 0 or field + 4 > len(raw) - i.imm_size:
                raise NativeInlineError("helper_switch_rip", "unsupported RIP reference")
            code[field:field + 4] = _signed(i.rip_target - end, 4)
        out.extend(code)
    return NativeFrameBody(base, bytes(out))
