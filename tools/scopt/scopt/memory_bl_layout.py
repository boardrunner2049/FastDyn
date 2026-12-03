"""Keep a packed public memory-BL in place using its local scalar literal pool."""

from struct import pack, unpack_from

from capstone import CS_GRP_JUMP
from capstone import x86 as X

from .decode.x86 import decoder
from .formats.enums import Encoding, SiteKind
from .link import round_up
from .multi_bl import NO_JUMP, RESET_NOP, _cold_exit


def _local_literals(unit, tail, tc):
    """Verify the whole pool, each native reader and the absence of entries into the data."""
    sites = {s.field_off: s for s in unit.sites
             if s.kind in (SiteKind.HELPER_CALL, SiteKind.LDST_HELPER_CALL)}
    refs = {}
    live = {}
    for p in unit.pool:
        off, field = p.slot_off, p.user_field_off
        site = sites.get(field)
        if (site is None or field in refs or site.enc != Encoding.POOL_INDIRECT
                or site.width != 4 or not 0 <= site.insn_off <= unit.ldst_end - 6
                or field != site.insn_off + 2 or p.rtype != 2
                or p.nlong != 1 or p.addend != -4 or site.value != p.data0
                or off < unit.pool_start or off + 8 > len(unit.code) or (tc + off) % 8
                or unit.code[site.insn_off:field] != b"\xff\x15"
                or field + 4 + unpack_from("<i", unit.code, field)[0] != off
                or unpack_from("<Q", unit.code, off)[0] != p.data0):
            return None
        if field == tail.off + 5:
            if off != tail.pool_slot_off or site.kind != SiteKind.HELPER_CALL:
                return None
        else:
            if (site.kind != SiteKind.LDST_HELPER_CALL or not unit.body_end <= site.insn_off < unit.ldst_end
                    or off == tail.pool_slot_off):
                return None
            live[off] = p.data0
        refs[field] = off
    if (refs.keys() != sites.keys() or tail.off + 5 not in refs
            or sorted(set(refs.values())) != list(range(unit.pool_start, len(unit.code), 8))
            or len(unit.code) != max(refs.values()) + 8):
        return None
    if unit.code[unit.ldst_end:unit.pool_start] != b"\x90" * (unit.pool_start - unit.ldst_end):
        return None
    # The enclosing memory proof validates the entire native instruction stream.
    # Check actual addressing as well as metadata before reusing any dead byte.
    poll = None
    for op in decoder().disasm(unit.code[:unit.ldst_end], 0):
        for a in op.operands:
            if a.type == X.X86_OP_MEM and a.mem.base == X.X86_REG_RIP:
                target = op.address + op.size + a.mem.disp
                if unit.ldst_end <= target < unit.end_offset - unit.tc_offset:
                    if refs.get(op.address + op.disp_offset) != target:
                        return None
        if not op.group(CS_GRP_JUMP) or op.operands[0].type != X.X86_OP_IMM:
            continue
        to = op.operands[0].imm
        if op.address < unit.insn0_start and to == tail.end:
            if poll is not None or bytes(op.bytes[:2]) != b"\x0f\x8c" or op.size != 6:
                return None
            poll = op.address + 2
        elif tail.off < to < unit.body_end or unit.ldst_end <= to < unit.end_offset - unit.tc_offset:
            return None
    return refs, live, poll


def _placement(start, limit, size, live):
    """Prefer untouched literals. Otherwise pack aligned scalar words around the cold code."""
    p = start
    for lo in (*sorted(live), limit):
        if p + size <= lo:
            return p, {old: old for old in live}
        p = lo + 8
    # The two boundaries recover any initial/final partial word. An aligned
    # interior interval intersects the minimum number of whole pool words.
    for p in (start, limit - size, round_up(start, 8)):
        if not start <= p <= limit - size:
            continue
        prefix = range(round_up(start, 8), p - 7, 8)
        suffix = range(round_up(p + size, 8), limit - 7, 8)
        if len(prefix) + len(suffix) >= len(live):
            slots = [*prefix, *suffix]
            return p, dict(zip(sorted(live), slots))
    return None


def preserve_local_layout(unit, tail, binding, rec, search, limit, field):
    """Return (record, body, placement mode) only after the normal BL proof succeeds."""
    tc = binding.source.header.code_address + rec.tc_offset
    desc = binding.source.header.code_address + rec.tb_offset
    if (limit < unit.end_offset or tc % 8 or desc % 4 or tail.end + 12 != unit.body_end
            or rec.tc_offset + unit.ldst_end + len(search) > limit):
        return None
    verified = _local_literals(unit, tail, tc)
    if verified is None:
        return None
    refs, live, poll = verified
    room = limit - rec.tc_offset - len(search)
    # The normal emitter already admitted the guest transfer and verified the original
    # dispatcher exit, memory operations and fault return addresses. Keep its hot E9.
    hot_end = field + 4
    for size in (20, 16):
        placement = _placement(unit.ldst_end, room, size, live)
        if placement is None:
            continue
        off, slots = placement
        end = max([off + size, *(value + 8 for value in slots.values())])
        if end > room:
            continue
        code = bytearray(unit.code[:unit.ldst_end]) + b"\xcc" * (end - unit.ldst_end)
        if size == 20:
            reset = off
            cold = _cold_exit(tc, desc, binding.tb_ret, reset)
            if cold is None:
                continue
            mode = "unchanged_literals" if all(k == v for k, v in slots.items()) else "repacked_literals"
            code[hot_end:tail.end] = b"\xcc" * (tail.end - hot_end)
        else:
            # The old, taken JL enters with SF != OF. Normal cold entry clears
            # both flags. LEA preserves flags, so RAX is descriptor|3 on expiration
            # and descriptor|0 for the ordinary pending public link.
            if poll is None or hot_end + 15 > unit.body_end:
                continue
            reset = hot_end
            prefix = RESET_NOP + b"\x31\xc0\xe9" + pack("<i", off - (reset + 15))
            code[reset:unit.body_end] = prefix + b"\xcc" * (unit.body_end - reset - len(prefix))
            code[poll:poll + 4] = pack("<i", off - poll - 4)
            lea = desc - (tc + off + 7)
            ret = binding.tb_ret - (tc + off + 16)
            if not all(-(1 << 31) <= d < 1 << 31 for d in (lea, ret)):
                continue
            cold = b"\x48\x8d\x05" + pack("<i", lea) + b"\x7d\x02\x0c\x03\xe9" + pack("<i", ret)
            mode = "shared_icount_exit"
        if max(field, reset) >= NO_JUMP:
            continue
        code[tail.off:hot_end] = b"\x90" * (field - 1 - tail.off) + b"\xe9" + pack("<i", reset - hot_end)
        code[off:off + size] = cold
        for old, new in slots.items():
            code[new:new + 8] = pack("<Q", live[old])
        for user, old in refs.items():
            if old in slots:
                code[user:user + 4] = pack("<i", slots[old] - user - 4)
        new_rec = rec.replace(tc_size=len(code), end_offset=rec.tc_offset + len(code) + len(search),
                              jmp_insn_offset=(field, NO_JUMP), jmp_reset_offset=(reset, NO_JUMP))
        return new_rec.to_bytes(fix_checksum=True), bytes(code) + search, mode
    return None
