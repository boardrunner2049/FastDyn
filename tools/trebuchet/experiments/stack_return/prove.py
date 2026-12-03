"""Check ordinary Thumb function returns offline using Capstone and Z3.

Start at a Thumb function symbol with clear IT state, a word-aligned stack and
an ordinary call continuation. The model assumes a successful execution on
immutable instruction bytes and ordinary, little-endian memory without address
aliases or asynchronous changes. It proves that the
loaded return word equals entry LR and that SP is restored. It does not model
the machine memory map, interrupt frame changes, native TB link revocation,
or FastDyn callbacks. The optional Cortex-M4F model includes lazy FP stacking.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from functools import lru_cache
import json
from pathlib import Path
import re
import time

import capstone
from capstone.arm import ARM_OP_IMM, ARM_OP_MEM, ARM_OP_REG
from elftools.elf.elffile import ELFFile
import z3


class Incomplete(Exception):
    """The input or an execution path exceeds the supported model."""


class Guest:
    def __init__(self, filename: Path, *, retained_symbols: Path | None = None):
        with Path(filename).open('rb') as stream:
            elf = ELFFile(stream)
            if elf.header['e_machine'] != 'EM_ARM' or not elf.little_endian:
                raise ValueError('expected a little-endian ARM ELF')
            self.segments = [(s['p_vaddr'], s.data()) for s in elf.iter_segments()
                             if s['p_type'] == 'PT_LOAD' and s['p_flags'] & 1]
            symbols = elf.get_section_by_name('.symtab')
            if symbols is None and retained_symbols is None:
                raise ValueError('expected an ELF with function symbols')
            self.functions = {}
            self.symbol_extents = {}
            self.mapping = {}
            code_sections = {i: (s['sh_addr'], s['sh_addr'] + s['sh_size']) for i, s in enumerate(elf.iter_sections())
                             if s['sh_type'] == 'SHT_PROGBITS' and s['sh_flags'] & 6 == 6 and s['sh_size']}
            self.code_sections = list(code_sections.values())
            for sym in symbols.iter_symbols() if symbols is not None else ():
                if (sym['st_shndx'] in code_sections and sym['st_info']['type'] == 'STT_NOTYPE'
                        and re.fullmatch(r'\$[tad](?:\..*)?', sym.name)):
                    self.mapping.setdefault(sym['st_value'], set()).add(sym.name[1])
                if sym['st_info']['type'] != 'STT_FUNC' or not sym['st_size'] or sym['st_shndx'] == 'SHN_UNDEF':
                    continue
                start = sym['st_value'] & ~1
                end = start + sym['st_size']
                self.symbol_extents[start] = max(self.symbol_extents.get(start, end), end)
                if not sym['st_value'] & 1:
                    continue
                self.functions[start] = min(self.functions.get(start, end), end)
            if self.mapping:
                for start, _ in self.code_sections:
                    self.mapping.setdefault(start, set())
        self.retained = {}
        self.retained_markers = []
        self.retained_modes = {}
        if retained_symbols is not None:
            self._recover_retained(Guest(retained_symbols))
        self.retained_starts = sorted(self.retained)
        self.decoder = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
        self.decoder.detail = True

    def _body_bytes(self, start, end):
        if not any(a <= start < end <= b for a, b in self.code_sections):
            return None
        spans = [data[start - base:end - base] for base, data in self.segments
                 if base <= start < end <= base + len(data)]
        return spans[0] if len(spans) == 1 else None

    def _recover_retained(self, reference):
        # Candidate extents come from the reference. Instructions and call targets
        # always come from the final image. Neither ELF may give the range another owner.
        def index(extents):
            starts = sorted(extents)
            ends = []
            for start in starts:
                ends.append(max(extents[start], ends[-1] if ends else 0))
            return starts, ends

        occupied, occupied_ends = index(self.symbol_extents)
        original, original_ends = index(reference.symbol_extents)
        for i, start in enumerate(original):
            end = reference.functions.get(start)
            if (end is None or end != reference.symbol_extents[start]
                    or (i and original_ends[i - 1] > start)
                    or (i + 1 < len(original) and original[i + 1] < end)):
                continue
            j = bisect_left(occupied, end)
            if j and occupied_ends[j - 1] > start:
                continue
            body = reference._body_bytes(start, end)
            if body is not None and body == self._body_bytes(start, end):
                self.retained[start] = end
        self.functions.update(self.retained)
        self.retained_markers = sorted(reference.mapping)
        self.retained_modes = reference.mapping

    def retained_entry_at(self, pc):
        pos = bisect_right(self.retained_starts, pc)
        if pos:
            start = self.retained_starts[pos - 1]
            if pc < self.retained[start]:
                return start
        return None

    @lru_cache(maxsize=8192)
    def instruction(self, pc):
        for base, data in self.segments:
            offset = pc - base
            if 0 <= offset < len(data):
                insn = next(self.decoder.disasm(data[offset:offset + 4], pc, count=1), None)
                if insn:
                    if self.retained_entry_at(pc) is not None and self.retained_markers:
                        pos = bisect_right(self.retained_markers, pc)
                        if (not pos or self.retained_modes[self.retained_markers[pos - 1]] != {'t'}
                                or (pos < len(self.retained_markers) and self.retained_markers[pos] < pc + insn.size)):
                            raise Incomplete('recovered instruction outside a Thumb mapping')
                    return insn
        raise Incomplete('undecoded instruction')


CONDITIONAL_BRANCHES = set('beq bne bcs bhs bcc blo bmi bpl bvs bvc bhi bls bge blt bgt ble cbz cbnz'.split())
INTEGER_ALU = set("""
    mov movs movw movt mvn mvns add adds sub subs adc adcs sbc sbcs umull smull mul muls
    and ands eor eors orr orrs bic bics lsl lsls lsr lsrs asr asrs ror rors cmp cmn tst
    teq sxth sxtb uxth uxtb ubfx sbfx clz rev rev16 rsb rsbs nop
