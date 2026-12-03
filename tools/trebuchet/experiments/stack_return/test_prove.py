"""Exercise the control-flow and memory boundaries against actual Thumb encodings."""
import shutil
import subprocess

from elftools.elf.elffile import ELFFile
import pytest

from prove import Guest, run


@pytest.fixture(scope='module')
def thumb_elf(tmp_path_factory):
    if not all(shutil.which(tool) for tool in ('arm-none-eabi-as', 'arm-none-eabi-ld')):
        pytest.skip('requires ARM binutils')
    directory = tmp_path_factory.mktemp('stack-return')
    bodies = {
        'caller': 'push {r4, lr}\nbl leaf\npop {r4, pc}',
        'leaf': 'sub sp, #8\nstrh r1,[sp,#6]\nadd sp,#8\nbx lr',
        'ordinary_it': 'push {lr}\ncmp r0,#0\nit eq\nmoveq r0,#1\npop {pc}',
        'conditional_store': 'push {lr}\ncmp r0,#0\nit eq\nstreq r1,[sp]\npop {pc}',
        'rounded_sp': 'push {lr}\nadd.w sp,sp,#1\nsub.w sp,sp,#1\npop {pc}',
        'arbitrary_store': 'push {lr}\nstr r0,[r1]\npop {pc}',
        'stack_depth': 'sub sp,#4\nbx lr',
        'vfp': 'vadd.f32 s0,s0,s1\nbx lr',
        'fp_after_spill': 'push {lr}\nvadd.f32 s0,s0,s1\npop {pc}',
        'fp_before_spill': 'vadd.f32 s0,s0,s1\npush {lr}\nvpush {d0-d1}\nvpop {d0-d1}\npop {pc}',
        'fp_local_store': 'push {lr}\nsub sp,#4\nvstr s0,[sp]\nvldr s1,[sp]\nadd sp,#4\npop {pc}',
        'fp_aliased_store': 'push {lr}\nvstr s0,[sp]\npop {pc}',
        'fp_external_store': 'push {lr}\nvstr s0,[r0]\npop {pc}',
        'fp_predicated': 'cmp r0,#0\nit eq\nvaddeq.f32 s0,s0,s1\npush {lr}\nvadd.f32 s0,s0,s1\npop {pc}',
        'fp_to_lr': 'vmov lr,s0\nbx lr',
        'call_alias': 'push {lr}\nbl writes_stack\npop {pc}',
        'writes_stack': 'str r0,[sp]\nbx lr',
        'writeback': 'ldr r1,[sp],#4\nbx lr',
        'computed': 'bx r0',
        'literal_target': 'b 1f\n.balign 2\n1: .hword 0x4770',  # encoding of BX LR in data
        'loop': 'b loop',
    }
    lines = ['.syntax unified', '.cpu cortex-m4', '.fpu fpv4-sp-d16', '.thumb', '.text']
    for name, body in bodies.items():
        lines.extend(['.balign 4', f'.global {name}', '.thumb_func', f'{name}:', body,
                      f'.size {name}, .-{name}'])
    source, obj, elf = [directory / n for n in ('cases.S', 'cases.o', 'cases.elf')]
    source.write_text('\n'.join(lines) + '\n')
    subprocess.run(['arm-none-eabi-as', source, '-o', obj], check=True)
    subprocess.run(['arm-none-eabi-ld', '-Ttext=0x08000000', '-e', 'caller', obj, '-o', elf], check=True)
    with elf.open('rb') as stream:
        symbols = {s.name: s['st_value'] & ~1 for s in ELFFile(stream).get_section_by_name('.symtab').iter_symbols()}
    return elf, symbols


@pytest.fixture(scope='module')
def guest(thumb_elf):
    elf, symbols = thumb_elf
    return Guest(elf), symbols


def test_retained_symbols_validate_final_code(thumb_elf, tmp_path):
    original, symbols = thumb_elf
    objcopy = shutil.which('arm-none-eabi-objcopy')
    if not objcopy:
        pytest.skip('requires ARM objcopy')
    stripped = tmp_path / 'stripped.elf'
    subprocess.run([objcopy, '--strip-all', original, stripped], check=True)
    image = Guest(stripped, retained_symbols=original)
    caller, leaf = symbols['caller'], symbols['leaf']
    assert image.retained_entry_at(caller + 2) == caller
    assert run(image, caller)['depth'] == 2
    assert 'Thumb mapping' in run(image, symbols['literal_target'])['reason']
    assert not Guest(original, retained_symbols=original).retained

    # Change the final callee from a stack allocation to a store. The entire
    # caller still matches its reference bytes but cannot inherit the old proof.
    with stripped.open('r+b') as stream:
        section = ELFFile(stream).get_section_by_name('.text')
        stream.seek(section['sh_offset'] + leaf - section['sh_addr'])
        stream.write(bytes.fromhex('0090'))  # str r0,[sp]
    image = Guest(stripped, retained_symbols=original)
    assert image.retained_entry_at(caller) == caller
    assert image.retained_entry_at(leaf) is None
    assert 'callee without' in run(image, caller)['reason']

    displaced = tmp_path / 'displaced.elf'
    subprocess.run([objcopy, '--change-addresses=4', '--strip-all', original, displaced], check=True)
    assert Guest(displaced, retained_symbols=original).retained_entry_at(caller) is None


def test_nested_returns(guest):
    image, symbols = guest
    result = run(image, symbols['caller'])
    assert result['status'] == 'proved' and result['depth'] == 2
    assert len(result['direct_calls']) == 1
    assert run(image, symbols['ordinary_it'])['normal_return_paths'] == 2


@pytest.mark.parametrize('name,reason', [
    ('conditional_store', 'equality of the return word'),
    ('rounded_sp', 'unaligned stack adjustment'),
    ('arbitrary_store', 'known stack offset'),
    ('stack_depth', 'stack depth differs'),
    ('vfp', 'VFP context'),
    ('call_alias', 'equality of the return word'),
    ('writeback', 'writeback'),
    ('computed', 'unsupported instruction'),
    ('loop', 'loop in function'),
])
def test_bounds(guest, name, reason):
    image, symbols = guest
    result = run(image, symbols[name])
    assert result['status'] == 'incomplete'
    assert reason in result['reason']


def test_scalar_fp_lazy_preservation(guest):
    image, symbols = guest
    for name in ('vfp', 'fp_before_spill'):
        assert run(image, symbols[name], m4_fp='unknown-entry')['status'] == 'proved'
    for name in ('fp_after_spill', 'fp_predicated', 'fp_local_store'):
        assert run(image, symbols[name], m4_fp='unknown-entry')['status'] == 'incomplete'
        assert run(image, symbols[name], m4_fp='clear-entry')['status'] == 'proved'
    for name in ('fp_aliased_store', 'fp_external_store', 'fp_to_lr'):
        assert run(image, symbols[name], m4_fp='clear-entry')['status'] == 'incomplete'
