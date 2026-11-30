"""Native, fixed-entry rewrites of linked x86 TCG code. All offsets here are TC-relative."""

import iced_x86 as ix

F = ix.FlowControl
M = ix.Mnemonic
K = ix.OpKind
C = ix.Code
R = ix.Register
DIRECT = (F.UNCONDITIONAL_BRANCH, F.CONDITIONAL_BRANCH)
STOP = (F.UNCONDITIONAL_BRANCH, F.INDIRECT_BRANCH, F.RETURN, F.EXCEPTION)
_NAMES = {v: k for k, v in vars(C).items() if k.isupper()}

# Intel's recommended single-instruction NOPs. Padding is visible in the receipt.
NOPS = [
    bytes.fromhex(x)
    for x in (
        "",
        "90",
        "6690",
        "0f1f00",
        "0f1f4000",
        "0f1f440000",
        "660f1f440000",
        "0f1f8000000000",
        "0f1f840000000000",
        "660f1f840000000000",
    )
]


def padding(n):
    return NOPS[9] * (n // 9) + NOPS[n % 9]


def encode(inst, ip):
    enc = ix.Encoder(64)
    enc.encode(inst, ip)
    return enc.take_buffer()


def executable_end(u):
    return min(u.ldst_end, u.tc_size)


def pool_constant(inst, code, ip, unit):
    if not inst.is_ip_rel_memory_operand:
        return None
    off = inst.ip_rel_memory_address - ip
    if unit.pool_start is None or off < unit.pool_start or off + 8 > len(code):
        return None
    if not any(p.slot_off == off for p in unit.pool):
        return None
    return int.from_bytes(code[off : off + 8], "little")


def short_form(i):
    n = i.copy()
    if i.is_jcc_near or i.is_jmp_near:
        n.as_short_branch()
    elif i.code == C.MOV_R64_IMM64 and (
        i.immediate64 < 2**31 or i.immediate64 >= 2**64 - 2**31
    ):
        n = ix.Instruction.create_reg_i32(
            C.MOV_RM64_IMM32, i.op0_register, (i.immediate64 + 2**31) % 2**32 - 2**31
        )
    elif i.op_count == 2 and i.op1_kind in (
        K.IMMEDIATE32,
        K.IMMEDIATE32TO64,
        K.IMMEDIATE16,
    ):
        name = _NAMES[i.code].replace("_IMM32", "_IMM8").replace("_IMM16", "_IMM8")
        alt = getattr(C, name, None)
        bits = 16 if i.op1_kind == K.IMMEDIATE16 else 32
        imm = (i.immediate(1) + 2 ** (bits - 1)) % 2**bits - 2 ** (bits - 1)
        if alt is None or alt == i.code or not -128 <= imm < 128:
            return i
        n.code = alt
        n.op1_kind = {
            16: K.IMMEDIATE8TO16,
            32: K.IMMEDIATE8TO32,
            64: K.IMMEDIATE8TO64,
        }.get(64 if i.op1_kind == K.IMMEDIATE32TO64 else bits, K.IMMEDIATE8)
        n.immediate8 = imm & 255
    else:
        return i
    try:
        return n if len(encode(n, i.ip)) < i.len else i
    except ValueError:
        return i


def mov_constant(i, value):
    if i.code == C.MOV_R32_RM32:
        return ix.Instruction.create_reg_u32(
            C.MOV_R32_IMM32, i.op0_register, value & 0xFFFFFFFF
        )
    if i.code == C.MOV_R64_RM64:
        if value <= 0xFFFFFFFF:
            return ix.Instruction.create_reg_u32(
                C.MOV_R32_IMM32, ix.RegisterExt.full_register32(i.op0_register), value
            )
        if value >= 2**64 - 2**31:
            return ix.Instruction.create_reg_i32(
                C.MOV_RM64_IMM32, i.op0_register, value - 2**64
            )
    return i


def regions_of_code(unit, member, code, ip, public_record):
    """Protect QEMU's mutable fields, guest boundaries, entry paths and return addresses."""
    end = executable_end(unit)
    ops = list(ix.Decoder(64, code[:end], ip=ip))
    if not ops or any(i.is_invalid for i in ops) or ops[-1].next_ip != ip + end:
        return [], {}, set(), set()
    starts = {i.ip - ip: i for i in ops}
    anchors = {0, end, min(15, end)}
    anchors.update(k for i in unit.insns for k in (i.host_start, i.host_end))
    anchors.update(r.host_return_offset for r in unit.recovery)
    anchors.update(
        x for l in unit.ldst for x in (l.slow_start, l.slow_end, l.raddr_off)
    )
    mutable = {x for x in public_record.jmp_insn_offset if x != 65535}
    resets = {x for x in public_record.jmp_reset_offset if x != 65535}
    internal = {field for _, field, _ in member.patched_edges} if member else set()
    anchors.update(resets)
    protected = set()
    for i in ops:
        off = i.ip - ip
        if i.flow_control in DIRECT:
            anchors.add(i.near_branch_target - ip)
        if i.is_ip_rel_memory_operand:
            anchors.add(i.ip_rel_memory_address - ip)
        if (
            off < 15
            or off + 1 in mutable | internal
            or i.flow_control in (F.CALL, F.INDIRECT_CALL)
            or any(off <= field < off + i.len for field in mutable | internal)
        ):
            anchors.update((off, off + i.len))
            protected.add(off)
        if i.flow_control != F.NEXT:
            anchors.add(off + i.len)
    # Non-executable pools are never swept. Guard stubs can return to the original
    # code; their continuations and all out-of-line recovery starts are re-entry roots.
    for site in unit.sites:
        if site.insn_off >= end and ip <= site.value < ip + end:
            anchors.add(site.value - ip)
    if unit.stub_start is not None:
        for i in ix.Decoder(64, code[unit.stub_start :], ip=ip + unit.stub_start):
            if i.flow_control in DIRECT:
                anchors.add(i.near_branch_target - ip)
    anchors = {a for a in anchors if a in starts or a == end}
    return ops, starts, protected, anchors


def rewrite(code, ip, unit, member, record, mode, stats):
    ops, starts, protected, anchors = regions_of_code(unit, member, code, ip, record)
    if not ops:
        return code
    # The splice certificate and guard hashes cover physical instruction spans.
    # Preserve them verbatim here; the O4 linker handles them separately.
    if unit.native_fragments:
        stats["certified_splice_bodies"] += 1
        return code
    from .opportunities import live_after, rename_dead_range, reorder_pool

    if mode == "ReorderData":
        return reorder_pool(code, ip, unit, stats)
    changes = {}
    if mode == "FrameOptimizerPass":
        if unit.stub_start is not None or unit.splice_applied or unit.inline_start is not None:
            return code
        from .opportunities import forward_frame_loads, forward_saved_spills

        entries = {i.near_branch_target - ip for i in ops if i.flow_control in DIRECT}
        entries.update(i.ip_rel_memory_address - ip for i in ops if i.is_ip_rel_memory_operand)
        entries.update(site.value - ip for site in unit.sites if ip <= site.value < ip + len(code))
        entries.update(r.host_return_offset for r in unit.recovery)
        entries.update(x for ld in unit.ldst for x in (ld.slow_start, ld.raddr_off))
        entries.update(x for x in record.jmp_reset_offset if x != 65535)
        changes.update(forward_frame_loads(ops, ip, entries, stats))
        changes.update(forward_saved_spills(ops, ip, unit, record, stats))
    if mode == "RegReAssign":
        live = live_after(ops, ip)
        boundaries = sorted(anchors)
        for lo, hi in zip(boundaries, boundaries[1:]):
            if lo in protected:
                continue
            window = []
            while lo < hi:
                window.append(starts[lo])
                lo += starts[lo].len
            changes.update(rename_dead_range(window, ip, live, stats))
    for i in ops:
        off = i.ip - ip
        if off in protected:
            continue
        after = i
        if mode == "ShortenInstructions":
            after = short_form(i)
        elif mode == "RemoveNops" and i.mnemonic == M.NOP:
            after = None
        elif (
            mode == "StripRepRet"
            and i.mnemonic == M.RET
            and code[off : off + i.len].startswith(b"\xf3")
        ):
            after = i.copy()
            after.has_rep_prefix = False
        elif (
            mode == "SimplifyConditionalTailCalls" and member and i.is_jcc_short_or_near
        ):
            dest = starts.get(i.near_branch_target - ip)
            if (
                dest
                and dest.is_jmp_short_or_near
                and any(dest.ip - ip + 1 == f for _, f, _ in member.patched_edges)
            ):
                n = i.copy()
                n.near_branch64 = dest.near_branch_target
                try:
                    encode(n, i.ip)
                except ValueError:
                    n.as_near_branch()
                after = n
        elif mode == "SimplifyRODataLoads":
            val = pool_constant(i, code, ip, unit)
            if val is not None:
                after = mov_constant(i, val)
        elif mode in ("NormalizeCFG", "FixupBranches", "Peepholes"):
            if i.flow_control not in DIRECT:
                continue
            dst = i.near_branch_target - ip
            if dst == off + i.len and (
                i.is_jcc_short_or_near or i.is_jmp_short_or_near
            ):
                if mode != "NormalizeCFG" or i.is_jcc_short_or_near:
                    after = None
            elif mode == "Peepholes" and dst in starts and dst not in protected:
                tail = starts[dst]
                if tail.is_jmp_short_or_near and tail.near_branch_target != i.ip:
                    after = i.copy()
                    after.near_branch64 = tail.near_branch_target
        if after is not i:
            changes[off] = after
    if not changes:
        return code
    out = bytearray(code)
    boundaries = sorted(anchors)
    for lo, hi in zip(boundaries, boundaries[1:]):
        if lo in protected:
            continue
        block = []
        cursor = lo
        while cursor < hi:
            inst = starts.get(cursor)
            if inst is None:
                break
            block.append(inst)
            cursor += inst.len
        if cursor != hi or not any(i.ip - ip in changes for i in block):
            continue
        packed = bytearray()
        try:
            for i in block:
                off = i.ip - ip
                n = changes.get(off, i)
                if n is None:
                    continue
                addr = ip + lo + len(packed)
                if n is i and (
                    addr == i.ip
                    or (not i.is_ip_rel_memory_operand and i.flow_control not in DIRECT)
                ):
                    raw = code[off : off + i.len]
                else:
                    raw = encode(n, addr)
                    check = ix.Decoder(64, raw, ip=addr).decode()
                    if (
                        check.code != n.code
                        or check.near_branch_target != n.near_branch_target
                        and n.flow_control in DIRECT
                        or n.is_ip_rel_memory_operand
                        and check.ip_rel_memory_address != n.ip_rel_memory_address
                    ):
                        raise ValueError("instruction re-encoding changed its operand")
                packed.extend(raw)
        except ValueError:
            stats["range_or_encoding_refusals"] += 1
            continue
        if len(packed) > hi - lo:
            stats["no_room"] += 1
            continue
        fill = hi - lo - len(packed)
        # When an unconditional transfer to the next block was removed, this
        # sequence falls through the padding. Never NOP over a runtime slot.
        encoded = packed + padding(fill)
        if encoded != code[lo:hi]:
            stats["rewritten_windows"] += 1
            stats["selected_instructions"] += sum(i.ip - ip in changes for i in block)
            stats["padding_bytes"] += fill
            out[lo:hi] = encoded
    return bytes(out)
