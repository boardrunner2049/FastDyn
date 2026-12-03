from collections import Counter
from dataclasses import replace
from struct import pack
from types import SimpleNamespace

import pytest

from scopt.decode.search import encode_search
from scopt.formats.enums import Encoding, OpMarkKind, SiteKind
from scopt.formats.sc_records import ScRecord
from scopt.link import lookup_tails
from scopt.model.unit import Fixup, Ldst, OpMark, PoolEntry, Site
from scopt.multi_bl import RESET_NOP
from scopt.ram_bl import emit_ram_bl
from tests.unit.test_multi_bl import FIELD_STORES, LOOKUP, candidate


def one_load(padding=0):
    """One QEMU-shaped public RAM load, slow return and ordinary lookup."""
    u, b = candidate()
    ca = b.source.header.code_address
    tc = ca + u.tc_offset
    tb = ca + u.tb_offset
    code = bytearray()

    def emit(data):
        at = len(code)
        code.extend(bytes.fromhex(data))
        return at

    def rel(at, target):
        code[at:at + 4] = pack('<i', target - at - 4)

    poll = emit('0f 8c 00 00 00 00')
    mark = emit('48 39 37')  # cmp [rdi],rsi: fast TLB check
    tlb = emit('0f 85 00 00 00 00')
    emit('8b 04 33')  # mov eax,[rbx+rsi]: direct load ends at raddr
    raddr = emit('89 45 08')
    code.extend(b'\x90' * padding)
    emit(FIELD_STORES)
    t = emit('48 89 ef ff 15 00 00 00 00 ff e0')
    expiry = emit('48 8d 05 00 00 00 00 e9 00 00 00 00')
    rel(poll + 2, expiry)
    rel(expiry + 3, tb + 3 - tc)
    rel(expiry + 8, b.tb_ret - tc)
    slow = emit('48 8d 0d 00 00 00 00')
    rel(tlb + 2, slow)
    rel(slow + 3, raddr)
    call = emit('ff 15 00 00 00 00')
    ret = emit('e9 00 00 00 00')
    rel(ret + 1, raddr)
    slow_end = len(code)
    code.extend(b'\0' * (-(tc + slow_end) % 8))
    pool = len(code)
    code.extend(pack('<QQ', LOOKUP, LOOKUP + 16))
    rel(call + 2, pool + 8)
    rel(t + 5, pool)

    def site(addr, field, kind, enc, target, idx=0, aux=0):
        return Site(field, addr, 4, enc, kind, aux, target, idx, int.from_bytes(code[field:field + 4], 'little'))

    R = Encoding.REL32
    P = Encoding.POOL_INDIRECT
    S = SiteKind
    calls = (site(t + 3, t + 5, S.HELPER_CALL, P, LOOKUP, 1, 2),
             Site(t + 9, t + 9, 0, Encoding.NONE, S.GOTO_PTR, 0, 0, 1, 0),
             site(tlb, tlb + 2, S.LDST_FAST_JCC, R, tc + slow),
             site(slow, slow + 3, S.MOVI_LDST_RA, Encoding.RIPREL32, tc + raddr),
             site(call, call + 2, S.LDST_HELPER_CALL, P, LOOKUP + 16),
             site(ret, ret + 1, S.LDST_RET_JMP, R, tc + raddr))
    insns = (replace(u.insns[0], host_start=mark, host_end=raddr),
             replace(u.insns[1], host_start=raddr, host_end=slow))
    old = ScRecord.from_bytes(u.record)
    search = encode_search([(i.words, i.host_end) for i in insns], pcrel=False, pc=old.pc)
    end = u.tc_offset + len(code) + len(search)
    u = replace(u, code=bytes(code), search=search, record=old.replace(tc_size=len(code), end_offset=end).to_bytes(),
                tc_size=len(code), end_offset=end, insns=insns, insn0_start=mark, body_end=slow, ldst_end=slow_end,
                pool_start=pool, sites=calls, pool=(PoolEntry(t + 5, pool, 2, 1, -4, LOOKUP),
                PoolEntry(call + 2, pool + 8, 2, 1, -4, LOOKUP + 16)),
                ldst=(Ldst((tlb + 2, None), slow, slow_end, raddr, 0, 0, True),),
                reloc=replace(u.reloc,fixups=(Fixup(expiry+8,4,'rel_minus_delta',S.EXIT_TB_RET_JMP,
                                                  'prologue.tb_ret',b.tb_ret),)),
                opmarks=(OpMark(mark, OpMarkKind.QEMU_LD, 0, None),
                         OpMark(t, OpMarkKind.CALL, 1, 2), OpMark(t + 9, OpMarkKind.GOTO_PTR, 1, None)))
    return u,b,SimpleNamespace(index=1, vaddr=0x1002, size=4)


