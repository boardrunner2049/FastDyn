from types import SimpleNamespace

import pytest
from capstone import x86 as X

from scopt.analysis.address_values import available_addresses
from scopt.analysis.hcfg import HCfg
from scopt.analysis.hostops import OpKind, _regs
from scopt.decode.x86 import decoder
from scopt.passes.reuse_addresses import _move32
from scopt.validate_sym.native_helper_graph import _asm


def _graph(source, *, slow_abi=True):
    code = _asm(source)
    insns = list(decoder().disasm(code, 0))
    index = {op.address: i for i, op in enumerate(insns)}
    edges = []
    ops = []
    for i, ins in enumerate(insns):
        _, writes, partial, _ = _regs(ins)
        call = ins.mnemonic == 'call'
        ops.append(SimpleNamespace(off=ins.address, size=ins.size, regs_written=writes,
                                   regs_partial=partial, kind=OpKind.CALL if call else OpKind.COPY,
                                   block='ldst_slow' if call and slow_abi else 'insn', alu=False))
        succ = [] if ins.mnemonic in ('ret', 'jmp') else [i + 1]
        if ins.mnemonic.startswith('j'):
            succ.append(index[ins.operands[0].imm])
        edges.append(tuple(succ))
    graph = HCfg('u', True, (), len(ops), tuple(edges), tuple(edges), {}, {})
    return code, ops, graph


def _join(reg, on_miss='nop', **kwargs):
    return _graph(f'lea {reg}, [rbx+12]; test esi,esi; je slow; nop; jmp join;'
                  f'slow: call 0x400; {on_miss}; join: add ebx,12; ret', **kwargs)


def test_address_survives_every_returning_memory_path():
    code, ops, cfg = _join('r12d')
    [(i, dest, sources, zero)] = available_addresses(code, ops, cfg)
    assert not zero
    assert (i, dest, sources) == (len(ops) - 2, 'rbx', ('r12',))
    # A target reached independently of the private prefix can have any registers.
    assert not list(available_addresses(code, ops, cfg, entries={ops[5].off}))
    assert not list(available_addresses(code, ops, cfg, entries={ops[i].off}))


@pytest.mark.parametrize('reg,miss,abi', [
    ('ecx', 'nop', True), ('r12d', 'inc r12b', True), ('r12d', 'inc bl', True),
    ('r12d', 'mov r12d,[rsi]', True), ('r12d', 'nop', False),
])
def test_each_predecessor_must_preserve_both_expressions(reg, miss, abi):
    assert not list(available_addresses(*_join(reg, miss, slow_abi=abi)))


def test_cycle_does_not_manufacture_a_dominating_value():
    code, ops, cfg = _graph('lea r12d,[rbx+12]; label: inc ebx; test esi,esi; jne label; add ebx,12; ret')
    assert not list(available_addresses(code, ops, cfg))


@pytest.mark.parametrize('dest,src,size', [('rbx', 'r12', 3), ('rax', 'rcx', 3), ('r9', 'r14', 4)])
def test_replacement_only_reads_the_source_low_word_and_zero_extends(dest, src, size):
    from scopt.analysis.hostops import reg_family
    raw = _move32(dest, src, size)
    ins, = decoder().disasm(raw, 0)
    assert len(raw) == size and ins.mnemonic == 'mov'
    assert [reg_family(ins.reg_name(op.reg)) for op in ins.operands] == [(dest, 4), (src, 4)]
    assert all(op.type == X.X86_OP_REG for op in ins.operands)
    assert _move32(dest, src, size + 3) is None


def test_whole_tb_proof_checks_the_next_guest_address_after_a_returning_store():
    from scopt.validate_sym.equiv import check_equiv
    from scopt.validate_sym.mutants import MINI_LAYOUT, SynthContract, SynthUnit
    from scopt.validate_sym.program import patched

    unit = SynthUnit('memory-address')
    unit.a.raw(_asm('mov ebx,[rbp+28]; lea r12d,[rbx+12]'))
    unit.ldst_block(0, is_ld=False, addr='r12', data='r13')
    site = unit.a.pc
    unit.a.raw(_asm('add ebx,12'))
    unit.ldst_block(1, is_ld=True, addr='rbx', data='r14')
    unit.goto_tb(0, 0x8000)
    original = unit.build()

    def compare(source):
        candidate = patched(original, [(site, _move32('rbx', source, 3))])
        return check_equiv(original, candidate, layout=MINI_LAYOUT, contract=SynthContract(True))

    assert compare('r12').ok
    assert not compare('r13').ok
    assert not compare('rcx').ok


@pytest.mark.parametrize('first,expected', [('lea r12d,[rbx+4]', True), ('lea r12,[rbx+4]', False)])
def test_removing_repeated_lea_requires_zero_high_bits_on_all_paths(first, expected):
    rows = list(available_addresses(*_graph(first + '; test edi,edi; je join; nop; join: lea r12d,[rbx+4]; ret')))
    assert len(rows) == 1
    assert rows[0][1:] == ('r12', ('r12',), expected)


def test_native_address_reuse_on_fast_and_returning_slow_paths():
    import ctypes
    import mmap
    import platform

    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        pytest.skip('native x86-64 fixture')
    code = _asm('push rbx; push r12; sub rsp,8; mov rbx,rdi; lea r12d,[rbx+12];'
                'test esi,esi; je join; call slow; join: add ebx,12; mov rax,rbx;'
                'add rsp,8; pop r12; pop rbx; ret; slow: mov ecx,7; xor r11d,r11d; ret')
    op, = [i for i in decoder().disasm(code, 0) if i.mnemonic == 'add' and i.op_str.startswith('ebx,')]
    offset = op.address
    candidate = code[:offset] + _move32('rbx', 'r12', op.size) + code[offset + op.size:]
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        page[:len(code) * 2] = code + candidate
        base = ctypes.addressof(ctypes.c_char.from_buffer(page))
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(base), ctypes.c_size_t(len(page)),
                                         mmap.PROT_READ | mmap.PROT_EXEC) == 0
        fn = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint32)
        for delta in (0, 1, 2**32 - 12, 2**32 - 1, 2**64 - 1):
            for slow in (0, 1):
                assert fn(base)(delta, slow) == fn(base + len(code))(delta, slow) == (delta + 12) & 0xffffffff


def test_full_width_index_inputs_agree_after_a_returning_miss():
    from scopt.analysis.address_values import zero_extended_inputs

    code, ops, cfg = _graph('lea r12d,[rbx+12]; mov rdi,r12; test esi,esi; je slow;'
                            'jmp join; slow: call 0x400; join: lea r13d,[rbx+12]; mov rdi,r13; ret')
    reads = {ops[1].off: 'r12', ops[-2].off: 'r13'}
    keys = zero_extended_inputs(code, ops, cfg, reads)
    assert len(keys) == 2 and len(set(keys.values())) == 1
    keys = zero_extended_inputs(code, ops, cfg, reads, entries={ops[-3].off})
    assert len(keys) == 2 and len(set(keys.values())) == 2


def test_full_width_index_refuses_equal_low_words_with_an_unknown_high_word():
    from scopt.analysis.address_values import zero_extended_inputs

    code, ops, cfg = _graph('lea r12d,[rbx+12]; mov rdi,r12; lea r13,[rbx+12]; mov rdi,r13; ret')
    reads = {ops[1].off: 'r12', ops[3].off: 'r13'}
    assert set(zero_extended_inputs(code, ops, cfg, reads)) == {ops[1].off}
