"""Native transforms that need operand liveness or a resolved literal pool."""

import struct
from collections import Counter

import iced_x86 as ix

from .instructions import DIRECT, STOP, F, K, M, R, encode

INFO = ix.InstructionInfoFactory()
LOW = (R.RAX, R.RCX, R.RDX, R.RBX, R.RSI, R.RDI)


def reorder_pool(code, ip, unit, stats):
    """Permute bound eight-byte literals, repairing every RIP user in the body."""
    if (
        unit.stub_start is not None
        or unit.native_fragments
        or unit.inline_start is not None
    ):
        return code
    entries = unit.pool
    if not entries or any(e.nlong != 1 or e.addend not in (-4, 0) for e in entries):
        return code
    slots = sorted({e.slot_off for e in entries})
    if len(slots) < 2 or slots != list(range(slots[0], slots[-1] + 1, 8)):
        return code
    decoder = ix.Decoder(64, code[: unit.ldst_end], ip=ip)
    users = []
    heat = Counter()
    first = {}
    for inst in decoder:
        if inst.is_invalid:
            return code
        if (
            inst.flow_control in DIRECT
            and slots[0] <= inst.near_branch_target - ip < slots[-1] + 8
        ):
            return code
        if not inst.is_ip_rel_memory_operand:
            continue
        target = inst.ip_rel_memory_address - ip
        if not slots[0] <= target < slots[-1] + 8:
            continue
        co = decoder.get_constant_offsets(inst)
        if (
            target not in slots
            or co.displacement_size != 4
            or inst.mnemonic not in (M.CALL, M.JMP, M.MOV)
        ):
            return code
        users.append((inst, co.displacement_offset, target))
        heat[target] += 16 if inst.ip - ip < unit.body_end else 1
        first.setdefault(target, inst.ip)
    order = sorted(slots, key=lambda s: (-heat[s], first.get(s, 2**64), s))
    dst = dict(zip(order, slots))
    if order == slots:
        return code
    out = bytearray(code)
    for src, to in dst.items():
        out[to : to + 8] = code[src : src + 8]
    for inst, offset, slot in users:
        struct.pack_into(
            "<i", out, inst.ip - ip + offset, ip + dst[slot] - inst.next_ip
        )
        new = ix.Decoder(64, out[inst.ip - ip :], ip=inst.ip).decode()
        target = new.ip_rel_memory_address - ip
        if out[target : target + 8] != code[slot : slot + 8]:
            raise ValueError("literal permutation changed a bound operand")
    stats["moved_literals"] += sum(a != b for a, b in dst.items())
    stats["retargeted_pool_users"] += sum(dst[s] != s for _, _, s in users)
    return bytes(out)


def full_definition(i, register):
    return (
        i.mnemonic == M.MOV
        and i.op0_kind == K.REGISTER
        and i.op0_register in (register, ix.RegisterExt.full_register32(register))
        and (
            i.op1_kind != K.REGISTER
            or ix.RegisterExt.full_register(i.op1_register) != register
        )
        and i.op1_kind != K.MEMORY
    )


def live_after(ops, ip):
    """Compute GPR liveness with all registers live at unknown exits."""
    from collections import deque

    regs = set(range(R.RAX, R.R15 + 1))
    starts = {i.ip - ip: i for i in ops}
    succ = {}
    preds = {a: [] for a in starts}
    uses = {}
    defs = {}
    for a, i in starts.items():
        read = set()
        kill = set()
        for access in INFO.info(i).used_registers():
            r = ix.RegisterExt.full_register(access.register)
            if r not in regs:
                continue
            if access.access in (
                ix.OpAccess.READ,
                ix.OpAccess.COND_READ,
                ix.OpAccess.READ_WRITE,
                ix.OpAccess.READ_COND_WRITE,
            ):
                read.add(r)
            if access.access in (
                ix.OpAccess.WRITE,
                ix.OpAccess.READ_WRITE,
            ) and access.register in (r, ix.RegisterExt.full_register32(r)):
                kill.add(r)
        if i.flow_control in (F.CALL, F.INDIRECT_CALL):
            read.update((R.RDI, R.RSI, R.RDX, R.RCX, R.R8, R.R9, R.RSP))
            kill.update((R.RAX, R.RCX, R.RDX, R.RSI, R.RDI, R.R8, R.R9, R.R10, R.R11))
        uses[a], defs[a] = read, kill
        after = [] if i.flow_control in STOP else [i.next_ip - ip]
        if i.flow_control in DIRECT:
            after.append(i.near_branch_target - ip)
        if not after:
            after.append(None)
        succ[a] = after
        for b in after:
            if b in preds:
                preds[b].append(a)
    before = {a: set() for a in starts}
    queue = deque(reversed(starts))
    while queue:
        a = queue.popleft()
        new = uses[a] | (set().union(*(before.get(b, regs) for b in succ[a])) - defs[a])
        if new != before[a]:
            before[a] = new
            queue.extend(preds[a])
    return {
        a: set().union(*(before.get(b, regs) for b in targets))
        for a, targets in succ.items()
    }


