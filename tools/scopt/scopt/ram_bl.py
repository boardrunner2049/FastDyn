"""Chain the direct-memory arm of a native QEMU load followed by a Thumb BL."""
from __future__ import annotations

from dataclasses import dataclass
from struct import pack

import capstone as cs
from capstone import x86 as X

from .analysis.lookup_state import _integer_effect
from .decode.search import decode_search, is_pcrel
from .decode.x86 import decoder
from .formats.enums import Encoding, OpMarkKind, SiteKind
from .formats.sc_records import ScRecord
from .link import int32_ok, relocate_unit
from .multi_bl import NO_JUMP, _cold_exit, _literal_exit_values


def _mem_read(op, operand):
    return (operand.type == X.X86_OP_MEM and operand.access == cs.CS_AC_READ
            and not operand.mem.segment and operand.mem.base not in (0, X.X86_REG_RBP, X.X86_REG_RSP, X.X86_REG_RIP)
            and operand.mem.index not in (X.X86_REG_RBP, X.X86_REG_RSP))


def _fast_load_op(op, layout, cs_base, *, tlb, entry):
    """Check writes on all direct-path instructions. Arbitrary TLB/guest reads stay live.

    The suffix admits position-independent scalar code, CPU object accesses,
    and normal RAM reads within a checked TLB fast path. Each faultable
    soft-MMU helper retains its explicit original guest restore address.
    """
    effect = _integer_effect(op, layout, cs_base, at_entry=entry)
    if effect is not None:
        return not effect[0] and not any(a.type == X.X86_OP_MEM and (a.mem.base == X.X86_REG_RIP or a.mem.segment)
                                         for a in op.operands)
    ops = op.operands
    if (op.addr_size != 8 or any(p and p != 0x66 for p in op.prefix) or len(ops) != 2
            or op.mnemonic not in ('mov', 'movzx', 'movsx', 'movsxd', 'movbe', 'cmp', 'and', 'add')):
        return False
    # The original backend reads host TLB entries and normal RAM via GPRs.
    # Treat every returned value as arbitrary; even an asynchronous read cannot
    # change a key field. No implicit write in any admitted two-operand opcode.
    if tlb and ((ops[0].type == X.X86_OP_REG and _mem_read(op, ops[1]))
                or (op.mnemonic == 'cmp' and _mem_read(op, ops[0]))):
        return all(op.reg_name(reg) not in ('rbp', 'ebp', 'bp', 'bpl', 'rsp', 'esp', 'sp', 'spl')
                   for reg in op.regs_access()[1])
    # Single/double precision guest register storage is ordinary CPU object
    # data. Exclude VFP control fields, which can affect translation.
    if op.mnemonic == 'mov' and ops[1].type in (X.X86_OP_REG, X.X86_OP_IMM) and ops[0].type == X.X86_OP_MEM:
        mem = ops[0].mem
        field = layout.classify(mem.disp, ops[0].size)
        return (not mem.index and not mem.segment and mem.base == X.X86_REG_RBP
                and field is not None and field.name.startswith('vfp.zregs[') and '].d[' in field.name)
    return False


def _pool_call(unit, site, insn, address):
    if (site.enc != Encoding.POOL_INDIRECT or site.field_off != insn.address + 2
            or bytes(insn.bytes[:2]) != b'\xff\x15' or insn.size != 6 or insn.mnemonic != 'call'):
        return False
    slot = insn.address + 6 + int.from_bytes(insn.bytes[2:6], 'little', signed=True)
    users = [p for p in unit.pool if p.user_field_off == site.field_off]
    return (len(users) == 1 and (users[0].slot_off, users[0].rtype, users[0].nlong, users[0].addend,
                                 users[0].data0) == (slot, 2, 1, -4, address)
            and unit.pool_start <= slot <= len(unit.code) - 8
            and int.from_bytes(unit.code[slot:slot + 8], 'little') == address)


