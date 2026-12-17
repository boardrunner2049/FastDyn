import ctypes
from dataclasses import replace
import mmap
from pathlib import Path
import random
from types import SimpleNamespace

import pytest

from scopt.formats.enums import OpMarkKind
from scopt.passes.fold_tlb_index import index_bytes, index_folds
from scopt.run.host_features import host_feature_problem
from scopt.validate_sym.tlb_index import equivalent_index_bytes, project_indices


def original(register=0, shift=5, *, load_encoding=False):
    """Copy an x86 register to RDI, shift it, then AND EDI with a CPU field."""
    if load_encoding:
        copy = bytes((0x49 if register >= 8 else 0x48, 0x8b, 0xf8 | register % 8))
    else:
        copy = bytes((0x4c if register >= 8 else 0x48, 0x89, 0xc7 | ((register % 8) << 3)))
    return copy + bytes((0x48, 0xc1, 0xef, shift)) + bytes.fromhex("23 bd f0 fe ff ff")


@pytest.mark.parametrize("load_encoding", (False, True))
def test_all_source_registers_and_shift_boundaries(load_encoding):
    for register in range(16):
        for shift in (1, 5, 31, 32):
            old = original(register, shift, load_encoding=load_encoding)
            new = index_bytes(old, 0, -0x110) + old[7:]
            assert equivalent_index_bytes(old, new)
            assert not equivalent_index_bytes(old, new[:5] + bytes((new[5] ^ 1,)) + new[6:])
    for shift in (0, 33, 63):
        assert index_bytes(original(shift=shift), 0, -0x110) is None


def test_mask_consumer_and_memory_address_are_part_of_proof():
    old = original()
    assert index_bytes(old, 0, -8) is None
    for offset, value in ((0, 0x40), (3, 0x40), (5, 0xe7), (7, 0x21), (8, 0xbb)):
        damaged = old[:offset] + bytes((value,)) + old[offset + 1:]
        assert index_bytes(damaged, 0, -0x110) is None
    new = index_bytes(old, 0, -0x110) + old[7:]
    for idx in (5, 6, 7, 8, 9):
        changed = new[:idx] + bytes((new[idx] ^ 1,)) + new[idx + 1:]
        assert not equivalent_index_bytes(old, changed)


def captured_index():
    old = original()
    # End the synthetic window with an access and leave the slow path outside.
    unit = SimpleNamespace(code=old + b"\x8b\x07\xc3", tc_size=16, pool_start=None, tc_offset=256,
                           body_end=15, ldst_end=16, native_fragments=(), splice_applied=False, meta_status="ok",
                           reloc=SimpleNamespace(relocatable=True, fixups=()), sites=(), recovery=(),
                           insns=(SimpleNamespace(index=0, host_start=0, host_end=15),),
                           ldst=(SimpleNamespace(op_ordinal=0, oi=0, is_ld=True, raddr_off=15,
                                                 slow_start=15, slow_end=16),),
                           opmarks=(SimpleNamespace(kind=OpMarkKind.QEMU_LD, insn_idx=0, host_off=0),))
    snap = SimpleNamespace(header=SimpleNamespace(code_address=4096), run_info=SimpleNamespace(cpuinfo=64),
                           runtime={"cpuinfo": "0x40", "qemu_sha256": "exe"})
    field = SimpleNamespace(off=-0x110, size=8, region="neg")
    layout = SimpleNamespace(exe_sha256="exe", has_field=lambda n: n == "neg.tlb.f[0].mask", field=lambda n: field)
    return unit, snap, layout, field


def test_captured_feature_memory_mark_layout_and_foreign_entry():
    unit, snap, layout, field = captured_index()
    assert set(index_folds(unit, snap, layout, set())) == {0}
    assert not index_folds(unit, snap, layout, {4096 + 256 + 3})
    snap.runtime["cpuinfo"] = "0x0"
    assert not index_folds(unit, snap, layout, set())
    snap.run_info.cpuinfo = 0
    assert not index_folds(unit, snap, layout, set())
    snap.run_info.cpuinfo = 64
    snap.runtime["cpuinfo"] = "0x40"
    unit.ldst[0].is_ld = False
    assert not index_folds(unit, snap, layout, set())
    unit.ldst[0].is_ld = True
    field.off += 4
    assert not index_folds(unit, snap, layout, set())


