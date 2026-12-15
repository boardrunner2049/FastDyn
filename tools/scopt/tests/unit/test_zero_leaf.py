from dataclasses import replace

import pytest

from scopt.model.native import InlineCall, NativeFrameBody
from scopt.validate_sym.native_helper_graph import (
    prepare_helper_graph_splice, verify_helper_graph_splice, verify_helper_graph_splice_body,
)
from scopt.validate_sym.native_inline import NativeInlineError
from scopt.validate_sym.zero_leaf import zero_leaf_recipe
from tests.unit.test_helper_argument_splice import compile_site


# mov eax,esi; bswap eax; shl eax,4; and eax,0xf0f0f0f0; lea edx,[rax+rax];
# or eax,edx; xor edx,edx; xor esi,esi; ret
LEAF = bytes.fromhex("89f0 0fc8 c1e004 25f0f0f0f0 8d1400 09d0 31d2 31f6 c3")


def test_requires_each_input_and_preserves_register_and_flag_outputs():
    assert zero_leaf_recipe(LEAF) == ({"rsi"}, bytes.fromhex("b800000000 31d2 31f6 c3"))
    # lea edx,[rax+rdi] needs both complete GPRs zero at entry.
    assert zero_leaf_recipe(LEAF.replace(bytes.fromhex("8d1400"), bytes.fromhex("8d1438")))[0] == {"rsi", "rdi"}
    # REX.R and REX.B address the extended volatile registers.
    code = bytes.fromhex("4489c8 410fc9 4409c8 410fc9 4409c8 4531c9 c3")
    assert zero_leaf_recipe(code) == ({"r9"}, bytes.fromhex("b800000000 4531c9 c3"))


@pytest.mark.parametrize("prefix", ["8b06", "8906", "4801f0", "6689f0", "8d4604", "8d0424",
                                    "11f0", "75fe", "e800000000", "0f0b", "c3", "f089f0"])
def test_refuses_memory_control_flags_inputs_partial_registers_and_invalid_bytes(prefix):
    assert zero_leaf_recipe(bytes.fromhex(prefix) + LEAF) is None


def test_requires_clear_at_return_and_complete_decoding():
    assert zero_leaf_recipe(LEAF[:-5] + b"\xc3") is None
    assert zero_leaf_recipe(LEAF[:-1] + bytes.fromhex("0f 31d2 c3")) is None


@pytest.mark.parametrize("value", [0, 1])
def test_certificate_round_trip_and_call_site_replay(value):
    unit, req, base = compile_site(value)
    req = replace(req, callee_code=LEAF, splice=None)
    graph = (NativeFrameBody(req.elf_address, LEAF),)
    common = {"selected_root": True, "fixed_point_budget": 4096}
    older = prepare_helper_graph_splice(unit, req, base, graph, specialize_arguments=True, **common)
    verify_helper_graph_splice(unit, replace(req, splice=older), base)
    assert "fold_zero_leaf" not in older.to_json()
    splice = prepare_helper_graph_splice(unit, req, base, graph, fold_zero_leaf=True, **common)
    assert splice.fold_zero_leaf is (value == 0)
    request = InlineCall.from_json(replace(req, splice=splice).to_json())
    verify_helper_graph_splice_body(request)
    verify_helper_graph_splice(unit, request, base)
    if value == 0:
        assert splice.call_lowering.stop_reason == "constant_leaf"
        invalid = replace(request, splice=replace(request.splice, caller_arguments=(("rsi", 1),)))
        with pytest.raises(NativeInlineError):
            verify_helper_graph_splice_body(invalid)
        corrupted = replace(request, splice=replace(request.splice, code=b"\x90" + request.splice.code[1:]))
        with pytest.raises(NativeInlineError):
            verify_helper_graph_splice_body(corrupted)
        other, _, _ = compile_site(1)
        with pytest.raises(NativeInlineError):
            verify_helper_graph_splice(other, replace(request, unit_hash=other.content_hash), base)


def test_native_register_and_flag_state_with_varied_scratch_inputs():
    import ctypes
    import mmap
    import platform
    from tests.unit.test_selected_frame import _asm

    if platform.machine() != "x86_64" or platform.system() != "Linux":
        pytest.skip("native x86-64 fixture")
    _, folded = zero_leaf_recipe(LEAF)
    # RDI points to the result array, RSI is the proved zero, and RDX is the seed.
    # Preserve the pointer and vary all scratch registers that the body touches.
    enter = _asm("mov r10,rdi; mov rax,rdx; mov rdi,rdx; cmp rax,1")
    leave = _asm("mov [r10],rax; mov [r10+8],rdx; mov [r10+16],rsi; mov [r10+24],rdi; "
                 "pushfq; pop qword ptr [r10+32]; ret")
    signature = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_uint64), ctypes.c_uint64, ctypes.c_uint64)
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        for location, body in ((0, LEAF), (1024, folded)):
            wrapper = enter + body[:-1] + leave
            page[location:location + len(wrapper)] = wrapper
        address = ctypes.addressof(ctypes.c_char.from_buffer(page))
        libc = ctypes.CDLL(None)
        assert libc.mprotect(ctypes.c_void_p(address), ctypes.c_size_t(len(page)),
                             mmap.PROT_READ | mmap.PROT_EXEC) == 0
        for seed in (0, 1, 0x80000000, 2**64 - 1):
            left, right = (ctypes.c_uint64 * 5)(), (ctypes.c_uint64 * 5)()
            signature(address)(left, 0, seed)
            signature(address + 1024)(right, 0, seed)
            assert left[:] == right[:]
            assert left[:4] == [0, 0, 0, seed]
