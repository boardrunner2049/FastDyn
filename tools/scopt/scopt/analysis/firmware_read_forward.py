"""Carry the addend from an ordinary TCG read hit over a private conditional edge.

Two reads of the same guest halfword still execute, each at its captured host
instruction. Only an existing TLB hit reaches the second read directly. A slow
first read gets a private copy of the straight-line state updates and resumes
at the original jump slots, where either successor performs its full lookup.
"""

from dataclasses import dataclass
from struct import pack, unpack_from

from ..formats.enums import Encoding, ExitKind, SiteKind
from .firmware_branch_threading import condition_fields


def _rel32(loc, dest):
    displacement = dest - (loc + 4)
    if not -(1 << 31) <= displacement < (1 << 31):
        raise ValueError("private read continuation exceeds rel32 range")
    return pack("<i", displacement)


def _jmp(at, dest):
    return b"\xe9" + _rel32(at + 1, dest)


@dataclass(frozen=True)
class ReadHead:
    base_field: int
    offset: int
    init: bytes
    tag_table: bytes
    access_at: int
    signed: bool
    memop: int


def _head(unit, layout):
    if (
        not unit.ldst
        or not unit.insns
        or unit.insn0_start != 15
        or unit.meta_status != "ok"
        or unit.native_fragments
        or unit.splice_applied
        or unit.stub_start is not None
    ):
        return None
    access = unit.ldst[0]
    if (
        not access.is_ld
        or access.op_ordinal != 0
        or access.jcc_fields[1] is not None
        or not unit.insn0_start < access.raddr_off <= unit.body_end <= access.slow_start
        or not access.slow_start < access.slow_end <= unit.tc_size == len(unit.code)
    ):
        return None
    off, code = unit.insn0_start, unit.code
    # Original TCG effective address. In the second form EBX retains the
    # unmodified base and R12D receives the address. Replay this exact setup.
    if code[off : off + 2] != b"\x8b\x5d":
        return None
    base = int.from_bytes(code[off + 2 : off + 3], "little", signed=True)
    reg = layout.classify(base, 4)
    if not reg or not reg.exact or not reg.name.startswith("regs["):
        return None
    if code[off + 3 : off + 5] == b"\x83\xc3":
        n, mov_addr, end_addr = 6, bytes.fromhex("488bfb"), bytes.fromhex("8d7301")
        raw_loads = (bytes.fromhex("0fb71c3b"), bytes.fromhex("0fbf1c3b"))
    elif code[off + 3 : off + 6] == bytes.fromhex("448d63"):
        n, mov_addr, end_addr = 7, bytes.fromhex("498bfc"), bytes.fromhex("418d742401")
        raw_loads = (bytes.fromhex("450fb7243c"), bytes.fromhex("450fbf243c"))
    else:
        return None
    init = code[off : off + n]
    at = off + n
    # Both reads must select the same TCG read tag and table using the same
    # first/last-byte page check. The table mask and base displacements are
    # compared between producer and consumer even across runtime builds.
    prefix = mov_addr + bytes.fromhex("48c1ef0523bd")
    if code[at : at + len(prefix)] != prefix:
        return None
    at += len(prefix)
    if code[at + 4 : at + 7] != bytes.fromhex("4803bd"):
        return None
    table = code[at : at + 11]
    at += 11
    compare = end_addr + bytes.fromhex("81e600fcffff3b370f85")
    if code[at : at + len(compare)] != compare:
        return None
    branch = at + len(compare)
    if (
        access.jcc_fields[0] != branch
        or branch + 8 >= access.raddr_off
        or branch + 4 + unpack_from("<i", code, branch)[0] != access.slow_start
        or code[branch + 4 : branch + 8] != bytes.fromhex("488b7f18")
    ):
        return None
    at = branch + 8
    raw = code[at : access.raddr_off]
    if raw not in raw_loads or access.raddr_off > unit.insns[0].host_end:
        return None
    signed = raw == raw_loads[1]
    if not signed:
        # The original TLB compare produced equal flags on a hit. The new
        # address setup can leave different x86 flags; admit only users that
        # overwrite them before any read, branch, helper or recovery point.
        nxt = access.raddr_off
        shift = bytes.fromhex("d1e3") if n == 6 else bytes.fromhex("41d1e4")
        if (
            code[nxt : nxt + 2] != b"\xc7\x85"
            or nxt + 10 + len(shift) > unit.body_end
            or code[nxt + 6 : nxt + 10] != bytes(4)
            or code[nxt + 10 : nxt + 10 + len(shift)] != shift
        ):
            return None
        flags = layout.classify(unpack_from("<i", code, nxt + 2)[0], 4)
        if not flags or not flags.exact or flags.name != "CF":
            return None
    return ReadHead(base, init[-1], init, table, at, signed, access.oi)


@dataclass(frozen=True)
class Hop:
    member: int
    slot: int
    init: bytes
    load: int


@dataclass(frozen=True)
class ReadRoute:
    condition: int
    slow_jump: int
    state: bytes
    condition_opcode: bytes
    fall: Hop
    taken: Hop

    @property
    def size(self):
        return len(self.fall.init) + len(self.taken.init) + 10 + len(self.state) + 11

    def emit(self, code, start, offsets):
        first = len(code)
        for hop in (self.fall, self.taken):
            code.extend(hop.init)
            code.extend(_jmp(start + len(code), offsets[hop.member] + hop.load))
        cold = len(code)
        code.extend(self.state)
        code.extend(self.condition_opcode + _rel32(start + len(code) + 2, start + self.taken.slot - 1))
        code.extend(_jmp(start + len(code), start + self.fall.slot - 1))
        code[self.slow_jump : self.slow_jump + 5] = _jmp(self.slow_jump, cold)
        field = self.condition + 2
        code[field : field + 4] = _rel32(field, first + len(self.fall.init) + 5)
        # The two bytes of alignment before the original fall-through slot
        # become a short jump. The cold continuation still reaches the slot.
        code[field + 4 : field + 6] = b"\xeb" + pack("b", first - (field + 6))


