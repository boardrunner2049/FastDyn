"""Conservative entry-reachable Thumb control flow using shared decoder facts."""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class FlowEdge:
    source: int
    target: int | None
    kind: str
    unresolved: bool = False
    reason: str | None = None


@dataclass(frozen=True)
class BasicBlock:
    start: int
    end: int
    instructions: tuple[int, ...]


@dataclass(frozen=True)
class FunctionCFG:
    entry: int
    end: int
    instructions: tuple
    blocks: tuple[BasicBlock, ...]
    edges: tuple[FlowEdge, ...]
    predicated_instructions: tuple[int, ...]


_BRANCH = re.compile(r'b(?:eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)?$')
_CALL = re.compile(r'blx?(?:eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)?$')


def build_function_cfg(decoder, start: int, size: int, *, max_instructions: int = 100000) -> FunctionCFG:
    """Follow both conditional successors; leave computed targets unresolved.

    This is syntactic reachability, not a proof of path feasibility. Calls retain
    a possible returning continuation; callees are not decoded into this graph.
    External branches are exits for the caller to classify (e.g. tail calls).
    No data bytes after an unconditional branch/return are linearly scanned.
    """
    if start & 1 or size <= 0 or max_instructions < 1:
        raise ValueError('CFG requires aligned entry, positive extent and budget')
    end = start + size
    pending = [start]
    decoded = {}
    edges = []
    predicated = set()
    attempted = set()

    def edge(pc, target, kind, *, unresolved=False, reason=None):
        edges.append(FlowEdge(pc, target, kind, unresolved, reason))
        if target is not None and start <= target < end and kind not in ('call', 'return') and not unresolved:
            pending.append(target)

    while pending:
        pc = pending.pop()
        if pc in attempted:
            continue
        attempted.add(pc)
        if len(decoded) >= max_instructions:
            edge(pc, None, 'unknown', unresolved=True, reason='instruction_budget')
            continue
        if pc & 1 or any(i.address < pc < i.address+i.size for i in decoded.values()):
            edge(pc, None, 'unknown', unresolved=True, reason='invalid_instruction_boundary')
            continue
        body = decoder.instructions(pc, min(4, end-pc))
        if not body or body[0].address != pc or body[0].mnemonic.startswith('.') or pc+body[0].size > end:
            edge(pc, None, 'unknown', unresolved=True, reason='undecodable_instruction')
            continue
        insn = body[0]
        if any(pc < other < pc+insn.size for other in decoded):
            edge(pc, None, 'unknown', unresolved=True, reason='overlapping_instruction')
            continue
        decoded[pc] = insn
        mnemonic = insn.mnemonic.split('.')[0]
        following = pc+insn.size
        if re.fullmatch(r'it[te]{0,3}', mnemonic):
            # Single-instruction decoding has no previous IT state. Track its
            # slot addresses explicitly, including a possible predicated exit.
            cursor = following
            for _ in range(len(mnemonic)-1):
                slot = decoder.instructions(cursor, min(4, max(0, end-cursor)))
                if not slot or slot[0].address != cursor or slot[0].mnemonic.startswith('.') or cursor+slot[0].size > end:
                    edge(pc, None, 'unknown', unresolved=True, reason='incomplete_it_sequence')
                    break
                predicated.add(cursor)
                cursor += slot[0].size
        fallthrough = True
        if _CALL.fullmatch(mnemonic):
            edge(pc, insn.direct_target, 'call', unresolved=insn.direct_target is None,
                 reason='indirect_call' if insn.direct_target is None else None)
        elif (insn.return_site and (not mnemonic.startswith('ldm') or insn.operands.split(',')[0].strip().rstrip('!') == 'sp')) or (mnemonic == 'mov' and insn.operands.replace(' ', '') == 'pc,lr'):
            edge(pc, None, 'return')
            fallthrough = pc in predicated or mnemonic not in ('bx', 'pop', 'ldm', 'ldmia', 'ldr', 'mov')
        elif _BRANCH.fullmatch(mnemonic) or mnemonic in ('cbz', 'cbnz'):
            target = insn.direct_target
            edge(pc, target, 'branch' if target is not None and start <= target < end else 'external_branch',
                 unresolved=target is None, reason='unknown_branch_target' if target is None else None)
            fallthrough = mnemonic != 'b' or pc in predicated
        elif mnemonic in ('bx', 'bxj', 'tbb', 'tbh') or 'pc' in insn.register_writes:
            edge(pc, None, 'unknown', unresolved=True, reason='computed_control_transfer')
            fallthrough = pc in predicated
        elif mnemonic in ('udf', 'bkpt', 'svc'):
            edge(pc, None, 'unknown', unresolved=True, reason='exception_or_trap')
            fallthrough = pc in predicated
        if fallthrough:
            edge(pc, following, 'fallthrough', unresolved=following >= end,
                 reason='range_fallthrough' if following >= end else None)

    # A branch into an IT body lacks the required predication context. Do not
    # silently classify that path as ordinary reachable straight-line code.
    for transfer in tuple(edges):
        if transfer.kind in ('branch', 'call') and transfer.target in predicated:
            edges.append(FlowEdge(transfer.source, None, 'unknown', True, 'entry_inside_it_sequence'))

    # Any edge into an undecodable/overlapping boundary remains visibly unresolved.
    invalid = {e.source for e in edges if e.kind == 'unknown' and e.source not in decoded}
    edges = [FlowEdge(e.source, e.target, e.kind, True, 'invalid_successor')
             if e.target in invalid and e.kind not in ('call', 'return') else e for e in edges]
    incoming = {pc: [] for pc in decoded}
    outgoing = {pc: [] for pc in decoded}
    for e in edges:
        if e.source in outgoing:
            outgoing[e.source].append(e)
        if e.target in incoming and e.kind not in ('call', 'return'):
            incoming[e.target].append(e)
    leaders = {start}
    for pc in decoded:
        predecessors = incoming[pc]
        if len(predecessors) != 1 or predecessors[0].kind != 'fallthrough' or len(outgoing.get(predecessors[0].source, ())) != 1:
            leaders.add(pc)
    blocks = []
    assigned = set()
    for pc in sorted(leaders | set(decoded)):
        if pc in assigned or pc not in decoded:
            continue
        chain = [pc]
        while True:
            successor = outgoing[chain[-1]]
            if len(successor) != 1 or successor[0].kind != 'fallthrough' or successor[0].unresolved:
                break
            target = successor[0].target
            if target not in decoded or target in leaders or target in assigned or target in chain:
                break
            chain.append(target)
        assigned.update(chain)
        blocks.append(BasicBlock(pc, chain[-1]+decoded[chain[-1]].size, tuple(chain)))
    return FunctionCFG(start, end, tuple(decoded[pc] for pc in sorted(decoded)), tuple(blocks),
                       tuple(edges), tuple(sorted(predicated)))