def test_native_result_and_arithmetic_flags():
    if host_feature_problem(["bmi2"]):
        pytest.skip("native BMI2 unavailable")
    rng = random.Random(9953)
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC) as code:
        fn = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64, ctypes.c_void_p)(
            ctypes.addressof(ctypes.c_char.from_buffer(code)))
        ram = (ctypes.c_uint32 * 128)()
        for shift in (1, 5, 31, 32):
            old = original(0, shift)
            new = index_bytes(old, 0, -0x110) + old[7:]
            for _ in range(32):
                src, mask = rng.getrandbits(64), rng.getrandbits(32)
                ram[0] = mask
                results = []
                for fragment in (old, new):
                    # Save frame pointer, put the CPU field at [rbp-0x110], copy input to RAX.
                    wrapper = bytes.fromhex("55 48 89 f5 48 89 f8") + fragment
                    # Collect arithmetic flags and low-word result, then restore frame pointer.
                    wrapper += bytes.fromhex("9c 58 25 c5 08 00 00 48 c1 e0 20 48 09 f8 5d c3")
                    code[:len(wrapper)] = wrapper
                    results.append(fn(src, ctypes.addressof(ram) + 0x110))
                assert results[0] == results[1]
                assert results[0] & 0xffffffff == (src >> shift) & mask


def test_feature_check_requires_every_launch_cpu(monkeypatch):
    monkeypatch.setattr("os.sched_getaffinity", lambda _pid: {0, 2})
    monkeypatch.setattr(Path, "read_text", lambda _p: "processor : 0\nflags : bmi2\n\nprocessor : 2\nflags : bmi1")
    assert host_feature_problem(["bmi2"]) == "runtime_mismatch:host_feature:bmi2"
    monkeypatch.setattr("os.sched_getaffinity", lambda _pid: {0})
    assert host_feature_problem(["bmi2"]) is None
    assert host_feature_problem("bmi2") == "unsupported_host_feature_requirement"


@pytest.mark.parametrize("mutation", ("none", "mask", "new_entry", "placed_pool_entry", "wrong_declaration", "private_mask"))
def test_proof_covers_final_public_and_inherited_private_bytes(mutation):
    from scopt.formats.sc_records import ScRecord
    from scopt.passes.base import Patch
    from scopt.validate_sym.program import Program
    from scopt.validate_sym.tlb_index import checked_projections, missing_projections
    from tests.unit.test_helper_tail import _source_with_pool_call

    u, snap, layout, _ = captured_index()
    u.uid, u.pool, u.pool_end = "owner", (), len(u.code)
    snap.units, snap.unit = lambda: (u,), lambda uid: u
    old = u.code[:7]
    new = index_bytes(u.code, 0, -0x110)
    patch = Patch(u.uid, 0, old, new, "tlb_index_rorx", "index")
    source, *_ = _source_with_pool_call()
    rec = ScRecord.from_bytes(source.record).replace(tc_offset=256, tc_size=len(u.code))
    final = new + u.code[7:]
    public = SimpleNamespace(uid=u.uid, record=rec.to_bytes(), body=final)
    variant = SimpleNamespace(src_uid=u.uid, tc_offset=512, code=final)
    link = SimpleNamespace(rewritten={u.uid: (patch,)}, units=(public,), variants=(variant,), effective={u.uid: u})
    if mutation == "wrong_declaration":
        link.rewritten[u.uid] = (replace(patch, old_bytes=bytes(7)),)
    if mutation == "mask":
        public.body = final[:9] + bytes((final[9] ^ 1,)) + final[10:]
    if mutation == "private_mask":
        variant.code = final[:9] + bytes((final[9] ^ 1,)) + final[10:]
    if mutation == "new_entry":
        # A newly placed neighbor contains a jump to the old SHR boundary.
        at = 1024
        jump = b"\xe9" + (256 + 3 - at - 5).to_bytes(4, "little", signed=True)
        other = SimpleNamespace(uid="neighbor", body=jump, record=rec.replace(tc_offset=at, tc_size=5).to_bytes())
        link.units += (other,)
        link.effective[other.uid] = SimpleNamespace(pool_start=None, pool_end=5, pool=(), reloc=u.reloc)
    if mutation == "placed_pool_entry":
        target = snap.header.code_address + 256 + 3
        other = SimpleNamespace(uid="neighbor", body=target.to_bytes(8, "little"),
                                record=rec.replace(tc_offset=1024, tc_size=8).to_bytes())
        link.units += (other,)
        entry = SimpleNamespace(data0=0, slot_off=0, nlong=1)
        link.effective[other.uid] = SimpleNamespace(pool_start=0, pool_end=8, pool=(entry,), reloc=u.reloc)
    proofs = checked_projections(snap, link, layout)
    missing = missing_projections(snap, link, proofs)
    assert bool(missing) == (mutation != "none")
    if mutation == "none":
        assert len(proofs) == 2
        address = snap.header.code_address + 256
        program = Program("test", final, address, address, address + len(final), 0, None, ldst={0: object()})
        assert project_indices(program, u.uid, proofs).code == u.code
        assert project_indices(replace(program, code=final[:-1] + b"\x90"), u.uid, proofs).code == u.code[:-1] + b"\x90"
