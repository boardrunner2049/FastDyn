"""Chain a Thumb call after soft-MMU accesses with proven normal-return effects."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from struct import pack

import capstone as cs
from capstone import x86 as X

from .analysis.envlayout import _print_ints
from .analysis.hostops import reg_family
from .decode.search import decode_search, is_pcrel
from .decode.x86 import decoder
from .formats.enums import OpMarkKind, SiteKind
from .formats.sc_records import ScRecord
from .link import CF_USE_ICOUNT, relocate_unit
from .memory_specialization import MemorySpecialization, specialize_cache
from .multi_bl import NO_JUMP, MultiBL, _chain_public, _cold_exit, _emit_proved_call, _literal_exit_values
from .ram_bl import _fast_load_op, _pool_call


@dataclass(frozen=True, kw_only=True)
class MemoryBL(MultiBL):
    helpers: dict[int, str]
    entry_bits: int
    read_tag: int
    write_tag: int
    addend: int
    specialization: MemorySpecialization | None = None
    private_frontier: bool = False
    preserve_layout: bool = False
    chain_spills: bool = False
    chain_calls: bool = True
    chain_branches: bool = False
    chain_fallthroughs: bool = False
    chain_conditional_branches: bool = False
    fp_helpers: dict[int, str] | None = None


def prepare_memory_bl(multi_bl, qemu=None, *, fp=False, spills=False, prep=None):
    from .memory_bl_contract import reviewed_fp_helpers, verified_memory_helpers

    if spills:
        from .memory_bl_contract import check_spill_frame

        check_spill_frame(multi_bl.lookup)
    capture = multi_bl.source
    specialization = specialize_cache(capture, multi_bl.lookup.cpu_model, multi_bl.lookup.layout)
    path = qemu or ((capture.runtime or {}).get("qemu_exe_stat") or {}).get("path")
    if not path:
        raise ValueError("--chain-memory-bl requires the hash-matched QEMU executable")
    exe = Path(path)
    helpers = verified_memory_helpers(exe, multi_bl.lookup, prep=prep)
    fp_helpers = reviewed_fp_helpers(exe, multi_bl.lookup) if fp else None
    return _bind_memory_layout(multi_bl, exe, helpers, fp_helpers=fp_helpers,
                               specialization=specialization)


def _bind_memory_layout(multi_bl, exe, helpers, *, fp_helpers=None, specialization=None):
    size, read, write, addend = _print_ints(
        exe,
        [
            "sizeof(CPUTLBEntry)",
            "&((CPUTLBEntry*)0)->addr_read",
            "&((CPUTLBEntry*)0)->addr_write",
            "&((CPUTLBEntry*)0)->addend",
        ],
    )
    if (
        size < 32
        or size & (size - 1)
        or len({read, write, addend}) != 3
        or any(off < 0 or off + 8 > size or off % 8 for off in (read, write, addend))
    ):
        raise ValueError("--chain-memory-bl cannot verify the captured write and read TLB layout")
    return MemoryBL(
        multi_bl.lookup,
        multi_bl.image,
        multi_bl.pc_modifiers,
        multi_bl.witness,
        multi_bl.tb_ret,
        multi_bl.append_packed,
        helpers=helpers,
        specialization=specialization,
        fp_helpers=fp_helpers,
        entry_bits=size.bit_length() - 1,
        read_tag=read,
        write_tag=write,
        addend=addend,
    )


def _operand(op, a):
    if a.type == X.X86_OP_IMM:
        return a.imm
    if a.type == X.X86_OP_REG:
        return op.reg_name(a.reg)
    if a.type == X.X86_OP_MEM:
        return (
            op.reg_name(a.mem.base),
            op.reg_name(a.mem.index),
            a.mem.scale,
            a.mem.disp,
            a.size,
            op.reg_name(a.mem.segment),
        )
    return None


def _mem(base, disp, size, index=None):
    return base, index, 1, disp, size, None


def _matches(op, mnemonic, *operands):
    return (
        op.mnemonic == mnemonic
        and op.addr_size == 8
        and all(p in (0, 0x66) for p in op.prefix)
        and tuple(_operand(op, a) for a in op.operands) == operands
    )


def _gpr(name, size):
    family = reg_family(name) if isinstance(name, str) else None
    return bool(family and family[1] == size)


def _same_gpr(left, right):
    return bool(
        isinstance(left, str)
        and isinstance(right, str)
        and reg_family(left)
        and reg_family(right)
        and reg_family(left)[0] == reg_family(right)[0]
    )


def _fast_template(ops, data, binding, zero_extended):
    """Match prepare_host_addr's read/write tag, MMU index, width, alignment and host addend.

    On this x86-64 backend the TLB scratch registers are RDI/RSI. The compared
    tag has all intercept bits clear on the equality path. Derive the address
    register, its zero extension, page shift and both CPU TLB field offsets;
    a different address/addend, a read tag on a store or a narrower page check
    must never certify a write into ordinary guest backing memory.
    """
    if len(ops) != 10 or len(ops[0].operands) != 2 or len(ops[4].operands) != 2:
        return None
    addr = _operand(ops[0], ops[0].operands[1])
    if not _gpr(addr, 8) or addr in ("rbp", "rsp", "rdi", "rsi") or addr not in zero_extended:
        return None
    layout = binding.lookup.layout
    idx = data.oi & 15
    mask_name, table_name = (f"neg.tlb.f[{idx}].{name}" for name in ("mask", "table"))
    if not layout.has_field(mask_name) or not layout.has_field(table_name):
        return None
    page = binding.source.header.target_page_bits
    size = 1 << (data.oi >> 4 & 7)
    if size > 8 or len(ops[5].operands) != 2 or ops[5].operands[1].type != X.X86_OP_IMM:
        return None
    tag_mask = ops[5].operands[1].imm
    aligned = tag_mask & ((1 << page) - 1)
    # x86 softmmu flags are bits 6..8 on the audited system-mode build.
    if aligned >= 64 or aligned & (aligned + 1) or tag_mask != ((0xFFFFFFFF << page & 0xFFFFFFFF) | aligned):
        return None
    if aligned >= size - 1:
        addr32 = _operand(ops[4], ops[4].operands[1])
        align_ok = _gpr(addr32, 4) and _same_gpr(addr32, addr) and _matches(ops[4], "mov", "esi", addr32)
    else:
        align_ok = _matches(ops[4], "lea", "esi", _mem(addr, size - 1 - aligned, 4))
    field = binding.read_tag if data.is_ld else binding.write_tag
    access = ops[9]
    if len(access.operands) != 2 or access.mnemonic not in ("mov", "movbe", "movzx", "movsx", "movsxd"):
        return None
    memory = _mem(addr, 0, size, index="rdi")
    reg = _operand(access, access.operands[0 if data.is_ld else 1])
    operands = (reg, memory) if data.is_ld else (memory, reg)
    if (
        not isinstance(reg, str)
        or not reg_family(reg)
        or reg_family(reg)[0] in ("rsp", "rbp", "rdi", "rsi")
        or (not data.is_ld and (access.mnemonic not in ("mov", "movbe") or reg_family(reg)[1] != size))
    ):
        return None
    if (
        align_ok
        and _matches(ops[0], "mov", "rdi", addr)
        and _matches(ops[1], "shr", "rdi", page - binding.entry_bits)
        and _matches(ops[2], "and", "edi", _mem("rbp", layout.field(mask_name).off, 4))
        and _matches(ops[3], "add", "rdi", _mem("rbp", layout.field(table_name).off, 8))
        and _matches(ops[5], "and", "esi", tag_mask)
        and _matches(ops[6], "cmp", "esi", _mem("rdi", field, 4))
        and _matches(ops[7], "jne", data.slow_start)
        and _matches(ops[8], "mov", "rdi", _mem("rdi", binding.addend, 8))
        and _matches(access, access.mnemonic, *operands)
    ):
        return addr, reg
    return None


def _slow_template(ops, data, addr, reg, site, unit, binding):
    """Verify concrete SysV arguments to the authenticated scalar memory helper and its return."""
    if len(ops) != 7 or any(len(op.operands) < 1 for op in ops):
        return False
    copy = ops[0]
    if len(copy.operands) != 2:
        return False
    src = _operand(copy, copy.operands[1])
    if not _gpr(src, 4) or not _same_gpr(src, addr) or not _matches(copy, "mov", "esi", src):
        return False
    if data.is_ld:
        cpu, oi, ra, call, result, done = ops[1:]
        if (
            len(result.operands) != 2
            or result.mnemonic not in ("mov", "movzx", "movsx", "movsxd")
            or not _same_gpr(_operand(result, result.operands[0]), reg)
            or not _same_gpr(_operand(result, result.operands[1]), "rax")
        ):
            return False
        oi_reg, ra_reg = "edx", "rcx"
    else:
        val, cpu, oi, ra, call, done = ops[1:]
        if len(val.operands) != 2 or val.mnemonic != "mov":
            return False
        dst, src = (_operand(val, a) for a in val.operands)
        if dst not in ("edx", "rdx") or not _same_gpr(src, reg):
            return False
        oi_reg, ra_reg = "ecx", "r8"
    size = 1 << (data.oi >> 4 & 7)
    symbol = binding.helpers.get(site.value)
    names = (
        {1: ("ldub", "ldsb"), 2: ("lduw", "ldsw"), 4: ("ldul", "ldsl"), 8: ("ldq",)}
        if data.is_ld
        else {1: ("stb",), 2: ("stw",), 4: ("stl",), 8: ("stq",)}
    )
    return (
        symbol in {f"helper_{typ}_mmu" for typ in names.get(size, ())}
        and _matches(cpu, "mov", "rdi", "rbp")
        and _matches(oi, "mov", oi_reg, data.oi)
        and _matches(ra, "lea", ra_reg, _mem("rip", data.raddr_off - ra.address - ra.size, 8))
        and site.insn_off == call.address
        and _pool_call(unit, site, call, site.value)
        and _matches(done, "jmp", data.raddr_off)
    )


def _written_registers(op, known):
    """Track which host GPRs hold a zero-extended guest address on this path."""
    for register in op.regs_access()[1]:
        name = op.reg_name(register)
        family = reg_family(name)
        if family is None:
            continue
        wide, size = family
        if op.mnemonic in ("bsf", "bsr"):
            known.discard(wide)  # the destination is undefined for a zero input
        elif size == 4 and not op.mnemonic.startswith("cmov"):
            known.add(wide)
        elif size == 8:
            src = op.operands[1] if len(op.operands) == 2 and op.mnemonic in ("mov", "movabs") else None
            small = src is not None and (
                (src.type == X.X86_OP_IMM and 0 <= src.imm <= 0xFFFFFFFF)
                or (src.type == X.X86_OP_REG and op.reg_name(src.reg) in known)
            )
            if small:
                known.add(wide)
            else:
                known.discard(wide)


def _dispatcher_return(code, at, tc, descriptor, tb_ret):
    lea = code[at:at + 7]
    jump = code[at + 7:at + 12]
    return (len(lea) == 7 and lea[:3] == b"\x48\x8d\x05"
            and len(jump) == 5 and jump[0] == 0xe9
            and tc + at + 7 + int.from_bytes(lea[3:], "little", signed=True) == descriptor
            and tc + at + 12 + int.from_bytes(jump[1:], "little", signed=True) == tb_ret)


def _conditional_split(unit, tail, binding, last, ops, index):
    """Locate the native branch around the taken lookup and verify the original slot-one exit."""
    rec = ScRecord.from_bytes(unit.record)
    field, reset = rec.jmp_insn_offset[1], rec.jmp_reset_offset[1]
    tc = binding.source.header.code_address + unit.tc_offset
    descriptor = binding.source.header.code_address + unit.tb_offset
    if (not tail.end <= field - 1 < reset == field + 4 < unit.body_end - 24
            or (tc + field) % 4 or any(off not in index for off in (tail.end, field - 1, reset))
            or unit.code[field - 1:reset] != b"\xe9\0\0\0\0"
            or any(op.mnemonic != "nop" for op in ops[index[tail.end]:index[field - 1]])):
        return None
    if not any(s.kind == SiteKind.GOTO_TB and s.field_off == field and s.insn_off == field - 1
               and s.width == 4 and s.aux == 1 and s.insn_idx == last.index and s.value == tc + reset
               for s in unit.sites):
        return None
    pc = binding.lookup.layout.field("regs[15]")
    store = ops[index[reset]]
    if (not _matches(store, "mov", _mem("rbp", pc.off, pc.size), unit.static_exits[1].dest_vaddr)
            or reset + store.size != unit.body_end - 24
            or not _dispatcher_return(unit.code, unit.body_end - 24, tc, descriptor + 1, binding.tb_ret)):
        return None
    # Leave QEMU's test and flags intact. Only its fallthrough path traverses
    # the retired lookup, and no jump may enter the middle of that path.
    conditions = {"ja", "jae", "jb", "jbe", "je", "jg", "jge", "jl", "jle",
                  "jne", "jno", "jnp", "jns", "jo", "jp", "js"}
    splits = [s for s in unit.sites if s.kind == SiteKind.LABEL_JCC and s.insn_idx == last.index
              and unit.insns[-1].host_start <= s.insn_off < tail.off and s.value == tc + tail.end]
    if len(splits) != 1 or splits[0].insn_off not in index:
        return None
    site = splits[0]
    op = ops[index[site.insn_off]]
    if (op.mnemonic in conditions and _matches(op, op.mnemonic, tail.end)
            and site.field_off == op.address + op.imm_offset and site.width == op.imm_size):
        return op.address
    return None


def _io_entry(unit, layout):
    """Find the entry I/O state store, including already-closed ordinary prefixes.

    Keeping I/O closed in a chained memory TB makes MMIO re-execute through
    QEMU's existing recovery path. This is per-TB state, not an access check.
    """
    field = layout.field("neg.can_do_io")
    if field.size != 1 or not -128 <= field.off <= 127:
        return None
    pattern = b"\xc6\x45" + bytes((field.off & 255,))
    matches = [op.address for op in decoder().disasm(unit.code[:unit.insn0_start], 0)
               if bytes(op.bytes) in (pattern + b"\x00", pattern + b"\x01")]
    return matches[0] if len(matches) == 1 else None


def _refusal(unit, tail, binding, last, *, link_register=True, conditional=False, fp=False, spills=False):
    if (
        (not conditional and not fp and not unit.ldst)
        or not unit.reloc.relocatable
        or unit.native_fragments
        or unit.splice_applied
        or unit.stub_start is not None
        or unit.inline_start is not None
        or unit.bindings.unchecked_host_pointers
        or unit.code[tail.off : tail.end] != tail.raw
        or not 0 < tail.end < unit.body_end <= unit.ldst_end <= unit.pool_start <= len(unit.code)
    ):
        return "unsupported_public_memory_body"
    layout = binding.lookup.layout
    no_icount = not unit.key.cflags & CF_USE_ICOUNT
    entry_io = _io_entry(unit, layout) if no_icount else None
    rewrite_io = no_icount and entry_io is not None and unit.code[entry_io + 3] == 1
    if no_icount and (entry_io is None or (conditional and rewrite_io)):
        return "unsupported_no_icount_io_boundary"
    ops = list(decoder().disasm(unit.code[: unit.ldst_end], 0))
    index = {op.address: i for i, op in enumerate(ops)}
    if not ops or ops[-1].address + ops[-1].size != unit.ldst_end:
        return "incomplete_decode"
    index[unit.ldst_end] = len(ops)
    split = None
    if conditional:
        split = _conditional_split(unit, tail, binding, last, ops, index)
        if split is None:
            return "unproved_alternate_exit"
    mem_marks = [m for m in unit.opmarks if m.kind in (OpMarkKind.QEMU_LD, OpMarkKind.QEMU_ST)]
    calls = {s.insn_off: s for s in unit.sites if s.kind == SiteKind.LDST_HELPER_CALL}
    normal = [s for s in unit.sites if s.kind == SiteKind.HELPER_CALL]
    fp_calls = set()
    if fp:
        from .fp_bl import proved_fp_calls

        fp_calls = proved_fp_calls(unit, normal, tail, binding, ops, index)
        if not fp_calls:
            return "unproved_fp_helper"
        normal = [s for s in normal if s.insn_off not in fp_calls]
    if (
        len(mem_marks) != len(unit.ldst)
        or len(calls) != len(unit.ldst)
        or len(normal) != 1
        or tail.off + 3 not in index
        or tail.func != binding.lookup.helper
        or normal[0].insn_off != tail.off + 3
        or not _pool_call(unit, normal[0], ops[index[tail.off + 3]], tail.func)
        or not any(
            h.id == tail.helper_id
            and h.name == "lookup_tb_ptr"
            and h.symbol == "helper_lookup_tb_ptr"
            and h.module == binding.lookup.module
            and h.func == tail.func
            for h in unit.bindings.helpers
        )
    ):
        return "unmatched_helper_sites"
    tc = binding.source.header.code_address + unit.tc_offset
    regions = {}
    slow_end, fast_end = unit.body_end, 0
    for data, mark in zip(unit.ldst, mem_marks):
        if (
            mark.insn_idx is None
            or not 0 <= mark.insn_idx < last.index
            or any(o not in index for o in (data.slow_start, data.slow_end, data.raddr_off, mark.host_off))
            or mark.kind != (OpMarkKind.QEMU_LD if data.is_ld else OpMarkKind.QEMU_ST)
            or data.slow_start != slow_end
            or mark.host_off < fast_end
            or data.raddr_off > tail.off
        ):
            return "unmatched_memory_stubs"
        g = unit.insns[mark.insn_idx]
        if not g.host_start <= mark.host_off < data.raddr_off <= g.host_end:
            return "unmatched_memory_instruction"
        end = index[data.raddr_off]
        if end - 10 < index[mark.host_off]:
            return "unknown_tlb_template"
        fast = ops[end - 10 : end]
        slow = ops[index[data.slow_start] : index[data.slow_end]]
        if len(slow) != 7:
            return "unknown_slow_template"
        call = slow[4 if data.is_ld else 5]
        jump = fast[7]
        if (
            call.address not in calls
            or data.jcc_fields != (jump.address + jump.imm_offset, None)
            or fast[0].address in regions
        ):
            return "unmatched_memory_call"
        regions[fast[0].address] = data, fast, slow, calls[call.address]
        slow_end, fast_end = data.slow_end, data.raddr_off
    expired = unit.body_end - 12
    descriptor = binding.source.header.code_address + unit.tb_offset
    if (slow_end != unit.ldst_end or (not conditional and expired != tail.end)
            or not _dispatcher_return(unit.code, expired, tc, descriptor + 3, binding.tb_ret)):
        return "unknown_dispatcher_exit"
    # Normal returns of each attested helper preserve core fields and can_do_io.
    # The cache-wide contract excludes MPU/debug modes. Faults, device replay
    # and forced retranslation still retain
    # the original return PC, slow stub, instruction count and exception mapping.
    io = layout.field("neg.can_do_io")
    closed = False
    from .tcg_spills import SpillFrame

    frame = SpillFrame() if spills else None
    known = set()
    i = 0
    while i < len(ops) and ops[i].address < tail.off:
        op = ops[i]
        if op.address in fp_calls:
            # The native helper may change its result, volatile GPRs and the
            # two FP exception-flag bytes. All guest and MMU operations stay live.
            known.difference_update(("rax", "rcx", "rdx", "rsi", "rdi", "r8", "r9", "r10", "r11"))
            i += 1
            continue
        if op.address in regions:
            data, fast, slow, call = regions[op.address]
            registers = _fast_template(fast, data, binding, known)
            if not closed:
                return "io_enabled_at_memory"
            if registers is None:
                return "unproved_tlb_fast_path"
            if not _slow_template(slow, data, *registers, call, unit, binding):
                return "unproved_memory_helper"
            known.difference_update(("rax", "rcx", "rdx", "rsi", "rdi", "r8", "r9", "r10", "r11"))
            if data.is_ld:
                # Intersect the two possible results; modify a fully-written
                # 32-bit output identically regardless of the slow helper value.
                reg = reg_family(registers[1])[0]
                known.discard(reg)
                if reg_family(registers[1])[1] == 4 and slow[-2].operands[0].size == 4:
                    known.add(reg)
            i += 10
            continue
        if op.address == split:
            i += 1
            continue
        if (
            op.mnemonic in ("jl", "js")
            and op.address < unit.insn0_start
            and _matches(op, op.mnemonic, expired)
        ):
            i += 1
            continue
        spill = frame.classify(op) if frame is not None else None
        if spill is False:
            return "unproved_native_spill"
        if spill is None and not _fast_load_op(op, layout, unit.key.cs_base, tlb=False, entry=op.address == 0):
            return "unproved_native_effect"
        for a in op.operands:
            if (
                a.type == X.X86_OP_MEM
                and a.access & cs.CS_AC_WRITE
                and a.mem.base == X.X86_REG_RBP
                and a.mem.disp == io.off
            ):
                if not (
                    len(op.operands) == 2
                    and op.mnemonic == "mov"
                    and a.size == io.size
                    and op.operands[1].type == X.X86_OP_IMM
                ):
                    return "unknown_can_do_io"
                closed = op.operands[1].imm == 0 or op.address == entry_io
        _written_registers(op, known)
        i += 1
    if frame is not None and not frame.paired():
        return "no_paired_native_spill"
    suffix = ops[index[fast_end] : index[tail.off]] if tail.off in index else ()
    if conditional:
        suffix = [op for op in suffix if op.address != split]
    if fp_calls:
        suffix = [op for op in suffix if op.address not in fp_calls]
    fields = {
        "regs[15]": unit.static_exits[0].dest_vaddr,
        "neg.can_do_io": 1,
    }
    if rewrite_io:
        # The emitter restores this internal field in the retired lookup tail.
        del fields["neg.can_do_io"]
    if link_register:
        fields["regs[14]"] = (last.vaddr + last.size) | 1
    if not _literal_exit_values(suffix, tail, layout, fields):
        from .analysis.exit_constants import proves_exit_constants
        if (conditional or len(unit.vaddrs) != 1 or not proves_exit_constants(
                [op for op in ops if op.address < tail.off], layout, fields,
                entry_pc=unit.vaddrs[0],
                memory_helper_joins={data.raddr_off for data in unit.ldst})):
            return "unproved_call_exit"
    return None


def emit_memory_bl(unit, tail, binding, last, limit, reasons, *, new_tb=None, link_register=True, conditional=False,
                   fp=False, spills=False, layout_counts=None):
    problem = _refusal(unit, tail, binding, last, link_register=link_register, conditional=conditional, fp=fp, spills=spills)
    if problem:
        reasons[problem] += 1
        return None
    old = ScRecord.from_bytes(unit.record)
    if (old.jmp_insn_offset[0] != NO_JUMP or old.jmp_reset_offset[0] != NO_JUMP
            or (not conditional and (old.jmp_insn_offset[1], old.jmp_reset_offset[1]) != (NO_JUMP, NO_JUMP))):
        reasons["occupied_jump_slot"] += 1
        return None
    tb = old.tb_offset if new_tb is None else new_tb
    moved = relocate_unit(unit, tb)
    rec = ScRecord.from_bytes(moved.record)
    tc = binding.source.header.code_address + rec.tc_offset
    descriptor = binding.source.header.code_address + rec.tb_offset
    if conditional and not (
        _dispatcher_return(moved.body, unit.body_end - 24, tc, descriptor + 1, binding.tb_ret)
        and _dispatcher_return(moved.body, unit.body_end - 12, tc, descriptor + 3, binding.tb_ret)
    ):
        reasons["unproved_relocated_dispatcher_exit"] += 1
        return None
    reset = rec.tc_size
    cold = _cold_exit(tc, descriptor, binding.tb_ret, reset)
    no_icount = not unit.key.cflags & CF_USE_ICOUNT
    entry_io = _io_entry(unit, binding.lookup.layout) if no_icount else None
    rewrite_io = no_icount and unit.code[entry_io + 3] == 1
    restore_io = (b"\xc6\x45" + bytes((binding.lookup.layout.field("neg.can_do_io").off & 255, 1))
                  if rewrite_io else b"")
    pad = -(tc + tail.off + len(restore_io) + 1) % 4
    if len(restore_io) + pad + 5 > len(tail.raw):
        reasons["io_restore_space"] += 1
        return None
    field = tail.off + len(restore_io) + pad + 1
    if cold is None or max(reset, field) >= NO_JUMP:
        reasons["slot_or_space_unavailable"] += 1
        return None
    code = bytearray(moved.body[:reset])
    if rewrite_io:
        code[entry_io + 3] = 0
    code[tail.off : tail.end] = (restore_io + b"\x90" * pad + b"\xe9" +
                               pack("<i", reset - field - 4) +
                               b"\xcc" * (6 - pad - len(restore_io)))
    code.extend(cold)
    search = unit.search
    if rec.tc_offset + len(code) + len(search) > limit:
        parsed = decode_search(search, old.icount, is_pcrel(old.cflags), pc=old.pc)
        if not any(search[parsed.nbytes :]):
            search = search[: parsed.nbytes]
    end = rec.tc_offset + len(code) + len(search)
    if end > limit:
        if layout_counts is not None and new_tb is None and not rewrite_io:
            from .memory_bl_layout import preserve_local_layout

            local = preserve_local_layout(unit, tail, binding, rec, search, limit, field)
            if local is not None:
                record, body, mode = local
                layout_counts[mode] += 1
                return record, body
        reasons["slot_or_space_unavailable"] += 1
        return None
    return (
        rec.replace(
            tc_size=len(code),
            end_offset=end,
            jmp_insn_offset=(field, rec.jmp_insn_offset[1]),
            jmp_reset_offset=(reset, rec.jmp_reset_offset[1]),
        ).to_bytes(fix_checksum=True),
        bytes(code) + search,
    )


def chain_memory_public(link, binding):
    return _memory_calls(link, binding)


def _memory_calls(link, binding, *, preflight_frontier=frozenset()):
    counts = Counter() if binding.preserve_layout else None
    emit = partial(emit_memory_bl, layout_counts=counts) if counts is not None else emit_memory_bl
    stats = _chain_specialized(link, binding, emit, slot_attr="memory_bl_slots",
                               preflight_frontier=preflight_frontier)
    if counts is not None:
        stats["preserved_layouts"] = dict(sorted(counts.items()))
    return stats


def _chain_specialized(link, binding, emit, *, slot_attr, kind="call", preflight_frontier=frozenset()):
    """Consume the shared contract; never re-inspect global modes per site."""
    contract = binding.specialization
    if (contract is None or contract.snapshot_id != binding.source.snapshot_id
            or contract.runtime_signature != binding.source.header.runtime_signature):
        raise ValueError("memory chaining requires a specialization for this SuperCache")
    stats = _chain_public(link, binding, emit, slot_attr=slot_attr, with_memory=True, kind=kind,
                          preflight_frontier=preflight_frontier)
    if stats["public_sites"]:
        link.memory_specialization = contract.receipt()
    return stats


def _emit_branch(unit, tail, binding, last, limit, reasons, *, new_tb=None):
    emit = emit_memory_bl if unit.ldst else _emit_proved_call
    return emit(unit, tail, binding, last, limit, reasons, new_tb=new_tb, link_register=False)


def chain_branch_public(link, binding):
    """Chain a verified off-page immediate B using the same full destination entry."""
    return _chain_specialized(link, binding, _emit_branch, slot_attr="direct_b_slots", kind="branch")


def chain_fallthrough_public(link, binding):
    """Chain a sequential guest instruction to the full entry on the next page."""
    return _chain_specialized(link, binding, _emit_branch, slot_attr="fallthrough_slots", kind="fallthrough")


def chain_conditional_public(link, binding):
    """Replace only the verified taken lookup of an existing two-way guest branch."""
    emit = partial(emit_memory_bl, link_register=False, conditional=True)
    return _chain_specialized(link, binding, emit, slot_attr="conditional_b_slots", kind="conditional")


def chain_spill_public(link, binding):
    """Extend selected call passes only at remaining callers with verified spill/reload pairs."""
    from .memory_bl_contract import check_spill_frame

    check_spill_frame(binding.lookup)

    def emit(unit, tail, binding, last, limit, reasons, *, new_tb=None):
        fp = any(h.func in (binding.fp_helpers or {}) for h in unit.bindings.helpers)
        return emit_memory_bl(unit, tail, binding, last, limit, reasons, new_tb=new_tb, fp=fp, spills=True)

    return _chain_specialized(link, binding, emit, slot_attr="spill_bl_slots", kind="spill_call")


def chain_fp_public(link, binding):
    emit = partial(emit_memory_bl, fp=True)
    return _chain_specialized(link, binding, emit, slot_attr="fp_bl_slots", kind="fp_call")
