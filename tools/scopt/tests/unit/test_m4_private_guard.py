"""Execute the private return guard against combinations of Cortex-M FP context."""
import ctypes
from dataclasses import replace
from itertools import product
import mmap
import platform
import struct

import pytest

from scopt.guard import GuardError, GuardOffsets, GuardTarget, M4FPContext, decode_guard, emit_guard


def machine_guard(page, offsets):
    address = ctypes.addressof(ctypes.c_char.from_buffer(page))
    off = 64
    # Preserve the SysV caller's RBP and supply the QEMU environment in RBP.
    page[:10] = b"\x55\x48\x89\xfd\xe8" + struct.pack("<i", off - 9) + b"\x5d"
    page[10] = 0xc3
    # Original lookup returns a code pointer. Its continuation returns zero.
    page[16:24] = b"\x48\x8d\x05\x01\x00\x00\x00\xc3"
    page[24:27] = b"\x31\xc0\xc3"
    struct.pack_into("<Q", page, 32, address + 16)
    target = GuardTarget(0x1234, 0, "GENERAL", registered=False)
    stub = emit_guard(stub_off=off, tail=bytes.fromhex("4889efff1500000000ffe0"), pool_slot_off=32,
                      lookup_helper_id=0, lookup_func=address + 16, tc_abs=address,
                      struct_abs=address, tb_ret_abs=0, kf=0, kf2=0, offsets=offsets,
                      targets=(target,), private_m4=True)
    page[off:stub.end] = stub.code
    decoded = decode_guard(page, off, tc_abs=address, struct_off=0, offsets=offsets, private_m4=True)
    assert decoded.pool_slot_off == 32 and decoded.vaddrs == (target.vaddr,)
    # Bind the tested success slot to a stand-in for the private continuation.
    page[stub.end:stub.end + 6] = bytes.fromhex("b801000000c3")
    field = stub.slots[0].field_off
    struct.pack_into("<i", page, field, stub.end - field - 4)
    return ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)(address)


@pytest.mark.skipif(platform.machine() != "x86_64" or platform.system() != "Linux",
                    reason="executes a QEMU x86-64 guard")
def test_private_guard_checks_live_cortex_m4_state():
    fp = M4FPContext(32, 36, 40, 44, 48)
    offsets = GuardOffsets(bp=0, thumb=8, condexec=12, flags=16, flags2=20, pc=28,
                           envlayout_id="fixture", m4_fp=fp)
    env = ctypes.create_string_buffer(64)
    struct.pack_into("<B", env, offsets.thumb, 1)
    struct.pack_into("<I", env, offsets.pc, 0x1234)
    with mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC) as page:
        guard = machine_guard(page, offsets)
        for secure, bank, lazy, auto, active, ltpsize in product(
                (0, 1), (0, 1), (0, 1), (0, 1), (0, 1), (0, 3, 4, 0xffffffff)):
            struct.pack_into("<IIIII", env, 32, secure, lazy | auto << 31, bank << 2, active << 2, ltpsize)
            expected = not (secure or bank or lazy or auto and not active or ltpsize >= 4)
            assert guard(env) == expected
        struct.pack_into("<IIIII", env, 32, 0, 0, 0, 0, 0)
        for pos, fmt, value in ((0, "Q", 1), (8, "B", 0), (12, "I", 1), (16, "I", 2),
                                (20, "Q", 4), (28, "I", 0)):
            before = struct.unpack_from("<" + fmt, env, pos)[0]
            struct.pack_into("<" + fmt, env, pos, value)
            assert not guard(env)
            struct.pack_into("<" + fmt, env, pos, before)


def test_m4_guards_require_private_bound_zero_fp_context():
    args = dict(stub_off=0, tail=bytes.fromhex("4889efff1500000000ffe0"), pool_slot_off=128,
                lookup_helper_id=0, lookup_func=0, tc_abs=0, struct_abs=0, tb_ret_abs=0, kf=0, kf2=0,
                targets=(GuardTarget(4, 0, "GENERAL", registered=False),), private_m4=True)
    with pytest.raises(GuardError):
        emit_guard(**args)
    bound = GuardOffsets(m4_fp=M4FPContext(32, 36, 40, 44, 48))
    for changes in (dict(kf2=8), dict(targets=(GuardTarget(4, 0, "GENERAL", registered=True),))):
        with pytest.raises(GuardError):
            emit_guard(**(args | changes), offsets=bound)
    stub = emit_guard(**args, offsets=bound)
    wrong_bank = replace(bound, m4_fp=replace(bound.m4_fp, control_s=100))
    for offsets in (GuardOffsets(), wrong_bank):
        with pytest.raises(GuardError):
            decode_guard(stub.code, 0, tc_abs=0, struct_off=0, offsets=offsets, private_m4=True)
