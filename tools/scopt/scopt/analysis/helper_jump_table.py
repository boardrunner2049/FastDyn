"""Read GCC-style x86-64 signed-offset dispatch tables from a bound helper ELF."""

from dataclasses import asdict, dataclass
from functools import lru_cache
import os
import struct

import capstone
from capstone import x86 as X
from elftools.common.exceptions import ELFError
from elftools.elf.elffile import ELFFile

from ..decode.x86 import decoder


@dataclass(frozen=True, slots=True)
class HelperJumpTable:
    """All addresses are ELF virtual addresses in the original QEMU image."""

    guard: int
    branch: int
    start: int
    load: int
    jump: int
    table: int
    index_reg: str
    targets: tuple[int, ...]

    def to_json(self):
        return {**asdict(self), "targets": list(self.targets)}

    @classmethod
    def from_json(cls, row):
        fields = ("guard", "branch", "start", "load", "jump", "table")
        if (not isinstance(row, dict) or row.keys() != {*fields, "index_reg", "targets"}
                or not isinstance(row["targets"], list) or not row["targets"]
                or any(type(v) is not int or not 0 <= v < 1 << 64
                       for v in (*(row[field] for field in fields), *row["targets"]))
                or not row["guard"] < row["branch"] < row["start"] < row["load"] < row["jump"]
                or row["index_reg"] not in ("rax", "rbx", "rcx", "rdx", "rsi", "rdi", "rbp",
                                            *(f"r{i}" for i in range(8, 16)))):
            raise ValueError("invalid helper jump table")
        return cls(*(row[field] for field in fields), row["index_reg"], tuple(row["targets"]))


def _match(insns, j):
    """CMP/JA; LEA base; [MOV index32, checked32]; MOVSXD; ADD; JMP reg."""
    from .hostops import reg_family

    jump = insns[j]
    if j < 5 or jump.id != X.X86_INS_JMP or len(jump.operands) != 1:
        return None
    dest = jump.operands[0]
    if dest.type != X.X86_OP_REG or dest.size != 8:
        return None
    load, add = insns[j - 2:j]
    if (load.id != X.X86_INS_MOVSXD or add.id != X.X86_INS_ADD
            or len(load.operands) != 2 or len(add.operands) != 2):
        return None
    result, entry = load.operands
    a, b = add.operands
    if (result.type != X.X86_OP_REG or result.size != 8 or result.reg != dest.reg
            or entry.type != X.X86_OP_MEM or entry.size != 4
            or entry.mem.scale != 4 or entry.mem.disp or entry.mem.segment
            or not entry.mem.index or not entry.mem.base or load.addr_size != 8
            or a.type != X.X86_OP_REG or a.reg != dest.reg or b.type != X.X86_OP_REG
            or b.reg != entry.mem.base or b.reg == dest.reg):
        return None
    pos = j - 3
    index = load.reg_name(entry.mem.index)
    checked = index
    copy = insns[pos]
    if copy.id == X.X86_INS_MOV:
        if pos < 3 or len(copy.operands) != 2:
            return None
        dst, src = copy.operands
        if dst.type != X.X86_OP_REG or src.type != X.X86_OP_REG or dst.size != 4 or src.size != 4:
            return None
        dst_family = reg_family(copy.reg_name(dst.reg))
        src_family = reg_family(copy.reg_name(src.reg))
        if not dst_family or dst_family[0] != index or not src_family:
            return None
        checked = src_family[0]
        pos -= 1
    guard, branch, lea = insns[pos - 2:pos + 1]
    if (guard.id != X.X86_INS_CMP or branch.id != X.X86_INS_JA
            or len(branch.operands) != 1 or branch.operands[0].type != X.X86_OP_IMM
            or len(guard.operands) != 2 or lea.id != X.X86_INS_LEA or len(lea.operands) != 2):
        return None
    reg, limit = guard.operands
    base, address = lea.operands
    if (reg.type != X.X86_OP_REG or reg.size not in (4, 8)
            or reg_family(guard.reg_name(reg.reg)) != (checked, reg.size)
            or limit.type != X.X86_OP_IMM or limit.imm < 0
            or base.type != X.X86_OP_REG or base.size != 8 or base.reg != entry.mem.base
            or lea.reg_name(base.reg) in (index, checked)
            or address.type != X.X86_OP_MEM or address.mem.base != X.X86_REG_RIP
            or address.mem.index or address.mem.segment or lea.addr_size != 8):
        return None
    table = lea.address + lea.size + address.mem.disp
    return guard, branch, lea, load, jump, table, index, limit.imm + 1