def _state_suffix(unit, head, jcc, layout):
    """Prove that copying the post-read prefix repeats exactly its guest state updates."""
    code = unit.code
    first = unit.ldst[0].raddr_off
    # The producer returns its signed halfword in EBX, then performs a guest
    # compare with zero. Bind every write to the matched QEMU CPU layout.
    pos = first
    if code[pos : pos + 2] != b"\x89\x5d":
        return None
    dest = int.from_bytes(code[pos + 2 : pos + 3], "little", signed=True)
    field = layout.classify(dest, 4)
    if not field or not field.exact or not field.name.startswith("regs[") or dest == head.base_field:
        return None
    pos += 3
    for name, op, immediate in [
        ("NF", b"\x89\x9d", b""),
        ("ZF", b"\x89\x9d", b""),
        ("CF", b"\xc7\x85", pack("<I", 1)),
        ("VF", b"\xc7\x85", bytes(4)),
    ]:
        if code[pos : pos + 2] != op or pos + 6 + len(immediate) > jcc:
            return None
        ref = layout.classify(unpack_from("<i", code, pos + 2)[0], 4)
        if (
            not ref
            or not ref.exact
            or ref.name != name
            or code[pos + 6 : pos + 6 + len(immediate)] != immediate
        ):
            return None
        pos += 6 + len(immediate)
    ref = layout.classify(-4, 1)
    if (
        not ref
        or not ref.exact
        or ref.name != "neg.can_do_io"
        or code[pos:jcc] != bytes.fromhex("c645fc0185db")
    ):
        return None
    return code[first:jcc]


def read_routes(plan, units, exits_of, layout, base):
    """Discover two-way private branches whose successors repeat a proven read translation."""
    if not plan.trusted or plan.trusted_entry_offset != 15 or layout is None:
        return {}
    outgoing = {}
    for edge in plan.edges:
        if edge.kind == "branch" and edge.target_member is not None and not edge.guarded:
            outgoing.setdefault(edge.source_member, []).append(edge)
    routes = {}
    heads = {}

    def first_read(index):
        member = plan.members[index]
        uid = member.source_uid
        if member.patches:
            return None
        if uid not in heads:
            heads[uid] = _head(units[uid], layout)
        return heads[uid]

    for index, branches in outgoing.items():
        if len(branches) != 2:
            continue
        src = units[plan.members[index].source_uid]
        if len(src.ldst) != 1:
            continue
        h = first_read(index)
        if not h or not h.signed or h.init[3:5] != b"\x83\xc3":
            continue
        access = src.ldst[0]
        # The only returning miss path is this straight-line TCG helper call.
        # A second exit into the ordinary-hit continuation would not carry RDI.
        slow = access.slow_start
        code = src.code
        if (
            access.slow_end - slow != 31
            or code[slow : slow + 6] != bytes.fromhex("8bf3488bfdba")
            or code[slow + 6 : slow + 10] != pack("<I", access.oi)
            or code[slow + 10 : slow + 13] != bytes.fromhex("488d0d")
            or slow + 17 + unpack_from("<i", code, slow + 13)[0] != access.raddr_off
            or code[slow + 17 : slow + 19] != bytes.fromhex("ff15")
            or code[slow + 23 : slow + 26] != bytes.fromhex("0fbfd8")
        ):
            continue
        jumps = [
            s
            for s in src.sites
            if s.kind == SiteKind.LDST_RET_JMP
            and s.enc == Encoding.REL32
            and s.width == 4
            and s.insn_idx == 0
            and access.slow_start <= s.insn_off < access.slow_end
            and s.field_off == s.insn_off + 1
            and s.field_off + 4 == access.slow_end
            and src.code[s.insn_off] == 0xE9
            and s.value == base + src.tc_offset + access.raddr_off
            and s.field_off + 4 + unpack_from("<i", src.code, s.field_off)[0] == access.raddr_off
        ]
        if len(jumps) != 1:
            continue
        exits = {e.id: e for e in exits_of(src.uid)}
        hops = []
        for edge in branches:
            target = first_read(edge.target_member)
            e = exits[edge.exit_id]
            # MO_SIGN changes the native extension, not the address, MMU index,
            # required alignment, translation of the last byte or access size.
            if (
                not target
                or target.signed
                or (h.memop ^ target.memop) != 0x80
                or (h.base_field, h.offset, h.tag_table)
                != (target.base_field, target.offset, target.tag_table)
                or e.kind != ExitKind.GOTO_TB
                or e.insn_offset is None
            ):
                break
            hops.append(
                (
                    Hop(edge.target_member, e.insn_offset, target.init, target.access_at),
                    condition_fields(src, e, base),
                )
            )
        if len(hops) != 2:
            continue
        hops.sort(key=lambda pair: pair[0].slot)
        (fall, fields0), (taken, fields1) = hops
        if fields0 or len(fields1) != 1:
            continue
        jcc = fields1[0] - 2
        if (
            fall.slot != jcc + 9
            or src.code[jcc + 6 : jcc + 8] != b"\x66\x90"
            or not -128 <= src.tc_size - (jcc + 8) <= 127
        ):
            continue
        state = _state_suffix(src, h, jcc, layout)
        if state is not None:
            routes[index] = ReadRoute(jcc, jumps[0].insn_off, state, src.code[jcc : jcc + 2], fall, taken)
    return routes
