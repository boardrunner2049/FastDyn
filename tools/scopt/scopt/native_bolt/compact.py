"""Physical suffix compaction for private TBs while preserving all runtime entries and bound pool users."""

import iced_x86 as ix

from scopt.formats.sc_records import ScRecord
from scopt.link import NativeLinkerV2

from .instructions import DIRECT, F, M, encode, short_form


def compact(code, ip, unit, record, fields, mode, *, preserve_search=False):
    if (
        unit.stub_start is not None
        or unit.native_fragments
        or unit.splice_applied
        or unit.inline_start is not None
    ):
        return code
    stop = unit.ldst_end
    pool = unit.pool_start
    if pool is None and len(code) != stop:
        return code
    if pool is not None and (
        pool != (stop + 7) // 8 * 8 or any(p.nlong != 1 for p in unit.pool)
    ):
        return code
    ops = list(ix.Decoder(64, code[:stop], ip=ip))
    if not ops or any(i.is_invalid for i in ops):
        return code
    terminal = next((i for i in reversed(ops) if i.mnemonic != M.NOP), None)
    if terminal is None or terminal.flow_control not in (
        F.UNCONDITIONAL_BRANCH,
        F.INDIRECT_BRANCH,
        F.RETURN,
    ):
        return code
    # QEMU addresses all chain slots and reset entries relative to the original TC.
    pinned = max(
        [15]
        + [x for x in record.jmp_reset_offset if x != 65535]
        + [x + 4 for x in record.jmp_insn_offset if x != 65535]
        + [f + 4 for f in fields]
        + [p.host_return_offset for p in unit.recovery]
        + [x for ld in unit.ldst for x in (ld.slow_start, ld.raddr_off)]
        + [i.next_ip - ip for i in ops if i.flow_control in (F.CALL, F.INDIRECT_CALL)]
    )
    if preserve_search:
        pinned = max([pinned, *(i.host_end for i in unit.insns),
                      *(ld.slow_end for ld in unit.ldst)])
    continuations = {ip + ld.raddr_off for ld in unit.ldst}
    if any(
        i.is_ip_rel_memory_operand
        and ip <= i.ip_rel_memory_address < ip + (pool if pool is not None else stop)
        and (i.mnemonic != M.LEA or i.ip_rel_memory_address not in continuations)
        for i in ops
    ):
        return code
    if any(
        f.target_abs is not None
        and ip <= f.target_abs < ip + len(code)
        and f.width == 8
        for f in unit.reloc.fixups
    ):
        return code
    mapping = {}
    seq = []
    cursor = ip
    for i in ops:
        mapping[i.ip] = cursor
        n = i
        if i.ip - ip >= pinned and mode == "CompactRemoveNops" and i.mnemonic == M.NOP:
            continue
        if (
            i.ip - ip >= pinned
            and mode == "CompactShortenInstructions"
            and (
                i.flow_control not in DIRECT
                or ip <= i.near_branch_target < ip + len(code)
            )
        ):
            n = short_form(i)
        size = i.len if n is i else len(encode(n, i.ip))
        seq.append((i, n, cursor, size))
        cursor += size
    if cursor == ip + stop:
        return code
    new_pool = pool - (stop - (cursor - ip)) if pool is not None else None
    if pool is not None and new_pool == pool:
        return code
    out = bytearray()
    try:
        for i, n, addr, size in seq:
            if i.flow_control in DIRECT and ip <= i.near_branch_target < ip + len(code):
                if i.near_branch_target not in mapping:
                    return code
                n = n.copy()
                n.near_branch64 = mapping[i.near_branch_target]
            if (
                i.is_ip_rel_memory_operand
                and pool is not None
                and ip + pool <= i.ip_rel_memory_address < ip + len(code)
            ):
                n = n.copy()
                n.memory_displacement = i.ip_rel_memory_address + new_pool - pool
            if n is i and (
                addr == i.ip
                or (i.flow_control not in DIRECT and not i.is_ip_rel_memory_operand)
            ):
                raw = code[i.ip - ip : i.next_ip - ip]
            else:
                raw = encode(n, addr)
            if len(raw) != size:
                return code
            out.extend(raw)
    except ValueError:
        return code
    if pool is not None:
        out.extend(bytes(new_pool - len(out)))
        out.extend(code[pool:])
    return bytes(out)


class CompactPrivateMembers(NativeLinkerV2):
    def _layout_firmware_region(
        self, plan, effective, guarded_fields, start, by_uid, *, alias
    ):
        args = (plan, effective, guarded_fields, start, by_uid)
        members, end = super()._layout_firmware_region(*args, alias=alias)
        if alias:
            return members, end

        def emit(idx, tc, code):
            m = members[idx]
            record = ScRecord.from_bytes(by_uid[m.source_uid].record)
            return compact(
                code,
                self.header.code_address + tc,
                m.effective_unit,
                record,
                [f for _, f, _ in m.patched_edges],
                self.mode, preserve_search=not plan.trusted,
            )

        lengths = [len(emit(i, m.tc_offset, m.code)) for i, m in enumerate(members)]
        if all(m.tc_size == n for m, n in zip(members, lengths)):
            return members, end
        packed, new_end = super()._layout_firmware_region(
            *args, alias=alias, code_sizes=lengths, emit_code=emit
        )
        self.stats["compacted_members"] += sum(
            m.tc_size != n for m, n in zip(members, lengths)
        )
        self.stats["bytes_removed"] += sum(
            m.tc_size - n for m, n in zip(members, lengths)
        )
        self.stats["region_span_bytes_saved"] += end - new_end
        return packed, new_end
