from collections import Counter
from dataclasses import replace
from struct import pack
from types import SimpleNamespace as NS

import pytest
from scopt.decode.search import encode_search
from scopt.formats.enums import Encoding, OpMarkKind, SiteKind
from scopt.formats.envlayout_v1 import EnvField, EnvLayout
from scopt.formats.sc_records import ScRecord
from scopt.link import lookup_tails
from scopt.memory_bl import MemoryBL, _refusal, emit_memory_bl
from scopt.model.unit import Ldst, OpMark, PoolEntry, Site
from scopt.multi_bl import RESET_NOP

from tests.unit.test_multi_bl import FIELD_STORES, LOOKUP, candidate
from tests.unit.test_ram_bl import jump


def compiled(actions, *, reopen=False):
    """Construct two x86 soft-MMU directions from the verified Cortex-M4 ABI."""
    unit, original = candidate()
    ca = original.source.header.code_address
    tc = ca + unit.tc_offset
    layout = EnvLayout.build(
        exe_sha256=original.lookup.layout.exe_sha256,
        sizes={},
        env_offset_in_cpu=512,
        neg_offset_in_cpustate=512,
        fields=[
            EnvField("neg.tlb.f[1].mask", "neg", -272, 8, 8),
            EnvField("neg.tlb.f[1].table", "neg", -264, 8, 8),
            EnvField("regs", "env", 0, 64, 4, (16,)),
            EnvField("neg.can_do_io", "neg", -4, 1, 1),
        ],
    )
    helpers = {LOOKUP + 8: "helper_ldul_mmu", LOOKUP + 16: "helper_stl_mmu"}
    b = MemoryBL(
        replace(original.lookup, layout=layout),
        original.image,
        frozenset(),
        "w",
        original.tb_ret,
        helpers=helpers,
        entry_bits=5,
        read_tag=0,
        write_tag=8,
        addend=24,
    )
    code = bytearray()

    def emit(hexstr):
        start = len(code)
        code.extend(bytes.fromhex(hexstr))
        return start

    def rel(field, target):
        code[field : field + 4] = pack("<i", target - field - 4)

    opcode = SiteKind
    poll = emit("0f 8c 00 00 00 00")
    io = emit("c6 45 fc 00")  # can_do_io=0 on all memory instructions
    forms = []
    for i, is_ld in enumerate(actions):
        if reopen and i == 1:
            emit("c6 45 fc 01")
        mark = emit("8b 5d 00")  # zero-extended guest address in EBX
        fast = emit("48 89 df 48 c1 ef 05")  # mov rdi,rbx; shr rdi,5
        emit("23 bd f0 fe ff ff 48 03 bd f8 fe ff ff")
        emit("8d 73 03 81 e6 00 fc ff ff")  # compare (addr+3)&PAGE_MASK
        tag = emit("3b 37" if is_ld else "3b 77 08")
        guard = emit("0f 85 00 00 00 00")
        addend = emit("48 8b 7f 18")
        access = emit("8b 1c 3b" if is_ld else "44 89 24 3b")
        forms.append(
            NS(
                is_ld=is_ld,
                mark=mark,
                fast=fast,
                tag=tag,
                guard=guard,
                addend=addend,
                access=access,
                raddr=len(code),
            )
        )
    emit(FIELD_STORES)
    tail = emit("48 89 ef ff 15 00 00 00 00 ff e0")
    expiry = emit("48 8d 05 00 00 00 00 e9 00 00 00 00")
    rel(poll + 2, expiry)
    rel(expiry + 3, ca + unit.tb_offset + 3 - tc)
    rel(expiry + 8, b.tb_ret - tc)
    body_end = len(code)
    for f in forms:
        f.slow = emit("89 de")  # mov esi,ebx: guest address
        if not f.is_ld:
            emit("44 89 e2")  # mov edx,r12d: value
        emit("48 89 ef")  # rdi = env
        f.oi = emit("ba 21 50 00 00" if f.is_ld else "b9 21 50 00 00")
        f.fault_ra = emit("48 8d 0d 00 00 00 00" if f.is_ld else "4c 8d 05 00 00 00 00")
        f.call = emit("ff 15 00 00 00 00")
        if f.is_ld:
            emit("89 c3")  # mov ebx,eax
        f.back = emit("e9 00 00 00 00")
        f.end = len(code)
        rel(f.fault_ra + 3, f.raddr)
        rel(f.guard + 2, f.slow)
        rel(f.back + 1, f.raddr)
    ldst_end = len(code)
    code.extend(b"\0" * (-(tc + ldst_end) % 8))
    pool = len(code)
    code.extend(pack("<QQQ", LOOKUP, LOOKUP + 8, LOOKUP + 16))
    rel(tail + 5, pool)
    sites = [
        Site(tail + 5, tail + 3, 4, Encoding.POOL_INDIRECT, opcode.HELPER_CALL, 2, LOOKUP, 1, 0),
        Site(tail + 9, tail + 9, 0, Encoding.NONE, opcode.GOTO_PTR, 0, 0, 1, 0),
    ]
    pools = [PoolEntry(tail + 5, pool, 2, 1, -4, LOOKUP)]
    data = []
    marks = []
    for i, f in enumerate(forms):
        offs = 8 if f.is_ld else 16
        rel(f.call + 2, pool + offs)
        sites.append(
            Site(f.call + 2, f.call, 4, Encoding.POOL_INDIRECT, opcode.LDST_HELPER_CALL, 0, LOOKUP + offs, 0, 0)
        )
        pools.append(PoolEntry(f.call + 2, pool + offs, 2, 1, -4, LOOKUP + offs))
        data.append(Ldst((f.guard + 2, None), f.slow, f.end, f.raddr, 0x5021, i, f.is_ld))
        marks.append(OpMark(f.mark, OpMarkKind.QEMU_LD if f.is_ld else OpMarkKind.QEMU_ST, 0, None))
    insns = (
        replace(unit.insns[0], host_start=io, host_end=forms[-1].raddr),
        replace(unit.insns[1], host_start=forms[-1].raddr, host_end=body_end),
    )
    old = ScRecord.from_bytes(unit.record)
    search = encode_search([(p.words, p.host_end) for p in insns], pcrel=False, pc=old.pc)
    end = unit.tc_offset + len(code) + len(search)
    u = replace(
        unit,
        code=bytes(code),
        search=search,
        record=old.replace(tc_size=len(code), end_offset=end).to_bytes(),
        tc_size=len(code),
        end_offset=end,
        body_end=body_end,
        ldst_end=ldst_end,
        pool_start=pool,
        insn0_start=io,
        insns=insns,
        pool=tuple(pools),
        ldst=tuple(data),
        opmarks=tuple(marks),
        sites=tuple(sites),
    )
    return u, b, NS(vaddr=0x1002, size=4, index=1), forms