def _read_tables(code, address, read_words):
    insns = tuple(decoder().disasm(code, address))
    if not insns or insns[-1].address + insns[-1].size != address + len(code):
        return ()
    boundaries = {i.address for i in insns}
    destinations = {op.imm for i in insns if i.group(capstone.CS_GRP_BRANCH_RELATIVE)
                    for op in i.operands if op.type == X.X86_OP_IMM}
    tables = []
    for j in range(len(insns)):
        match = _match(insns, j)
        if match is None:
            continue
        guard, branch, lea, load, jump, table, index, count = match
        if branch.operands[0].imm not in boundaries:
            continue
        raw = read_words(table, count * 4)
        if raw is None or len(raw) != count * 4:
            continue
        targets = tuple(table + delta for delta, in struct.iter_unpack("<i", raw))
        if not all(target in boundaries for target in targets):
            continue
        destinations.update(targets)
        tables.append(HelperJumpTable(guard.address, branch.address, lea.address, load.address,
                                      jump.address, table, index, targets))
    # An edge entering after CMP might bypass the guard, base setup, or load.
    return tuple(t for t in tables if not any(t.guard < d <= t.jump for d in destinations))


def matches_helper_instructions(code, address, tables):
    """Recheck serialized descriptors against the original instruction sequence."""
    words = {}
    for table in tables:
        offsets = [target - table.table for target in table.targets]
        if any(not -(1 << 31) <= offset < (1 << 31) for offset in offsets):
            return False
        raw = b"".join(struct.pack("<i", offset) for offset in offsets)
        key = table.table, len(raw)
        if words.setdefault(key, raw) != raw:
            return False
    return _read_tables(code, address, lambda va, size: words.get((va, size))) == tables


def _segment_slice(segments, va, length, flags):
    end = va + length
    spans = [s for s in segments if va < s["p_vaddr"] + s["p_memsz"] and s["p_vaddr"] < end]
    if len(spans) != 1:
        return None
    s, = spans
    if s["p_flags"] != flags or va < s["p_vaddr"] or end > s["p_vaddr"] + s["p_filesz"]:
        return None
    off = s["p_offset"] + va - s["p_vaddr"]
    if any(t["p_flags"] & 2 and off < t["p_offset"] + t["p_filesz"]
           and t["p_offset"] < off + length for t in segments):
        return None
    return off


@lru_cache(maxsize=256)
def _from_file(path, file_key, address, code):
    with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        if (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) != file_key:
            return ()
        elf = ELFFile(f)
        if (elf.elfclass != 64 or not elf.little_endian or elf["e_machine"] != "EM_X86_64"
                or elf["e_type"] not in ("ET_EXEC", "ET_DYN")):
            return ()
        segments = []
        for seg in elf.iter_segments():
            if seg["p_type"] == "PT_LOAD":
                segments.append(seg.header)
            elif seg["p_type"] == "PT_DYNAMIC":
                if any(tag.entry.d_tag == "DT_TEXTREL"
                       or tag.entry.d_tag == "DT_FLAGS" and tag.entry.d_val & 4
                       for tag in seg.iter_tags()):
                    return ()
        def read(va, size, flags):
            off = _segment_slice(segments, va, size, flags)
            if off is None or off + size > st.st_size:
                return None
            f.seek(off)
            return f.read(size)

        if read(address, len(code), 5) != code:
            return ()
        return _read_tables(code, address, lambda va, size: read(va, size, 4))


def read_helper_tables(callee) -> tuple[HelperJumpTable, ...]:
    """Read immutable signed table entries from the selected source image.

    The native resolver supplies the path, source bytes and ELF address. Match
    the root's bytes before interpreting its RIP-relative reference. Reject
    writable segments, relocated read-only mappings, and non-code destinations.
    """
    try:
        st = os.stat(callee.path)
        return _from_file(callee.path, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns),
                          callee.elf_address, callee.code)
    except (OSError, ELFError):
        return ()
