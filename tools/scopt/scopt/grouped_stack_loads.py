"""Reuse the soft-MMU read tag and addend for a proved run of aligned POP words."""
from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path
from struct import pack, unpack

import capstone as cs
from capstone import x86 as X
from elftools.elf.elffile import ELFFile

from .analysis.envlayout import sha256_file
from .analysis.hostops import reg_family
from .analysis.return_edges import THUMB_BIT
from .decode.x86 import decoder
from .formats.sc_records import ScRecord
from .link import relocate_unit
from .memory_bl import MemoryBL, _bind_memory_layout, _fast_template, _matches, _written_registers
from .multi_bl import NO_JUMP, _chain_public
from .ram_bl import _load_paths
from .ram_returns import append_cold_suffix, bind_live_lookup, finish_return, lookup_call, prepare_ram_returns


# Both predate the producer ABI export and have audited primary indexing,
# fill, victim promotion, subpage invalidation and read-slow tag semantics.
_LEGACY_TLB_BUILDS = {
    "sha256:5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f",
    "sha256:b478075de2229a1d2ef2ae34c02b796b7c12051801dbf9c21f7064384d24b9c5",
}
_TLB_ABI = "scopt_tlb_read_group_v1"
_HOST_REGS = ("rax", "rcx", "rdx", "rbx", "rsp", "rbp", "rsi", "rdi",
              "r8", "r9", "r10", "r11", "r12", "r13", "r14", "r15")
_FLAG_INPUTS = 0
for _flag in dir(X):
    if _flag.startswith(("X86_EFLAGS_TEST_", "X86_EFLAGS_PRIOR_")):
        _FLAG_INPUTS |= getattr(X, _flag)


@dataclass(frozen=True)
class GroupedLoads:
    memory: MemoryBL
    live_thumb: bool

    @property
    def source(self):
        return self.memory.source


def _read_group_abi(path):
    """Read the immutable producer contract from the already capture-matched ELF."""
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        if elf.get_machine_arch() != "x64" or not elf.little_endian:
            return False
        # The maintained QEMU exports the marker even after stripping .symtab.
        table = elf.get_section_by_name(".dynsym")
        symbols = table.get_symbol_by_name(_TLB_ABI) if table else None
        if not symbols or len(symbols) != 1:
            return False
        symbol, = symbols
        index = symbol["st_shndx"]
        if (not isinstance(index, int) or symbol["st_info"]["type"] != "STT_OBJECT"
                or symbol["st_size"] != 24):
            return False
        section = elf.get_section(index)
        if section["sh_type"] != "SHT_PROGBITS" or section["sh_flags"] & 7 != 2:
            return False
        offset = symbol["st_value"] - section["sh_addr"]
        if not 0 <= offset <= section["sh_size"] - 24:
            return False
        for segment in elf.iter_segments("PT_LOAD"):
            delta = symbol["st_value"] - segment["p_vaddr"]
            if (segment["p_flags"] == 4 and 0 <= delta <= segment["p_filesz"] - 24
                    and segment["p_offset"] + delta == section["sh_offset"] + offset):
                stream.seek(segment["p_offset"] + delta)
                version, min_bits, flags, size, read, addend = unpack("<6I", stream.read(24))
                return version == 1 and min_bits >= 1 and (flags, size, read, addend) == (0x1c0, 32, 0, 24)
        return False


def prepare_grouped_loads(lookup, qemu=None, *, elf=None, prep=None, live_thumb=False):
    exe = Path(qemu or lookup.source.runtime["qemu_exe_stat"]["path"])
    if sha256_file(exe) != lookup.layout.exe_sha256:
        raise ValueError("--group-stack-loads requires the capture-matched QEMU executable")
    if (lookup.source.header.target_page_bits != 10
            or lookup.layout.exe_sha256 not in _LEGACY_TLB_BUILDS and not _read_group_abi(exe)):
        raise ValueError("--group-stack-loads requires a reviewed x86-64 1 KiB soft-MMU runtime "
                         "or its scopt_tlb_read_group_v1 producer ABI")
    base = prepare_ram_returns(lookup, elf=elf, prep=prep, option="--group-stack-loads", require_wrappers=live_thumb)
    memory = _bind_memory_layout(base, exe, {})
    if (memory.entry_bits, memory.read_tag, memory.addend) != (5, 0, 24):
        raise ValueError("--group-stack-loads cannot verify the reviewed TLB entry layout")
    return GroupedLoads(memory, live_thumb)


def _family(name):
    family = reg_family(name)
    return family[0] if family else None


def _reads_flags(op):
    return bool(op.eflags & _FLAG_INPUTS or any(op.reg_name(r) in ("eflags", "rflags", "flags")
                                                for r in op.regs_access()[0]))


def _track_address(op, offsets, stack_offset, sp_field):
    """Track a base register as an offset from the original 32-bit guest SP."""
    value = destination = None
    if len(op.operands) == 2 and op.operands[0].type == X.X86_OP_REG:
        dest, src = op.operands
        destination = _family(op.reg_name(dest.reg))
        if op.mnemonic == "mov" and dest.size in (4, 8):
            if (src.type == X.X86_OP_MEM and src.size == 4 and src.mem.base == X.X86_REG_RBP
                    and not src.mem.index and not src.mem.segment and src.mem.disp == sp_field):
                value = stack_offset
            elif src.type == X.X86_OP_REG and src.size == dest.size:
                value = offsets.get(_family(op.reg_name(src.reg)))
        elif op.mnemonic == "add" and dest.size == 4 and src.type == X.X86_OP_IMM and destination in offsets:
            value = (offsets[destination] + src.imm) & 0xffffffff
    for arg in op.operands:
        if (arg.type == X.X86_OP_MEM and arg.access & cs.CS_AC_WRITE and arg.mem.base == X.X86_REG_RBP
                and arg.mem.disp < sp_field + 4 and arg.mem.disp + arg.size > sp_field):
            stack_offset = None
    for reg in op.regs_access()[1]:
        offsets.pop(_family(op.reg_name(reg)), None)
    if value is not None:
        offsets[destination] = value
    return stack_offset