@dataclass(frozen=True)
class LoadResume:
    """A checked fast load and the original stub which returns its value."""
    mark: int
    after_load: int
    slow_start: int
    return_field: int
    branch_fields: tuple[int, ...]


def _prove_load(unit, load, mark, jumps, ra, call, ret, ops, by_off, tc, *, copied):
    guest = unit.insns[mark.insn_idx]
    if not (guest.host_start <= mark.host_off < load.raddr_off <= guest.host_end
            and load.slow_start <= ra.insn_off < call.insn_off < ret.insn_off
            and ret.insn_off + 5 == load.slow_end
            and all(at in by_off for at in (mark.host_off, load.raddr_off, load.slow_start,
                                             ra.insn_off, call.insn_off, ret.insn_off))):
        return None
    lea = by_off[ra.insn_off]
    if (ra.enc != Encoding.RIPREL32 or lea.mnemonic != 'lea' or len(lea.operands) != 2
            or lea.operands[1].type != X.X86_OP_MEM or lea.operands[1].mem.base != X.X86_REG_RIP
            or lea.operands[1].mem.index or ra.field_off != lea.address + lea.disp_offset
            or lea.disp_size != 4 or lea.address + lea.size + lea.operands[1].mem.disp != load.raddr_off
            or ra.value != tc + load.raddr_off or ret.value != ra.value or ret.enc != Encoding.REL32
            or ret.field_off != ret.insn_off + 1
            or bytes(by_off[ret.insn_off].bytes) != b'\xe9' + pack('<i', load.raddr_off - load.slow_end)
            or not _pool_call(unit, call, by_off[call.insn_off], call.value)):
        return None
    if any(op.mnemonic not in ('mov', 'movsx', 'movzx', 'movsxd', 'lea') for op in ops
           if load.slow_start <= op.address < ret.insn_off and op.address != call.insn_off):
        return None
    fields = tuple(f for f in load.jcc_fields if f is not None)
    if not fields or len(set(fields)) != len(fields):
        return None
    branches = []
    for field in fields:
        s = jumps.get(field)
        op = by_off.get(s.insn_off) if s is not None else None
        if (op is None or op.mnemonic != 'jne' or len(op.operands) != 1 or op.operands[0].type != X.X86_OP_IMM
                or op.operands[0].imm != load.slow_start or not mark.host_off <= op.address < load.raddr_off
                or op.address + op.imm_offset != field or s.value != tc + load.slow_start
                or (copied and (op.imm_size != 4 or field + 4 != op.address + op.size))):
            return None
        branches.append(op.address)
    access = next((op for op in ops if op.address + op.size == load.raddr_off), None)
    if (access is None or access.mnemonic not in ('mov', 'movsx', 'movzx', 'movsxd', 'movbe')
            or len(access.operands) != 2 or access.operands[0].type != X.X86_OP_REG
            or not _mem_read(access, access.operands[1]) or max(branches) >= access.address):
        return None
    return LoadResume(mark.host_off, load.raddr_off, load.slow_start, ret.field_off, fields)