def rename_dead_range(block, ip, live, stats):
    changes = {}
    for idx, i in enumerate(block):
        a = i.ip - ip
        if i.op0_kind != K.REGISTER or a in changes:
            continue
        high = ix.RegisterExt.full_register(i.op0_register)
        if not R.R8 <= high <= R.R15 or not full_definition(i, high):
            continue
        for low in LOW:
            edits = {}
            for j in block[idx:]:
                off = j.ip - ip
                if (
                    off in changes
                    or j.flow_control != F.NEXT
                    or any(j.op_kind(k) == K.MEMORY for k in range(j.op_count))
                ):
                    break
                refs = {
                    ix.RegisterExt.full_register(r.register)
                    for r in INFO.info(j).used_registers()
                }
                if low in refs:
                    break
                if high in refs:
                    n = j.copy()
                    for k in range(j.op_count):
                        if j.op_kind(k) != K.REGISTER:
                            continue
                        r = j.op_register(k)
                        if ix.RegisterExt.full_register(r) != high:
                            continue
                        if r not in (high, ix.RegisterExt.full_register32(high)):
                            break
                        n.set_op_register(
                            k, low if r == high else ix.RegisterExt.full_register32(low)
                        )
                    if any(
                        ix.RegisterExt.full_register(r.register) == high
                        for r in INFO.info(n).used_registers()
                    ):
                        break
                    edits[off] = n
                if high not in live[off] and low not in live[off]:
                    if len(edits) >= 2 and sum(
                        len(encode(n, ip + k)) for k, n in edits.items()
                    ) < sum(t.len for t in block if t.ip - ip in edits):
                        changes.update(edits)
                        stats["renamed_live_ranges"] += 1
                    break
            if a in changes:
                break
    return changes


def reachable_size(member, record, arena, stats):
    """Find dead suffixes after scopt has resolved all internal member edges."""
    u = member.effective_unit
    if (
        u.stub_start is not None
        or u.inline_start is not None
        or u.native_fragments
        or u.splice_applied
    ):
        return member.tc_size
    ip = arena + member.tc_offset
    ops = {i.ip - ip: i for i in ix.Decoder(64, member.code[: u.ldst_end], ip=ip)}
    roots = {0, 15, *[x for x in record.jmp_reset_offset if x != 65535]}
    fields = [x for x in record.jmp_insn_offset if x != 65535] + [
        f for _, f, _ in member.patched_edges
    ]
    roots.update(
        i.ip - ip
        for i in ops.values()
        if any(i.ip - ip <= f < i.next_ip - ip for f in fields)
    )
    roots.update(p.host_return_offset for p in u.recovery)
    roots.update(x for ld in u.ldst for x in (ld.slow_start, ld.raddr_off))
    todo = list(roots)
    seen = set()
    limit = 16
    while todo:
        off = todo.pop()
        if off in seen:
            continue
        i = ops.get(off)
        if i is None or i.is_invalid:
            return member.tc_size
        seen.add(off)
        limit = max(limit, i.next_ip - ip)
        if i.is_ip_rel_memory_operand:
            target = i.ip_rel_memory_address - ip
            if 0 <= target < member.tc_size:
                if not any(p.slot_off == target and p.nlong == 1 for p in u.pool):
                    return member.tc_size
                limit = max(limit, target + 8)
        if i.flow_control in DIRECT and 0 <= i.near_branch_target - ip < member.tc_size:
            todo.append(i.near_branch_target - ip)
        if i.flow_control not in STOP:
            todo.append(i.next_ip - ip)
    if limit < member.tc_size:
        stats["removed_code_bytes"] += max(0, u.ldst_end - limit)
        stats["removed_trailing_bytes"] += member.tc_size - limit
        stats["trimmed_members"] += 1
    return limit
