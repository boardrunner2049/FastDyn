import ctypes
from dataclasses import replace
import itertools
import mmap
import platform
from types import SimpleNamespace

import pytest

from experiments.tlb_slot_lowering import lookup_prefixes
from scopt.analysis.tlb_pairs import SlotIndex, SlotPair, _corridor, slot_index
from scopt.analysis.hcfg import HCfg
from scopt.analysis.hostops import OpKind
from scopt.validate_sym.mutants import SynthUnit
from scopt.validate_sym.native_helper_graph import _asm


class Descriptor:
    def has_field(self, name):
        return name in ('neg.tlb.f[1].mask', 'neg.tlb.f[1].table')

    def field(self, name):
        return SimpleNamespace(off=-272 if name.endswith('.mask') else -264, size=8)


def test_index_binds_the_instructions_to_the_recorded_mmu_descriptor():
    unit = SynthUnit('indexed-access')
    unit.ldst_block(0, is_ld=False)
    unit.goto_tb(0, 0x8000)
    p = unit.build()
    b, = p.ldst.values()
    index = slot_index(p, b, Descriptor())
    assert (index.mmu, index.mask, index.table, index.guest, index.shift) == (1, -272, -264, 'r12', 5)
    assert slot_index(p, replace(b, oi=0x22), Descriptor()) is None
    start = index.start
    original = p.code[start:index.end]
    for edit in (original.replace((-272).to_bytes(4, 'little', signed=True), bytes(4)),
                 original.replace((-264).to_bytes(4, 'little', signed=True), bytes(4)),
                 original.replace(bytes.fromhex('c1ef05'), bytes.fromhex('c1e705'))):
        assert edit != original
        assert slot_index(replace(p, code=p.code[:start] + edit + p.code[index.end:]), b, Descriptor()) is None


def test_no_alternate_entry_to_the_index_pair_or_the_returning_slow_path():
    # start, miss branch, access, resume, second index, tag, slow call, return
    edges = ((1,), (6, 2), (3,), (4,), (5,), (), (7,), (3,))
    cfg = HCfg('u', True, (), 8, edges, edges, {}, {})
    kinds = (OpKind.COPY, OpKind.JCC, OpKind.GUEST_ACCESS, OpKind.COPY,
             OpKind.COPY, OpKind.COPY, OpKind.CALL, OpKind.JMP)
    host = SimpleNamespace(ops=[SimpleNamespace(off=i, kind=k) for i, k in enumerate(kinds)])
    first = SlotIndex(0, 0, 1, 'r12', 5, 1, -272, -264, True, 6, 8, 3)
    second = replace(first, ordinal=1, start=4, end=5)
    indices = {i: i for i in range(8)}
    assert _corridor(host, cfg, first, second, indices, {0})
    for entry in (1, 2, 3, 4, 6, 7):
        assert _corridor(host, cfg, first, second, indices, {entry}) is None
    assert _corridor(host, replace(cfg, succ_full=edges[:5] + ((4,),) + edges[6:]),
                     first, second, indices, set()) is None


def _bytes(code):
    return '.byte ' + ','.join(str(x) for x in code) + '; ' if code else ''


def _native_pair(kind, direction):
    first = SlotIndex(0, 0, 20, 'r12', 5, 1, 0, 8, not direction, 0, 0, 0)
    pair = SlotPair(first, replace(first, ordinal=1, read=bool(direction)), ('r15',), ('r10', 'r11'))
    prefixes = lookup_prefixes(pair, kind)
    # Eight-byte stack alignment on entry. Three pushes align the cold CALL.
    # Geometry and entry contents can change while either arm is executing.
    return _asm(
        'push rbp; push r12; push r15; mov rbp,rdi; mov r12d,esi; '
        + _bytes(prefixes.producer)
        + f'mov [rbp+64],rdi; cmp dword ptr [rdi+{direction*8}],23; jne miss; '
        'mov qword ptr [rbp+72],1; jmp resume; miss: call helper; '
        + _bytes(prefixes.before_slow_return)
        + 'resume: mov rax,[rbp+16]; mov [rbp],rax; mov rax,[rbp+24]; mov [rbp+8],rax; '
        'mov rdx,[rbp+32]; mov rcx,[rbp+40]; '
        + f'mov [rdx+{(1-direction)*8}],rcx; mov rcx,[rbp+48]; mov [rdx+24],rcx; '
        + _bytes(prefixes.consumer)
        + f'mov [rbp+80],rdi; cmp dword ptr [rdi+{(1-direction)*8}],23; jne done; '
        'mov rax,[rdi+24]; add rax,r12; mov [rbp+88],rax; '
        'done: pop r15; pop r12; pop rbp; ret; '
        'helper: mov r10d,[rbp+16]; mov r11,[rbp+24]; ret')


@pytest.mark.parametrize('kind,direction', list(itertools.product(('guarded', 'shifted'), (0, 1))))
def test_native_second_permission_and_addend_follow_current_mapping(kind, direction):
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        pytest.skip('native x86-64 fixture')
    code = _native_pair(kind, direction)
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        page[:len(code)] = code
        pc = ctypes.addressof(ctypes.c_char.from_buffer(page))
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(pc), ctypes.c_size_t(len(page)),
                                         mmap.PROT_READ | mmap.PROT_EXEC) == 0
        fn = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32)(pc)
        for addr, hit, allowed, change_table, change_mask in itertools.product(
                (0, 0x400, 0xc00, 0xffffffff), (0, 1), (0, 1), (0, 1), (0, 1)):
            old, other = (ctypes.c_uint64 * 16)(), (ctypes.c_uint64 * 16)()
            current = other if change_table else old
            old_base, base = ctypes.addressof(old), ctypes.addressof(current)
            mask = 32 if change_mask else 96
            first = (addr >> 5) & 96
            second = (addr >> 5) & mask
            old[first // 8 + direction] = 23 if hit else 0
            descriptor = (ctypes.c_uint64 * 12)(96, old_base, mask, base, base+second,
                                                 23 if allowed else 1, 0x100000040)
            fn(descriptor, addr)
            assert list(descriptor[8:]) == [old_base+first, hit, base+second,
                                            addr+0x100000040 if allowed else 0]