@pytest.mark.parametrize("actions", [(False,), (True,), (True, False), (False, False, True)])
def test_shared_exit_preserves_every_memory_stub_and_fault_address(actions):
    u, b, last, forms = compiled(actions)
    (tail,) = lookup_tails(u)
    assert _refusal(u, tail, b, last) is None
    rec, body = emit_memory_bl(u, tail, b, last, 0x20000, Counter())
    r = ScRecord.from_bytes(rec)
    assert r.checksum_ok and body[: tail.off] == u.code[: tail.off]
    assert (
        body[tail.end : len(u.code)] == u.code[tail.end :]
    )  # includes original pool and access replay addresses
    field, reset = r.jmp_insn_offset[0], r.jmp_reset_offset[0]
    assert body[field - 1] == 0xE9 and jump(body, field) == reset and body[reset : reset + 8] == RESET_NOP
    assert body[r.tc_size :] == u.search
    for f in forms:
        assert jump(body, f.fault_ra + 3) == jump(body, f.back + 1) == f.raddr


@pytest.mark.parametrize(
    "corruption",
    [
        "io",
        "second_io",
        "wrong_tag",
        "unchecked_addr",
        "bad_width",
        "cross_page",
        "wrong_addend",
        "write_cpu",
        "upper_addr",
        "bad_mmu",
        "wrong_helper",
        "unknown_target",
        "resume",
        "fault_ra",
        "arg",
        "data",
        "branch",
        "wrong_callee",
    ],
)
def test_unsafe_returns_and_native_writes_keep_the_lookup(corruption):
    u, b, last, (load, store) = compiled((True, False), reopen=corruption == "second_io")
    (tail,) = lookup_tails(u)
    code = bytearray(u.code)
    if corruption == "io":
        code[u.insn0_start + 3] = 1
    elif corruption == "wrong_tag":
        code[store.tag + 2] = 0
    elif corruption == "unchecked_addr":
        code[store.access + 3] = 0x33  # host store indexed by RSI instead of checked RDI
    elif corruption == "bad_width":
        code[store.access + 1] = 0x88
    elif corruption == "cross_page":
        code[store.tag - 9] = 0x00
    elif corruption == "wrong_addend":
        code[store.addend + 3] = 0x10
    elif corruption == "write_cpu":
        code[store.access : store.access + 4] = bytes.fromhex("44 89 65 3c")
    elif corruption == "upper_addr":
        code[load.mark : load.fast] = bytes.fromhex("48 89 c3")
    elif corruption == "bad_mmu":
        u = replace(u, ldst=(u.ldst[0], replace(u.ldst[1], oi=u.ldst[1].oi + 1)))
    elif corruption == "wrong_helper":
        b = replace(b, helpers={LOOKUP + 8: "helper_ldul_mmu", LOOKUP + 16: "helper_ldsw_mmu"})
    elif corruption == "unknown_target":
        b = replace(b, helpers={})
    elif corruption == "resume":
        code[store.back + 1] ^= 2
    elif corruption == "fault_ra":
        code[store.fault_ra + 3] ^= 1
    elif corruption == "arg":
        code[store.oi + 1] ^= 16
    elif corruption == "data":
        code[store.slow + 4] ^= 1
    elif corruption == "branch":
        code[load.guard + 2] ^= 8
    elif corruption == "wrong_callee":
        code[tail.off - 1] ^= 8
    assert emit_memory_bl(replace(u, code=bytes(code)), tail, b, last, 0x20000, Counter()) is None