""".split())
LOADS = {'ldr', 'ldrb', 'ldrh', 'ldrsh', 'ldrsb', 'ldm'}
SCALAR_FP_OPS = set("""
    vabs vadd vcmp vcmpe vcvt vcvtr vdiv vfma vfms vfnma vfnms vmla vmls
    vmov vmul vneg vnmla vnmls vnmul vsqrt vsub
""".split())


@dataclass(frozen=True)
class Frame:
    entry: int
    continuation: int | None
    sp: int


@dataclass(frozen=True)
class State:
    pc: int
    sp: int
    lr: z3.BitVecRef
    memory: z3.ArrayRef
    frames: tuple[Frame, ...]
    may_lazy_save: bool = True
    it_remaining: int = 0
    history: frozenset = frozenset()


def arbitrary_word(bits=32):
    return z3.FreshConst(z3.BitVecSort(bits), prefix='value')


def write_memory(memory, offset, value, width):
    for i in range(width):
        byte = z3.Extract(8 * i + 7, 8 * i, value)
        memory = z3.Store(memory, z3.BitVecVal(offset + i, 32), byte)
    return memory


def read_word(memory, offset):
    return z3.Concat(*[z3.Select(memory, z3.BitVecVal(offset + i, 32)) for i in (3, 2, 1, 0)])


def register(insn, operand):
    return insn.reg_name(operand.reg) if operand.type == ARM_OP_REG else None


def replace_written_registers(insn, state):
    written = {insn.reg_name(r) for r in insn.regs_access()[1]}
    if written & {'pc', 'sp'}:
        raise Incomplete('unmodeled PC or stack write')
    if 'lr' in written:
        return replace(state, lr=arbitrary_word())
    return state


class ReturnProof:
    def __init__(self, guest, entry, budget, max_depth, seconds, m4_fp):
        self.guest = guest
        self.budget = budget
        self.max_depth = max_depth
        self.m4_fp = m4_fp
        self.deadline = time.monotonic() + seconds
        self.initial_lr = z3.BitVec('entry_lr', 32)
        self.solver = z3.Solver()
        self.solver.set(timeout=2000)
        self.solver.add((self.initial_lr & 1) == 1)
        # Offsets into this array are relative to the arbitrary entry SP modulo 2^32.
        memory = z3.Array('entry_stack', z3.BitVecSort(32), z3.BitVecSort(8))
        self.pending = [State(entry, 0, self.initial_lr, memory, (Frame(entry, None, 0),),
                              may_lazy_save=m4_fp != 'clear-entry')]
        self.processed = 0
        self.depth = 0
        self.instructions = set()
        self.calls = set()
        self.root_returns = set()
        self.paths = 0

    def check_return(self, state, word, pc):
        frame = state.frames[-1]
        if state.sp != frame.sp:
            raise Incomplete('stack depth differs on return')
        target = self.initial_lr if frame.continuation is None else z3.BitVecVal(frame.continuation | 1, 32)
        self.solver.push()
        self.solver.add(word != target)
        result = self.solver.check()
        self.solver.pop()
        if result != z3.unsat:
            raise Incomplete('cannot establish equality of the return word')
        if frame.continuation is None:
            self.paths += 1
            self.root_returns.add(pc)
        else:
            self.pending.append(replace(state, pc=frame.continuation, frames=state.frames[:-1]))

    def stack_list(self, insn, state, mnemonic):
        names = [register(insn, op) for op in insn.operands]
        push = mnemonic == 'push'
        valid = {'r' + str(i) for i in range(13)} | {'ip', 'sl', 'fp', 'sb', 'lr', 'pc'}
        if not names or any(n not in valid for n in names) or (push and 'pc' in names):
            raise Incomplete('unsupported core register list')
        width = 4
        size = width * len(names)
        base = state.sp - size if push else state.sp
        memory, lr, target = state.memory, state.lr, None
        for i, name in enumerate(names):
            offset = base + width * i
            if push:
                value = lr if name == 'lr' else arbitrary_word(width * 8)
                memory = write_memory(memory, offset, value, width)
            elif name == 'lr':
                lr = read_word(memory, offset)
            elif name == 'pc':
                target = read_word(memory, offset)
        next_sp = base if push else base + size
        return replace(state, sp=next_sp, lr=lr, memory=memory), target

    def scalar_fp(self, insn, state):
        if self.m4_fp is None:
            raise Incomplete('VFP context may write memory')
        # An unknown FPCAR can alias any live stack word. Havoc also covers
        # successful FP preservation that leaves some words untouched. On normal
        # completion QEMU clears LSPACT. A skipped IT instruction keeps the old state.
        if state.may_lazy_save:
            state = replace(state, memory=z3.FreshConst(state.memory.sort()), may_lazy_save=False)
        m, ops = insn.mnemonic.split('.')[0], insn.operands
        names = [register(insn, op) for op in ops]

        def fp_width(name):
            if name and re.fullmatch(r's(?:[12]?\d|3[01])', name):
                return 4
            if name and re.fullmatch(r'd(?:\d|1[0-5])', name):
                return 8
            raise Incomplete('unknown scalar FP register')

        if m in ('vpush', 'vpop'):
            widths = [fp_width(name) for name in names]
            if not names or len(set(widths)) != 1 or len(set(names)) != len(names):
                raise Incomplete('unsupported VFP stack register list')
            size = sum(widths)
            if m == 'vpop':
                return replace(state, sp=state.sp + size)
            offset = state.sp - size
            value = arbitrary_word(size * 8)
            return replace(state, sp=offset, memory=write_memory(state.memory, offset, value, size))
        if m in ('vldr', 'vstr'):
            if len(ops) != 2 or ops[1].type != ARM_OP_MEM or insn.writeback:
                raise Incomplete('unsupported VFP memory addressing')
            width = fp_width(names[0])
            if m == 'vldr':
                return state
            mem = ops[1].mem
            if insn.reg_name(mem.base) != 'sp' or mem.index:
                return replace(state, memory=z3.FreshConst(state.memory.sort()))
            memory = write_memory(state.memory, state.sp + mem.disp, arbitrary_word(width * 8), width)
            return replace(state, memory=memory)
        if m == 'vmrs' and insn.op_str == 'apsr_nzcv, fpscr':
            return state
        if (m not in SCALAR_FP_OPS or any(op.type == ARM_OP_MEM for op in ops)
                or any(name in {'lr', 'sp', 'pc'} for name in names)):
            raise Incomplete('unsupported scalar FP instruction ' + insn.mnemonic)
        return replace_written_registers(insn, state)

    def step(self, incoming):
        pc, frame = incoming.pc, incoming.frames[-1]
        self.processed += 1
        self.depth = max(self.depth, len(incoming.frames))
        if self.processed > self.budget or time.monotonic() > self.deadline:
            raise Incomplete('analysis budget')
        key = (pc, incoming.frames, incoming.it_remaining)
        if key in incoming.history:
            raise Incomplete('loop in function')
        if not frame.entry <= pc < self.guest.functions[frame.entry] or pc & 1:
            raise Incomplete('control leaves Thumb function')
        g = self.guest.instruction(pc)
        self.instructions.add(pc)
        after = pc + g.size
        if after > self.guest.functions[frame.entry]:
            raise Incomplete('instruction crosses function boundary')
        state = replace(incoming, pc=after, history=incoming.history | {key},
                        it_remaining=max(incoming.it_remaining - 1, 0))
        m, ops = g.mnemonic.split('.')[0], g.operands
        if re.fullmatch(r'it[te]{0,3}', m):
            if incoming.it_remaining:
                raise Incomplete('nested IT block')
            self.pending.append(replace(state, it_remaining=len(m) - 1))
            return
        if incoming.it_remaining:
            # Either condition outcome is possible. This also covers flag changes between branches.
            writes = {g.reg_name(r) for r in g.regs_access()[1]}
            if state.it_remaining and (m in CONDITIONAL_BRANCHES | {'b', 'bl', 'bx'} or 'pc' in writes):
                raise Incomplete('control transfer before the last IT instruction')
            self.pending.append(state)
        target = None
        if m.startswith('v'):
            state = self.scalar_fp(g, state)
        elif m in ('push', 'pop'):
            state, target = self.stack_list(g, state, m)
        elif m in ('add', 'sub') and register(g, ops[0]) == 'sp':
            if (len(ops) not in (2, 3) or ops[-1].type != ARM_OP_IMM or ops[-1].imm % 4
                    or (len(ops) == 3 and register(g, ops[1]) != 'sp')):
                raise Incomplete('nonconstant or unaligned stack adjustment')
            delta = ops[-1].imm if m == 'add' else -ops[-1].imm
            state = replace(state, sp=state.sp + delta)
        elif m in ('str', 'strh', 'strb'):
            if (len(ops) != 2 or ops[1].type != ARM_OP_MEM or g.reg_name(ops[1].mem.base) != 'sp'
                    or ops[1].mem.index or g.writeback):
                raise Incomplete('store without a known stack offset')
            source = register(g, ops[0])
            width = {'str': 4, 'strh': 2, 'strb': 1}[m]
            value = state.lr if source == 'lr' else arbitrary_word(width * 8)
            memory = write_memory(state.memory, state.sp + ops[1].mem.disp, value, width)
            state = replace(state, memory=memory)
        elif m in LOADS:
            if m == 'ldr' and register(g, ops[0]) == 'pc':
                if not re.fullmatch(r'pc, \[sp\], #(?:0x)?4', g.op_str):
                    raise Incomplete('computed PC load')
                target = read_word(state.memory, state.sp)
                state = replace(state, sp=state.sp + 4)
            else:
                if g.writeback:
                    raise Incomplete('load with address writeback')
                state = replace_written_registers(g, state)
        elif m == 'bl':
            if len(ops) != 1 or ops[0].type != ARM_OP_IMM:
                raise Incomplete('indirect call')
            dest = ops[0].imm & 0xffffffff
            if dest not in self.guest.functions:
                raise Incomplete('callee without a Thumb entry symbol')
            if len(state.frames) >= self.max_depth or any(f.entry == dest for f in state.frames):
                raise Incomplete('call depth or recursion')
            self.calls.add((pc, dest))
            state = replace(state, pc=dest, lr=z3.BitVecVal(after | 1, 32),
                            frames=state.frames + (Frame(dest, after, state.sp),))
        elif m == 'bx' and g.op_str == 'lr':
            target = state.lr
        elif m == 'b' or m in CONDITIONAL_BRANCHES:
            if not ops or ops[-1].type != ARM_OP_IMM:
                raise Incomplete('unresolved branch')
            if m != 'b':
                self.pending.append(state)
            state = replace(state, pc=ops[-1].imm & 0xffffffff)
        elif m in INTEGER_ALU:
            if any(o.type == ARM_OP_MEM for o in ops):
                raise Incomplete('unmodeled memory operand')
            state = replace_written_registers(g, state)
        else:
            raise Incomplete('unsupported instruction ' + g.mnemonic)
        if target is None:
            self.pending.append(state)
        else:
            self.check_return(state, target, pc)

    def check(self):
        while self.pending:
            state = self.pending.pop()
            try:
                self.step(state)
            except Incomplete as exc:
                return {'status': 'incomplete', 'reason': str(exc), 'pc': hex(state.pc),
                        'processed_states': self.processed}
        return {'status': 'proved', 'root_return_pcs': [hex(p) for p in sorted(self.root_returns)],
                'normal_return_paths': self.paths, 'instructions': len(self.instructions),
                'processed_states': self.processed, 'depth': self.depth,
                'direct_calls': [[hex(a), hex(b)] for a, b in sorted(self.calls)]}


def run(guest, entry, *, budget=8192, max_depth=8, seconds=3.0, m4_fp=None):
    if entry not in guest.functions:
        return {'status': 'incomplete', 'reason': 'missing Thumb entry symbol'}
    if m4_fp not in (None, 'unknown-entry', 'clear-entry'):
        raise ValueError('invalid Cortex-M4F lazy FP state')
    result = ReturnProof(guest, entry, budget, max_depth, seconds, m4_fp).check()
    if m4_fp:
        result['m4_fp'] = m4_fp
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('elf', type=Path)
    parser.add_argument('entry', nargs='+', type=lambda x: int(x, 0), help='Thumb function start, with low bit cleared')
    parser.add_argument('--retained-symbols', type=Path,
                        help='recover same-address Thumb function bounds from byte-identical input ELF bodies')
    parser.add_argument('--m4-fp', choices=('unknown-entry', 'clear-entry'),
                        help='model Cortex-M4F scalar FP with unknown or explicitly clear LSPACT at entry')
    args = parser.parse_args()
    guest = Guest(args.elf, retained_symbols=args.retained_symbols)
    print(json.dumps({hex(e): run(guest, e, m4_fp=args.m4_fp) for e in args.entry}, indent=2))


if __name__ == '__main__':
    main()
