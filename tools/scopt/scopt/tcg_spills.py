"""Prove scalar spills to the reviewed x86-64 TCG temporary frame."""
from dataclasses import dataclass, field

from capstone import CS_AC_READ, CS_AC_WRITE
from capstone import x86 as X

from .analysis.hostops import reg_family

# i386/tcg-target.c.inc sets the frame to [TCG_STATIC_CALL_ARGS_SIZE,
# TCG_STATIC_CALL_ARGS_SIZE + CPU_TEMP_BUF_NLONGS * sizeof(tcg_target_long)).
# The matching generated prologue is checked before any caller is admitted.
_FRAME_START = 128
_FRAME_END = _FRAME_START + 1024
_POINTER_REGISTERS = {"rsp", "esp", "sp", "spl"}
_DATA_REGISTERS = {"rax", "rbx", "rcx", "rdx", "rsi", "rdi", "r8", "r9",
                   "r10", "r11", "r12", "r13", "r14", "r15"}


@dataclass
class SpillFrame:
    """Track definite writes on the ordinary path shared by a TB's returning helpers."""
    writes: dict[int, int] = field(default_factory=dict)
    reads: set[int] = field(default_factory=set)

    def classify(self, op) -> bool | None:
        """Return None for unrelated instructions and False for any unknown use of RSP."""
        inputs, outputs = op.regs_access()
        if not any(op.reg_name(reg) in _POINTER_REGISTERS for reg in (*inputs, *outputs)):
            return None
        if (op.mnemonic != "mov" or op.addr_size != 8 or any(op.prefix)
                or X.X86_REG_RSP in outputs or len(op.operands) != 2):
            return False
        dest, source = op.operands
        write = dest.type == X.X86_OP_MEM
        memory, register = (dest, source) if write else (source, dest)
        if memory.type != X.X86_OP_MEM or register.type != X.X86_OP_REG:
            return False
        family = reg_family(op.reg_name(register.reg))
        if (not family or family[0] not in _DATA_REGISTERS
                or memory.mem.base != X.X86_REG_RSP or memory.mem.index or memory.mem.segment):
            return False
        offset, size = memory.mem.disp, memory.size
        if (size not in (4, 8) or register.size != size or offset % size
                or not _FRAME_START <= offset <= _FRAME_END - size):
            return False
        if not write:
            if (memory.access != CS_AC_READ or register.access != CS_AC_WRITE
                    or self.writes.get(offset) != size):
                return False
            self.reads.add(offset)
            return True
        if memory.access != CS_AC_WRITE or register.access != CS_AC_READ:
            return False
        for start, width in self.writes.items():
            if start < offset + size and offset < start + width and (start, width) != (offset, size):
                return False
        self.writes[offset] = size
        return True

    def paired(self) -> bool:
        return bool(self.reads) and self.reads == self.writes.keys()