def _load_paths(unit, tail, binding, last, *, stack_return=False, multiple=False):
    """Match each soft-MMU stub and prove every instruction on the RAM path."""
    loads = unit.ldst
    if (binding.lookup.cpu_model != 'cortex-m4' or not unit.reloc.relocatable or unit.splice_applied
            or unit.native_fragments or unit.stub_start is not None or unit.inline_start is not None
            or unit.code[tail.off:tail.end] != tail.raw or unit.bindings.unchecked_host_pointers
            or not loads or (len(loads) > 1) != multiple or not all(load.is_ld for load in loads)
            or not 0 < tail.end < unit.body_end < unit.ldst_end <= unit.pool_start <= len(unit.code)):
        return None
    mem = [m for m in unit.opmarks if m.kind in (OpMarkKind.QEMU_LD, OpMarkKind.QEMU_ST)]
    if (len(loads) != len(mem) or any(m.kind != OpMarkKind.QEMU_LD or m.insn_idx is None
            or not 0 <= m.insn_idx <= last.index or (m.insn_idx == last.index) != stack_return for m in mem)):
        return None
    ops = tuple(decoder().disasm(unit.code[:unit.ldst_end], 0))
    by_off = {op.address: op for op in ops}
    if (not ops or ops[-1].address + ops[-1].size != unit.ldst_end
            or not {tail.off, tail.off + 3, tail.end}.issubset(by_off)):
        return None
    tc = binding.source.header.code_address + unit.tc_offset
    sites = {k: sorted((s for s in unit.sites if s.kind == k), key=lambda s: s.insn_off) for k in SiteKind}
    normal = sites[SiteKind.HELPER_CALL]
    if (len(normal) != 1 or normal[0].insn_off != tail.off + 3 or tail.func != binding.lookup.helper
            or not _pool_call(unit, normal[0], by_off[normal[0].insn_off], tail.func)
            or not any(h.id == tail.helper_id and h.name == 'lookup_tb_ptr' and h.symbol == 'helper_lookup_tb_ptr'
                       and h.module == binding.lookup.module and h.func == tail.func for h in unit.bindings.helpers)):
        return None
    jump_sites = sites[SiteKind.LDST_FAST_JCC]
    jumps = {s.field_off: s for s in jump_sites}
    ras, calls, returns = (sites[k] for k in (SiteKind.MOVI_LDST_RA, SiteKind.LDST_HELPER_CALL, SiteKind.LDST_RET_JMP))
    if not len(ras) == len(calls) == len(returns) == len(loads) or len(jumps) != len(jump_sites):
        return None
    previous_end, next_stub = 0, unit.body_end
    paths = []
    for load, mark, ra, call, ret in zip(loads, mem, ras, calls, returns, strict=True):
        if load.slow_start != next_stub or not previous_end <= mark.host_off < load.raddr_off <= tail.off:
            return None
        path = _prove_load(unit, load, mark, jumps, ra, call, ret, ops, by_off, tc, copied=bool(paths))
        if path is None:
            return None
        paths.append(path)
        previous_end, next_stub = path.after_load, load.slow_end
    if next_stub != unit.ldst_end or set(jumps) != {f for path in paths for f in path.branch_fields}:
        return None
    jump_offsets = {s.insn_off for s in jump_sites}
    layout = binding.lookup.layout
    for op in ops:
        at = op.address
        if at >= tail.off:
            break
        if at in jump_offsets or (op.mnemonic in ('jl', 'js') and at < unit.insn0_start and len(op.operands) == 1
                and op.operands[0].type == X.X86_OP_IMM and op.operands[0].imm == tail.end):
            continue
        if stack_return:
            effect = _integer_effect(op, layout, unit.key.cs_base, at_entry=at == 0)
            if (effect and effect[0] and all(field.name == 'thumb' for field in effect[0])
                    and not any(arg.type == X.X86_OP_MEM and (arg.mem.base == X.X86_REG_RIP or arg.mem.segment)
                                for arg in op.operands)):
                continue  # The return wrapper reads the loaded PC's live Thumb bit.
        if not _fast_load_op(op, layout, unit.key.cs_base, tlb=any(p.mark <= at < p.after_load for p in paths),
                             entry=at == 0):
            return None
    if (unit.body_end - tail.end != 12 or unit.code[tail.end:tail.end + 3] != b'\x48\x8d\x05'
            or unit.code[tail.end + 7] != 0xe9 or tc + unit.body_end + int.from_bytes(
                unit.code[tail.end + 8:unit.body_end], 'little', signed=True) != binding.tb_ret):
        return None
    if multiple:
        # Verify the descriptor+exit value as well as the dispatcher target.
        descriptor = binding.source.header.code_address + unit.tb_offset + 3
        if tc + tail.end + 7 + int.from_bytes(unit.code[tail.end + 3:tail.end + 7], 'little', signed=True) != descriptor:
            return None
    if not stack_return:
        fields = {'regs[15]': unit.static_exits[0].dest_vaddr, 'regs[14]': (last.vaddr + last.size) | 1, 'neg.can_do_io': 1}
        suffix = [op for op in ops if paths[0].after_load <= op.address < tail.off]
        if not all(layout.has_field(name) for name in fields) or not _literal_exit_values(suffix, tail, layout, fields):
            return None
    return tuple(paths)