@pytest.mark.parametrize(("extra", "mode"), [(8, "shared_icount_exit"), (12, "repacked_literals")])
def test_packed_exit_preserves_the_public_entry_and_slow_helper_return_addresses(extra, mode):
    unit, binding, last, forms = compiled((True, False))
    tail, = lookup_tails(unit)
    counts = Counter()
    limit = unit.end_offset + extra
    record, body = emit_memory_bl(unit, tail, binding, last, limit, Counter(), layout_counts=counts)
    assert counts == {mode: 1}
    rec = ScRecord.from_bytes(record)
    assert rec.checksum_ok and rec.tc_offset == unit.tc_offset and rec.tb_offset == unit.tb_offset
    assert rec.end_offset <= limit and body[rec.tc_size:] == unit.search
    field, reset = rec.jmp_insn_offset[0], rec.jmp_reset_offset[0]
    assert body[tail.off:field-1] == b"\x90" * (field - tail.off - 1) and body[field-1] == 0xe9
    assert jump(body, field) == reset and body[reset:reset+8] == RESET_NOP
    for form in forms:
        target = jump(body, form.call + 2)
        assert body[form.call:form.call+2] == b"\xff\x15"
        address = LOOKUP + (8 if form.is_ld else 16)
        assert int.from_bytes(body[target:target+8], "little") == address
        assert jump(body, form.fault_ra + 3) == jump(body, form.back + 1) == form.raddr
    if mode == "shared_icount_exit":
        common = jump(body, 2)
        assert body[:2] == b"\x0f\x8c" and body[reset+8:reset+11] == b"\x31\xc0\xe9"
        assert jump(body, reset+11) == common
        assert body[common:common+3] == b"\x48\x8d\x05"
        assert jump(body, common+3) == unit.tb_offset - unit.tc_offset
        assert body[common+7:common+12] == bytes.fromhex("7d020c03e9")
        assert jump(body, common+12) + binding.source.header.code_address + unit.tc_offset == binding.tb_ret


def test_preserving_layout_refuses_a_second_reader_of_the_dead_lookup_or_a_missing_word():
    unit, binding, last, _ = compiled((True, False))
    tail, = lookup_tails(unit)
    counts = Counter()
    assert emit_memory_bl(unit, tail, binding, last, unit.end_offset, Counter(), layout_counts=counts) is None
    duplicate = replace(unit, pool=(*unit.pool, unit.pool[0]))
    assert emit_memory_bl(duplicate, tail, binding, last, unit.end_offset+12, Counter(), layout_counts=counts) is None
    # A JS prelude can use the default generic-memory proof, but cannot share this JL return encoding.
    js, binding, last, _ = compiled((True, False))
    js = replace(js, code=b"\x0f\x88" + js.code[2:])
    assert emit_memory_bl(js, tail, binding, last, unit.end_offset+8, Counter(), layout_counts=counts) is None
    assert not counts


@pytest.mark.parametrize('entry_value', [0, 1])
def test_no_icount_accepts_existing_or_specialized_io_boundary(entry_value):
    from scopt.link import CF_USE_ICOUNT
    u, binding, last, forms = compiled((True, False))
    code = bytearray(u.code)
    io = u.insn0_start
    code[io + 3] = entry_value
    key = replace(u.key, cflags=u.key.cflags & ~CF_USE_ICOUNT)
    record = ScRecord.from_bytes(u.record).replace(cflags=key.cflags)
    u = replace(u, key=key, record=record.to_bytes(), code=bytes(code), insn0_start=io + 4)
    tail, = lookup_tails(u)
    assert _refusal(u, tail, binding, last) is None
    reasons = Counter()
    emitted = emit_memory_bl(u, tail, binding, last, 0x20000, reasons)
    if emitted is None:
        assert entry_value == 1 and reasons == Counter({"io_restore_space": 1})
        return
    _, body = emitted
    assert body[io + 3] == 0
    if entry_value == 0:
        assert body[:tail.off] == u.code[:tail.off]
    else:
        assert body[tail.off:tail.off + 4] == bytes.fromhex('c6 45 fc 01')
    for access in forms:
        assert body[access.fast:access.raddr] == u.code[access.fast:access.raddr]
