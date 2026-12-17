"""Find adjacent captured software TLB probes that compute the same slot index."""

from dataclasses import dataclass

from capstone import x86 as X
from hostsym.engine import block_insns

from .address_values import zero_extended_inputs
from .hcfg import build_hcfg
from .hlive import build_hlive
from .hostops import OpKind


@dataclass(frozen=True)
class SlotIndex:
    ordinal: int
    start: int
    end: int
    guest: str
    shift: int
    mmu: int
    mask: int
    table: int
    read: bool
    slow_start: int
    slow_end: int
    resume: int


@dataclass(frozen=True)
class SlotPair:
    first: SlotIndex
    second: SlotIndex
    saved: tuple[str, ...]
    volatile: tuple[str, ...]


def _reg(ins, op):
    return ins.reg_name(op.reg) if op.type == X.X86_OP_REG else None


def _field(ins, op, field, width):
    return (field.size >= width and op.type == X.X86_OP_MEM and op.size == width
            and ins.addr_size == 8 and ins.reg_name(op.mem.base) == 'rbp'
            and not op.mem.index and not op.mem.segment and op.mem.disp == field.off)


def slot_index(program, block, layout):
    """Bind the actual SHR/AND/ADD operands to this access's captured MMU descriptor."""
    fast = block_insns(program, block.fast_start, block.raddr)
    if not fast:
        return None
    mmu = block.oi & 15
    names = [f'neg.tlb.f[{mmu}].{field}' for field in ('mask', 'table')]
    if not all(layout.has_field(n) for n in names):
        return None
    mask, table = (layout.field(n) for n in names)
    found = []
    for mov, shift, index, add in zip(fast, fast[1:], fast[2:], fast[3:]):
        seq = (mov, shift, index, add)
        if ([ci.mnemonic for ci in seq] != ['mov', 'shr', 'and', 'add']
                or any(any(ci.prefix) or len(ci.operands) != 2 for ci in seq)
                or [_reg(ci, ci.operands[0]) for ci in seq] != ['rdi', 'rdi', 'edi', 'rdi']):
            continue
        guest = _reg(mov, mov.operands[1])
        imm = shift.operands[1]
        if (not guest or mov.operands[1].size != 8 or imm.type != X.X86_OP_IMM
                or not 0 < imm.imm < 64 or not _field(index, index.operands[1], mask, 4)
                or not _field(add, add.operands[1], table, 8)):
            continue
        found.append(SlotIndex(block.k, mov.address - program.base, add.address + add.size - program.base,
                               guest, imm.imm, mmu, mask.off, table.off, block.is_ld,
                               block.slow_start, block.slow_end, block.raddr))
    return found[0] if len(found) == 1 else None


def _corridor(host, cfg, first, second, indices, roots):
    """Accept a straight hit path and exactly one returning slow branch.

    No foreign entry may bypass the producer. Calls in the slow block may
    clobber volatile scratch because a returning miss cancels the saved slot.
    """
    start, end = indices[first.start], indices[second.start]
    if (first.slow_start not in indices or first.resume not in indices
            or not first.end <= first.resume <= second.start):
        return None
    slow = {i for i, op in enumerate(host.ops) if first.slow_start <= op.off < first.slow_end}
    hit = set(range(start, end))
    consumer = {i for i, op in enumerate(host.ops) if second.start <= op.off < second.end}
    if not hit or not slow or roots & (slow | (hit - {start}) | consumer):
        return None
    if any(cfg.predecessors(i, atomic=False) != (i - 1,) for i in consumer - {end}):
        return None
    nodes = hit | slow
    jccs = returns = calls = 0
    last_slow = max(slow)
    for i in nodes:
        op = host.ops[i]
        succ = cfg.successors(i, atomic=False)
        if i != start and any(p not in nodes for p in cfg.predecessors(i, atomic=False)):
            return None
        if i in slow and op.kind == OpKind.CALL:
            calls += 1
        elif op.kind == OpKind.CALL:
            return None
        if (i in hit and op.kind == OpKind.JCC
                and set(succ) == {i + 1, indices[first.slow_start]}):
            jccs += 1
        elif i == last_slow and op.kind == OpKind.JMP and succ == (indices[first.resume],):
            returns += 1
        elif succ != (i + 1,) or (i in slow and i + 1 not in slow):
            return None
    if ((jccs, returns, calls) != (1, 1, 1)
            or any(p not in nodes for p in cfg.predecessors(end, atomic=False))):
        return None
    return hit, slow


def slot_pairs(unit, host, program, layout, *, entries=()):
    """Report source-level opportunities; final placement needs a separate check.

    Entries are byte offsets in the unit. saved/volatile enumerate available
    scratch families for a guarded lowering, including liveness on exit.
    """
    if not host.ok or not unit.ldst or unit.meta_status != 'ok':
        return ()
    cfg = build_hcfg(host)
    if not cfg.ok:
        return ()
    blocks = sorted(program.ldst.values(), key=lambda b: b.fast_start)
    windows = [slot_index(program, b, layout) for b in blocks]
    reads = {w.start: w.guest for w in windows if w}
    if len(reads) < 2:
        return ()
    indices = {op.off: i for i, op in enumerate(host.ops)}
    entries = set(entries)
    if entries - indices.keys() or reads.keys() - indices.keys():
        return ()
    keys = zero_extended_inputs(unit.code, host.ops, cfg, reads, entries=entries)
    live = build_hlive(host, cfg)
    roots = {indices[off] for off in entries}
    result = []
    for a, b in zip(windows, windows[1:]):
        if (not a or not b or a.start not in keys or keys[a.start] != keys.get(b.start)
                or (a.mmu, a.shift, a.mask, a.table) != (b.mmu, b.shift, b.mask, b.table)):
            continue
        corridor = _corridor(host, cfg, a, b, indices, roots)
        if corridor is None:
            continue
        # A successful geometry guard changes arithmetic flags left by ADD.
        # The tag construction must define them before any consumer reads them.
        if b.end not in indices or live.live_in[indices[b.end]] & {'CF', 'PF', 'AF', 'ZF', 'SF', 'OF'}:
            continue
        hit, slow = corridor
        used = set(live.live_in[indices[a.start]]) | live.live_in[indices[b.start]]
        for i in hit | slow:
            op = host.ops[i]
            used.update(op.regs_read | op.regs_written | op.regs_partial)
        saved = tuple(sorted({'rbx', 'r12', 'r13', 'r14', 'r15'} - used))
        volatile = tuple(sorted({'r10', 'r11'} - used))
        result.append(SlotPair(a, b, saved, volatile))
    return tuple(result)