def _group_windows(unit, tail, binding, paths):
    loads = unit.ldst
    if len(loads) not in (2, 3, 4) or any(d.oi != loads[0].oi or (d.oi >> 4) & 7 != 2 for d in loads):
        return None
    ops = list(decoder().disasm(unit.code[:tail.off], 0))
    # Each checked scalar load ends at its original backend restore address.
    ends = {op.address + op.size: index + 1 for index, op in enumerate(ops)}
    windows = {}
    for data, path in zip(loads, paths, strict=True):
        end = ends.get(path.after_load, 0)
        if end < 10 or len(path.branch_fields) != 1:
            return None
        windows[end - 10] = data
    sp_field = binding.lookup.layout.field("regs[13]").off
    offsets, zero_extended = {}, set()
    stack_offset = 0
    verified = []
    index = 0
    while index < len(ops):
        op = ops[index]
        if index in windows:
            data = windows[index]
            seq = ops[index:index + 10]
            registers = _fast_template(seq, data, binding, zero_extended)
            if not registers:
                return None
            address, result = registers
            if (offsets.get(address) != 4 * len(verified) or not _matches(seq[5], "and", "esi", 0xfffffc03)
                    or seq[5].imm_size != 4 or seq[7].imm_size != 4
                    or seq[7].address + seq[7].imm_offset != paths[len(verified)].branch_fields[0]):
                return None
            for reg in ("rdi", "rsi", _family(result)):
                offsets.pop(reg, None)
            _written_registers(seq[-1], zero_extended)
            verified.append(seq)
            index += len(seq)
            continue
        if verified:
            reads, writes = op.regs_access()
            if any(_family(op.reg_name(r)) in ("rdi", "rsi") for r in (*reads, *writes)):
                return None
            # Deleting a later successful CMP also removes its equality flags.
            if len(verified) >= 2 and _reads_flags(op):
                return None
        stack_offset = _track_address(op, offsets, stack_offset, sp_field)
        _written_registers(op, zero_extended)
        index += 1
    return verified if len(verified) == len(loads) else None


def _end_address(base, delta):
    """LEA ESI,[base+disp8]. A 32-bit destination retains ARM address wrap."""
    reg = _HOST_REGS.index(base)
    low = reg % 8
    rex = b"\x41" if reg >= 8 else b""
    sib = b"\x24" if low == 4 else b""
    return rex + bytes((0x8d, 0x70 | low)) + sib + bytes((delta,))


def emit_grouped_loads(unit, tail, binding, last, limit, reasons, *, live_thumb=False, new_tb=None):
    paths = _load_paths(unit, tail, binding, last, stack_return=True, multiple=True)
    windows = _group_windows(unit, tail, binding, paths) if paths else None
    if not windows:
        reasons["unproved_stack_load_group"] += 1
        return None
    wrapper = binding.lookup.wrappers.get((unit.key.flags, unit.key.cs_base & ~THUMB_BIT, True))
    if live_thumb and wrapper is None:
        reasons["missing_live_thumb_wrapper"] += 1
        return None
    old = ScRecord.from_bytes(unit.record)
    if old.jmp_insn_offset != (NO_JUMP, NO_JUMP) or old.jmp_reset_offset != (NO_JUMP, NO_JUMP):
        reasons["occupied_jump_slot"] += 1
        return None
    moved = relocate_unit(unit, old.tb_offset if new_tb is None else new_tb)
    rec = ScRecord.from_bytes(moved.record)
    code = bytearray(moved.body[:rec.tc_size])
    first = windows[0]
    cold = len(code)
    start = first[0].address
    shift, cold_end = append_cold_suffix(code, tail, paths, start)

    # Keep the primary slot index computed from the first address. A combined
    # hit on the last aligned word implies the whole run is in the same page:
    # an adjacent (including wrapped) page maps to a different primary slot.
    tag_address = first[4]
    at = tag_address.address
    base = _family(tag_address.reg_name(tag_address.operands[1].reg))
    hot = bytearray(_end_address(base, 4 * (len(windows) - 1)))
    hot.extend(code[first[5].address:first[7].address])
    hot.extend(b"\x0f\x85" + pack("<i", cold - (at + len(hot) + 6)))
    cursor = first[8].address  # keep the first TLB addend and each scalar data load
    for later in windows[1:]:
        hot.extend(code[cursor:later[0].address])
        cursor = later[-1].address
    hot.extend(code[cursor:tail.off])
    hot_lookup = at + len(hot)
    hot.extend(lookup_call(tail, hot_lookup))
    if len(hot) > tail.end - at:
        reasons["slot_or_space_unavailable"] += 1
        return None
    code[at:tail.end] = hot + b"\xcc" * (tail.end - at - len(hot))
    if live_thumb:
        bind_live_lookup(code, binding.source.header.code_address + rec.tc_offset, hot_lookup, wrapper[0])
    return finish_return(unit, rec, last, tail, paths, start, shift, cold_end, code, limit, reasons, multiple=True)


def group_stack_loads(link, binding):
    return _chain_public(link, binding.memory, partial(emit_grouped_loads, live_thumb=binding.live_thumb),
                         slot_attr="grouped_stack_load_sites", with_memory=True, kind="multi_ram_return")
