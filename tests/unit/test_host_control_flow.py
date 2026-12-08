"""Reachability and unresolved exits in the shared Thumb CFG service."""
from fastdyn.host import DecodedInstruction, build_function_cfg


def insn(pc, mnemonic, target=None, *, operands='', writes=(), returned=False):
    return DecodedInstruction(pc, 2, mnemonic, operands, False, False, returned, target, (), writes)


class Decoder:
    def __init__(self, *instructions):
        self.instructions_by_pc = {i.address: i for i in instructions}

    def instructions(self, pc, size):
        return (self.instructions_by_pc[pc],) if pc in self.instructions_by_pc else ()


def test_unconditional_branch_skips_unreachable_call_and_retains_loop():
    cfg = build_function_cfg(Decoder(insn(0, 'b', 4), insn(2, 'bl', 100),
        insn(4, 'bne', 0), insn(6, 'bx', operands='lr', returned=True)), 0, 8)
    assert [i.address for i in cfg.instructions] == [0, 4, 6]
    assert not any(e.kind == 'call' for e in cfg.edges)
    assert any(e.target == 0 and e.source == 4 for e in cfg.edges)
    assert not any(e.unresolved for e in cfg.edges)


def test_calls_tail_branches_and_computed_jumps_remain_distinct():
    cfg = build_function_cfg(Decoder(insn(0, 'bl', 100), insn(2, 'cbz', 6),
        insn(4, 'b', 200), insn(6, 'tbb', writes=('pc',))), 0, 8)
    assert any(e.kind == 'call' and e.target == 100 for e in cfg.edges)
    assert any(e.kind == 'external_branch' and e.target == 200 for e in cfg.edges)
    assert any(e.unresolved and e.reason == 'computed_control_transfer' for e in cfg.edges)
    assert [i.address for i in cfg.instructions] == [0, 2, 4, 6]


def test_indirect_calls_keep_continuation_and_unresolved_dependency():
    cfg = build_function_cfg(Decoder(insn(0, 'blx', operands='r3'),
        insn(2, 'bx', operands='lr', returned=True)), 0, 4)
    assert len(cfg.instructions) == 2
    assert any(e.kind == 'call' and e.unresolved for e in cfg.edges)


def test_predicated_return_keeps_fallthrough():
    cfg = build_function_cfg(Decoder(insn(0, 'it', operands='eq'),
        insn(2, 'pop', operands='{pc}', returned=True),
        insn(4, 'bx', operands='lr', returned=True)), 0, 6)
    assert cfg.predicated_instructions == (2,)
    assert any(e.source == 2 and e.kind == 'fallthrough' and e.target == 4 for e in cfg.edges)


def test_decode_and_budget_failures_are_not_leaf_evidence():
    cfg = build_function_cfg(Decoder(insn(0, 'nop')), 0, 4)
    assert any(e.unresolved for e in cfg.edges)
    cfg = build_function_cfg(Decoder(insn(0, 'nop'), insn(2, 'nop')), 0, 4, max_instructions=1)
    assert any(e.reason == 'instruction_budget' for e in cfg.edges)


def test_nonstack_load_to_pc_is_not_assumed_to_be_a_return():
    cfg = build_function_cfg(Decoder(insn(0, 'ldmia', operands='r0!, {r1, pc}',
        writes=('pc',), returned=True)), 0, 2)
    assert any(e.reason == 'computed_control_transfer' for e in cfg.edges)
    assert not any(e.kind == 'return' for e in cfg.edges)
