"""Chain the direct-memory arm of a native QEMU load followed by a Thumb BL."""
from __future__ import annotations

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

    The copied suffix admits only position-independent, nontrapping integer code
    and accesses to fields in the permanently mapped CPU object. No guest access
    or exception-producing operation can acquire a new host return address.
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


def _load_path(unit, tail, binding, last, *, stack_return=False):
    """Identify the original soft-MMU return and prove the RAM arm's exit stores."""
    if (binding.lookup.cpu_model != 'cortex-m4' or not unit.reloc.relocatable or unit.splice_applied
            or unit.native_fragments or unit.stub_start is not None or unit.inline_start is not None
            or unit.code[tail.off:tail.end] != tail.raw or unit.bindings.unchecked_host_pointers or len(unit.ldst) != 1 or not unit.ldst[0].is_ld
            or not 0 < tail.end < unit.body_end < unit.ldst_end <= unit.pool_start <= len(unit.code)):
        return None
    load, = unit.ldst
    mem = [m for m in unit.opmarks if m.kind in (OpMarkKind.QEMU_LD, OpMarkKind.QEMU_ST)]
    if (len(mem) != 1 or mem[0].kind != OpMarkKind.QEMU_LD or mem[0].insn_idx is None
            or not 0 <= mem[0].insn_idx <= last.index or (mem[0].insn_idx == last.index) != stack_return
            or load.slow_start != unit.body_end
            or load.slow_end != unit.ldst_end or not 0 <= mem[0].host_off < load.raddr_off <= tail.off):
        return None
    guest = unit.insns[mem[0].insn_idx]
    if not guest.host_start <= mem[0].host_off < load.raddr_off <= guest.host_end:
        return None
    ops = tuple(decoder().disasm(unit.code[:unit.ldst_end], 0))
    by_off = {op.address: op for op in ops}
    if (not ops or ops[-1].address + ops[-1].size != unit.ldst_end
            or not {load.slow_start, load.raddr_off, mem[0].host_off, tail.off, tail.end}.issubset(by_off)):
        return None
    tc = binding.source.header.code_address + unit.tc_offset
    # Cross-check all QEMU slow-branch metadata against native targets and the
    # actual machine-code return. Keep the helper's original explicit fault RA.
    sites = {k: [s for s in unit.sites if s.kind == k] for k in SiteKind}
    slow_jumps = sites[SiteKind.LDST_FAST_JCC]
    ra_sites = sites[SiteKind.MOVI_LDST_RA]
    returns = sites[SiteKind.LDST_RET_JMP]
    if (not slow_jumps or {s.field_off for s in slow_jumps} != {i for i in load.jcc_fields if i is not None}
            or len(ra_sites) != 1 or len(returns) != 1 or len(sites[SiteKind.HELPER_CALL]) != 1
            or len(sites[SiteKind.LDST_HELPER_CALL]) != 1):
        return None
    ret, ra = returns[0], ra_sites[0]
    slow_call = sites[SiteKind.LDST_HELPER_CALL][0]
    if any(site.insn_off not in by_off for site in (ra, ret, slow_call)):
        return None
    ra_op = by_off[ra.insn_off]
    if (not load.slow_start <= ra.insn_off < slow_call.insn_off < ret.insn_off or ret.insn_off != load.slow_end - 5
            or ret.field_off != ret.insn_off + 1 or ret.enc != Encoding.REL32 or ra.enc != Encoding.RIPREL32
            or ra_op.mnemonic != 'lea' or len(ra_op.operands) != 2 or ra_op.operands[1].type != X.X86_OP_MEM
            or ra_op.operands[1].mem.base != X.X86_REG_RIP or ra_op.operands[1].mem.index
            or ra_op.address + ra_op.size + ra_op.operands[1].mem.disp != load.raddr_off
            or ra.value != tc + load.raddr_off or ret.value != ra.value
            or bytes(by_off[ret.insn_off].bytes) != b'\xe9' + pack('<i', load.raddr_off - load.slow_end)
            or not _pool_call(unit, slow_call, by_off[slow_call.insn_off], slow_call.value)):
        return None
    helper_site = sites[SiteKind.HELPER_CALL][0]
    if (helper_site.insn_off != tail.off + 3 or tail.func != binding.lookup.helper
            or not _pool_call(unit, helper_site, by_off[helper_site.insn_off], binding.lookup.helper)
            or not any(h.id == tail.helper_id and h.name == 'lookup_tb_ptr' and h.symbol == 'helper_lookup_tb_ptr'
                       and h.module == binding.lookup.module and h.func == tail.func for h in unit.bindings.helpers)):
        return None
    jumps = {s.insn_off for s in slow_jumps}
    for s in slow_jumps:
        op = by_off.get(s.insn_off)
        if (op is None or op.mnemonic != 'jne' or len(op.operands) != 1 or op.operands[0].type != X.X86_OP_IMM
                or op.operands[0].imm != load.slow_start or not mem[0].host_off <= op.address < load.raddr_off
                or op.address + op.imm_offset != s.field_off or s.value != tc + load.slow_start):
            return None
    load_op = next((op for op in ops if op.address + op.size == load.raddr_off), None)
    if (load_op is None or load_op.mnemonic not in ('mov', 'movsx', 'movzx', 'movsxd', 'movbe')
            or len(load_op.operands) != 2 or load_op.operands[0].type != X.X86_OP_REG
            or not _mem_read(load_op, load_op.operands[1]) or max(jumps) >= load_op.address):
        return None
    # Exclude every alternative entry to our copy or edited tail. The sole
    # other branch on the hot path is the intact entry icount exit. The memory
    # stub accepts only ordinary moves, its original helper and terminal jump.
    layout = binding.lookup.layout
    for op in ops:
        at = op.address
        if at < tail.off:
            if at in jumps:
                continue
            if (op.mnemonic in ('jl', 'js') and at < unit.insn0_start and len(op.operands) == 1
                    and op.operands[0].type == X.X86_OP_IMM and op.operands[0].imm == tail.end):
                continue
            if stack_return:
                effect = _integer_effect(op, layout, unit.key.cs_base, at_entry=at == 0)
                if (effect and effect[0] and all(field.name == "thumb" for field in effect[0])
                        and not any(arg.type == X.X86_OP_MEM and (arg.mem.base == X.X86_REG_RIP or arg.mem.segment)
                                    for arg in op.operands)):
                    # The chosen wrapper reads the live Thumb bit after the loaded-PC write.
                    continue
            if not _fast_load_op(op, layout, unit.key.cs_base, tlb=mem[0].host_off <= at < load.raddr_off, entry=at == 0):
                return None
        elif load.slow_start <= at < ret.insn_off and at != slow_call.insn_off:
            if op.mnemonic not in ('mov', 'movsx', 'movzx', 'movsxd', 'lea'):
                return None
    if (unit.body_end - tail.end != 12 or unit.code[tail.end:tail.end + 3] != b'\x48\x8d\x05'
            or unit.code[tail.end + 7] != 0xe9 or tc + unit.body_end + int.from_bytes(
                unit.code[tail.end + 8:unit.body_end], 'little', signed=True) != binding.tb_ret):
        return None
    if stack_return:
        return ret.field_off
    fields = {'regs[15]': unit.static_exits[0].dest_vaddr, 'regs[14]': (last.vaddr + last.size) | 1, 'neg.can_do_io': 1}
    suffix = [op for op in ops if load.raddr_off <= op.address < tail.off]
    if not all(layout.has_field(name) for name in fields) or not _literal_exit_values(suffix, tail, layout, fields):
        return None
    return ret.field_off


def emit_ram_bl(unit, tail, binding, last, limit, reasons, *, new_tb=None):
    """Preserve the faultable load and exact lookup return PC on every cold path."""
    ret_field = _load_path(unit, tail, binding, last)
    if ret_field is None:
        reasons['unproved_ram_load'] += 1
        return None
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
