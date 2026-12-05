from scopt.analysis.exit_constants import proves_exit_constants
from scopt.decode.x86 import decoder
from scopt.formats.envlayout_v1 import EnvField, EnvLayout
from scopt.validate_sym.native_helper_graph import _asm

LAYOUT = EnvLayout.build(exe_sha256='sha256:' + '0' * 64, sizes={},
    env_offset_in_cpu=512, neg_offset_in_cpustate=512,
    fields=[EnvField('regs', 'env', 0, 64, 4, (16,)),
            EnvField('neg.can_do_io', 'neg', -4, 1, 1)])
EXPECTED = {'regs[15]': 0x1400, 'regs[14]': 0x100f, 'neg.can_do_io': 1}
SUFFIX = 'mov ebx,[rbp+60]; lea r12d,[rbx+15]; mov [rbp+56],r12d; add ebx,0x400; mov [rbp+60],ebx; mov byte ptr [rbp-4],1;'


def proof(text, entry=0x1000):
    return proves_exit_constants(list(decoder().disasm(_asm(text), 0)), LAYOUT,
                                 EXPECTED, entry_pc=entry)


def test_pcrel_pc_and_return_address():
    assert proof(SUFFIX)
    assert not proof(SUFFIX, entry=0x2000)
    assert not proof(SUFFIX.replace('0x400', '0x404'))


def test_unknown_and_partial_writes_do_not_preserve_old_constants():
    assert not proof(SUFFIX + 'mov byte ptr [rbp+60],0;')
    assert not proof(SUFFIX + 'mov [rbp+60],eax;')
    assert not proof('call 0x100;' + SUFFIX)
    assert not proof(SUFFIX.replace('add ebx,0x400;', 'mov bl,0; add ebx,0x400;'))


def test_unknown_heap_load_kills_only_destination_and_integer_wrap_is_guest_width():
    assert proof('mov eax,[rdi];' + SUFFIX)
    assert not proof(SUFFIX.replace('add ebx,0x400;', 'mov ebx,[rdi]; add ebx,0x400;'))
    assert proof('mov ebx,0xffffffff; add ebx,0x1001; mov [rbp+60],ebx;' + SUFFIX)


def test_returning_memory_helper_preserves_only_callee_saved_host_constants():
    for reg32, reg64, preserved in [('ebx', 'rbx', True), ('ecx', 'rcx', False)]:
        source = SUFFIX.replace('ebx', reg32).replace('rbx+', reg64 + '+')
        ops = list(decoder().disasm(_asm(source), 0))
        assert proves_exit_constants(ops, LAYOUT, EXPECTED, entry_pc=0x1000)
        assert proves_exit_constants(ops, LAYOUT, EXPECTED, entry_pc=0x1000,
                                     memory_helper_joins={ops[1].address}) == preserved