def jump(code, field):
    return field + 4 + int.from_bytes(code[field:field + 4], 'little', signed=True)


@pytest.mark.parametrize('padding', range(4))
@pytest.mark.parametrize('move', [0, 1024])
def test_fast_slot_and_slow_lookup_keep_their_destinations(padding, move):
    u,b,last = one_load(padding)
    tail, = lookup_tails(u)
    record, body = emit_ram_bl(u, tail, b, last, 0x20000, Counter(), new_tb=u.tb_offset + move)
    r = ScRecord.from_bytes(record)
    assert r.checksum_ok and body[r.tc_size:] == u.search
    field, reset = r.jmp_insn_offset[0], r.jmp_reset_offset[0]
    tc = b.source.header.code_address + r.tc_offset
    assert (tc + field) % 4 == 0 and jump(body, field) == reset and body[reset:reset+8] == RESET_NOP
    assert tc + jump(body,reset+11) == b.source.header.code_address + r.tb_offset
    assert tc + jump(body,reset+16) == b.tb_ret
    assert body[:tail.off] == u.code[:tail.off]
    assert tail.end <= field <= reset or tail.off <= field < tail.off + 7
    assert body[tail.off + 7:tail.end] == b'\xff\xd0\xff\xe0'  # exact GETPC and hardware call/return
    assert tc + jump(body,u.body_end - 4) == b.tb_ret
    ld, = u.ldst
    clone = jump(body,ld.slow_end-4)
    n = tail.off - ld.raddr_off
    assert body[clone:clone+n] == u.code[ld.raddr_off:tail.off]
    assert body[clone+n:clone+n+6] == b'\x48\x89\xef\x48\x8b\x05'
    assert jump(body,clone+n+6) == tail.pool_slot_off
    assert jump(body,clone+n+11) == tail.off+7
    assert body[ld.slow_start:ld.slow_end-4] == u.code[ld.slow_start:ld.slow_end-4]
    assert body[u.pool_start:u.tc_size] == u.code[u.pool_start:]


@pytest.mark.parametrize('change', ['key', 'pc', 'store', 'target', 'wrong_ra', 'opaque', 'select', 'pool', 'ldst',
                                   'wrong_runtime', 'no_room'])
def test_uncertain_or_changed_paths_keep_ordinary_lookup(change):
    u,b,last = one_load()
    tail, = lookup_tails(u)
    ld, = u.ldst
    code = bytearray(u.code)
    limit = 0x20000
    if change == 'key':  # a new live Thumb key
        code[ld.raddr_off:ld.raddr_off+3] = b'\x88\x45\x40'
    elif change == 'pc':
        code[tail.off - 1] ^= 1
    elif change == 'store':
        code[ld.raddr_off - 3] = 0x89  # guest store presented as a load
    elif change == 'target':
        code[ld.jcc_fields[0]] ^= 1
    elif change == 'wrong_ra':
        code[ld.slow_start+3] ^= 1
    elif change == 'opaque':
        code[ld.raddr_off:ld.raddr_off+3] = b'\xff\xd1\x90'
    elif change == 'select':
        code[ld.raddr_off:ld.raddr_off+3] = b'\xeb\x01\x90'  # hidden branch within the copied suffix
    elif change == 'pool':
        code[tail.pool_slot_off] ^= 2
    elif change == 'ldst':
        u = replace(u,ldst=(replace(ld,is_ld=False),))
    elif change == 'wrong_runtime':
        b = replace(b,lookup=replace(b.lookup,cpu_model='cortex-a9'))
    elif change == 'no_room':
        limit = u.end_offset
    assert emit_ram_bl(replace(u,code=bytes(code)),tail,b,last,limit,Counter()) is None


@pytest.mark.parametrize(('encoding','expected'), [
    ('c7 85 f4 0c 00 00 00 00 80 3f', True),  # immediate -> high half of an ARM VFP data register
    ('89 85 f0 0c 00 00', True),                # register -> low half
    ('c7 85 00 0e 00 00 00 00 80 3f', False), # FPSCR affects translation
])
def test_vfp_data_writes_are_separate_from_control(encoding, expected):
    from scopt.decode.x86 import decoder
    from scopt.formats.envlayout_v1 import EnvField, EnvLayout
    from scopt.ram_bl import _fast_load_op

    layout = EnvLayout.build(exe_sha256='sha256:' + 'b1' * 32, sizes={}, env_offset_in_cpu=128,
                             neg_offset_in_cpustate=120, fields=[
                                 EnvField('vfp.zregs[0].d', 'env', 0xcf0, 256, 8, (32,)),
                                 EnvField('vfp.fpscr', 'env', 0xe00, 4, 4)])
    op, = decoder().disasm(bytes.fromhex(encoding), 0)
    assert _fast_load_op(op, layout, 0, tlb=False, entry=False) is expected