def emit_ram_bl(unit, tail, binding, last, limit, reasons, *, new_tb=None):
    """Preserve the faultable load and exact lookup return PC on every cold path."""
    paths = _load_paths(unit, tail, binding, last)
    if paths is None:
        reasons['unproved_ram_load'] += 1
        return None
    ret_field = paths[0].return_field
    old = ScRecord.from_bytes(unit.record)
    if old.jmp_insn_offset != (NO_JUMP, NO_JUMP) or old.jmp_reset_offset != (NO_JUMP, NO_JUMP):
        reasons['occupied_jump_slot'] += 1
        return None
    tb = old.tb_offset if new_tb is None else new_tb
    moved = relocate_unit(unit, tb)
    rec = ScRecord.from_bytes(moved.record)
    ca = binding.source.header.code_address
    tc = ca + rec.tc_offset
    code = bytearray(moved.body[:rec.tc_size])
    clone = len(code)
    raddr = unit.ldst[0].raddr_off
    code.extend(code[raddr:tail.off])  # only nonfaulting, position-independent CPU/register operations
    code.extend(tail.raw[:3])  # mov rdi,rbp: original lookup's sole argument
    code.extend(b'\x48\x8b\x05' + pack('<i', tail.pool_slot_off - len(code) - 7))
    code.extend(b'\xe9' + pack('<i', tail.off + 7 - len(code) - 5))
    code[ret_field:ret_field + 4] = pack('<i', clone - ret_field - 4)
    # The cold CALL RAX ends exactly where the original CALL [RIP+disp]
    # ended. Hardware shadow-stack and QEMU GETPC/unwind semantics stay intact.
    pad = -(tc + tail.off + 1) % 4
    field = tail.off + pad + 1
    if pad <= 2:
        code[tail.off:tail.off + 7] = b'\x90' * pad + b'\xe9\0\0\0\0' + b'\xcc' * (2 - pad)
    else:
        end = len(code)
        code.extend(b'\xcc' * (-(tc + end + 1) % 4))
        address = len(code)
        field = address + 1
        code.extend(b'\xe9\0\0\0\0')
        code[tail.off:tail.off + 7] = b'\xe9' + pack('<i', address - tail.off - 5) + b'\xcc\xcc'
    code[tail.off + 7:tail.off + 9] = b'\xff\xd0'
    reset = len(code)
    cold = _cold_exit(tc, ca + tb, binding.tb_ret, reset)
    if max(reset, field) >= NO_JUMP or cold is None or not int32_ok(reset - field - 4):
        reasons['slot_or_space_unavailable'] += 1
        return None
    code[field:field + 4] = pack('<i', reset - field - 4)
    code.extend(cold)
    # Capture framing can align the search table's end. Keep every guest row
    # and trim only verified trailing zero bytes if required by placement.
    search = unit.search
    if rec.tc_offset + len(code) + len(search) > limit:
        parsed = decode_search(search, old.icount, is_pcrel(old.cflags), pc=old.pc)
        if not any(search[parsed.nbytes:]):
            search = search[:parsed.nbytes]
    end = rec.tc_offset + len(code) + len(search)
    if end > limit:
        reasons['slot_or_space_unavailable'] += 1
        return None
    record = rec.replace(tc_size=len(code), end_offset=end, jmp_insn_offset=(field, NO_JUMP),
                         jmp_reset_offset=(reset, NO_JUMP)).to_bytes(fix_checksum=True)
    return record, bytes(code) + search


def chain_ram_public(link, binding):
    from .multi_bl import _chain_public
    return _chain_public(link, binding, emit_ram_bl, slot_attr='ram_bl_slots', with_memory=True)
