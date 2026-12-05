"""Execute selected root copies with nontrivial SysV stack frames."""

from __future__ import annotations

import ctypes
from dataclasses import replace
import mmap
import platform
from types import SimpleNamespace

import pytest

from scopt.decode.x86 import sweep
from scopt.model.native import InlineCall, NativeFrameBody
from scopt.passes.host_inline_graph import HostInlineGraph
from scopt.validate_sym.native_helper_graph import _asm, _build, verify_helper_graph_splice_body
from scopt.validate_sym.native_inline import NativeInlineError
from tests.unit.test_native_helper_graph import _request


def _splice(source: bytes, target: int, *, budget: int = 65536):
    request = replace(_request(source), target_abs=target)
    splice = _build(request, (NativeFrameBody(0x1000, source),), selected_root=True,
                    preserve_root_frame=True, fixed_point_budget=budget)
    assert splice.call_lowering.root_transfer == "selected-frame"
    recovered = InlineCall.from_json(replace(request, splice=splice).to_json())
    verify_helper_graph_splice_body(recovered)
    return splice


def test_frame_policy_is_explicit_and_certificate_bound():
    source = _asm("push rbp; mov rbp,rsp; sub rsp,32; mov eax,[rbp+16]; leave; ret")
    with pytest.raises(NativeInlineError, match="root requires"):
        _build(_request(source), (NativeFrameBody(0x1000, source),), selected_root=True)
    splice = _splice(source, 0x555550001000)
    assert splice.code[:3] == bytes.fromhex("4c8d1d")  # continuation LEA
    assert splice.code[7:9] == bytes.fromhex("4153")   # return-slot PUSH
    assert not any(i.is_call for i in sweep(splice.code, 0))
    request = replace(_request(source), splice=replace(splice, preserve_root_frame=False))
    with pytest.raises(NativeInlineError):
        verify_helper_graph_splice_body(request)
    record = replace(_request(source), splice=splice).to_json()
    record["splice"]["selected_root"] = False
    with pytest.raises(ValueError, match="preserved root frame"):
        InlineCall.from_json(record)


def test_selected_frames_refuse_memory_slow_helpers_requiring_original_fault_pc():
    binding = SimpleNamespace(call=SimpleNamespace(call_class="ldst_slow"))
    refusal = HostInlineGraph()._policy_refusal(binding, {"trusted_selected_root": True})
    assert refusal[0] == "unsupported_recovery"
    assert "fault-PC" in refusal[1]
    assert HostInlineGraph()._policy_refusal(binding, {}) is None  # legacy graph policy


def test_expanded_frame_emits_the_fixed_point_instead_of_original_extent():
    root = NativeFrameBody(0x1000, _asm("push rbp; mov rbp,rsp; call 0x100; leave; ret"))
    child = NativeFrameBody(0x1100, _asm("add eax,edi; " * 20 + "ret"))
    request = _request(root.code)
    splice = _build(request, (root, child), selected_root=True,
                    preserve_root_frame=True, fixed_point_budget=65536)
    assert splice.call_lowering.stop_reason == "fixed_point"
    assert splice.call_lowering.nested_calls_eliminated == 1
    assert splice.call_lowering.nested_calls_retained == 0
    assert not any(i.is_call for i in sweep(splice.code, 0))
    verify_helper_graph_splice_body(replace(request, splice=splice))


def test_frame_receipt_excludes_optimizations_only_applied_to_shared_children():
    from scopt.validate_sym.helper_fixed_point import optimize_helpers

    root = NativeFrameBody(0x1000, _asm("push rbp; mov rbp,rsp; call rdi; leave; ret"))
    child = NativeFrameBody(0x1100, _asm("call 0x100; test eax,eax; jne other; "
                                      "mov eax,7; ret; other: mov eax,9; ret"))
    leaf = NativeFrameBody(0x1200, _asm("xor eax,eax; ret"))
    graph = (root, child, leaf)
    optimized = optimize_helpers(graph, 65536)
    assert optimized.inlined_calls == 1 and optimized.folded_branches == 1
    assert optimized.root_inlined_calls == optimized.root_folded_branches == 0
    splice = _build(_request(root.code), graph, selected_root=True,
                    preserve_root_frame=True, fixed_point_budget=65536)
    assert splice.call_lowering.root_transfer == "selected-frame"
    assert splice.call_lowering.nested_calls_retained == 1
    assert splice.call_lowering.nested_calls_eliminated == splice.call_lowering.folded_branches == 0
    verify_helper_graph_splice_body(replace(_request(root.code), splice=splice))


_NATIVE = pytest.mark.skipif(platform.machine() != "x86_64" or platform.system() != "Linux",
                            reason="executes SysV x86-64 fixture code")


@_NATIVE
@pytest.mark.parametrize("source,child,args,expected", [
    # Saved frame pointer, callee-saved register, locals, nested alignment
    # observer and two separate epilogues.
    ("push rbp; mov rbp,rsp; push rbx; sub rsp,24; mov ebx,edi; "
     "mov [rbp-16],edi; test edi,edi; js early; call 0x100; cmp eax,8; jne bad; "
     "mov eax,[rbp-16]; add eax,7; add rsp,24; pop rbx; leave; ret; "
     "early: mov eax,3; add rsp,24; pop rbx; leave; ret; "
     "bad: ud2", "mov rax,rsp; and eax,15; ret", (9, 0), 16),
    ("push rbp; mov rbp,rsp; sub rsp,32; mov rax,rdi; add rax,15; "
     "and rax,-16; sub rsp,rax; mov [rsp],rsi; mov rax,[rsp]; leave; ret",
     "ret", (513, 77), 77),
    # Register-indirect nested call, with an independently retained local.
    ("push rbp; mov rbp,rsp; sub rsp,16; mov [rbp-8],rsi; call rdi; "
     "add rax,[rbp-8]; leave; ret", "lea rax,[rsi+3]; ret", (None, 11), 25),
    # Frame-local data plus an absolute rewrite of a RIP-relative global.
    ("push rbp; mov rbp,rsp; mov eax,dword ptr [rip+0x3f6]; pop rbp; ret",
     "ret", (0, 0), 37),
])
def test_preserved_frames_match_original_calls(source, child, args, expected):
    root = _asm(source)
    nested = _asm(child)
    with mmap.mmap(-1, mmap.PAGESIZE * 2, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        base = ctypes.addressof(ctypes.c_char.from_buffer(page))
        splice = _splice(root, base)
        # Both wrappers enter with SysV alignment and otherwise identical
        # incoming stack state; only the direct helper CALL is replaced.
        original = _asm("sub rsp,8; call -0x800; add rsp,8; ret")
        candidate = bytes.fromhex("4883ec08") + splice.code + bytes.fromhex("4883c408 c3")
        page[:len(root)] = root
        page[0x100:0x100 + len(nested)] = nested
        page[0x400:0x404] = (37).to_bytes(4, "little")
        page[0x800:0x800 + len(original)] = original
        page[0x1000:0x1000 + len(candidate)] = candidate
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(base), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        function = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64)
        values = tuple(base + 0x100 if value is None else value for value in args)
        assert function(base + 0x800)(*values) == expected
        assert function(base + 0x1000)(*values) == expected
        if "early:" in source:
            assert function(base + 0x800)((1 << 64) - 1, 0) == 3
            assert function(base + 0x1000)((1 << 64) - 1, 0) == 3


@_NATIVE
def test_stack_passed_argument_keeps_its_position_under_the_copied_frame():
    root = _asm("push rbp; mov rbp,rsp; mov rax,[rbp+16]; add rax,rdi; leave; ret")
    with mmap.mmap(-1, mmap.PAGESIZE * 2, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        base = ctypes.addressof(ctypes.c_char.from_buffer(page))
        splice = _splice(root, base)
        original = _asm("push qword ptr [rsp+8]; call -0x800; add rsp,8; ret")
        candidate = bytes.fromhex("ff742408") + splice.code + bytes.fromhex("4883c408 c3")
        page[:len(root)] = root
        page[0x800:0x800 + len(original)] = original
        page[0x1000:0x1000 + len(candidate)] = candidate
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(base), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        function = ctypes.CFUNCTYPE(ctypes.c_uint64, *([ctypes.c_uint64] * 7))
        for address in (base + 0x800, base + 0x1000):
            assert function(address)(7, 1, 2, 3, 4, 5, 100) == 107


@_NATIVE
def test_return_slot_contains_the_actual_relocated_continuation():
    root = _asm("mov rax,[rsp]; ret")
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        base = ctypes.addressof(ctypes.c_char.from_buffer(page))
        splice = _splice(root, base)
        candidate = bytes.fromhex("4883ec08") + splice.code + bytes.fromhex("4883c408 c3")
        page[:len(root)] = root
        page[0x200:0x200 + len(candidate)] = candidate
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(base), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        function = ctypes.CFUNCTYPE(ctypes.c_uint64)
        assert function(base + 0x200)() == base + 0x200 + 4 + len(splice.code)


@_NATIVE
def test_root_ret_honors_a_modified_return_slot():
    # Skip two bytes at the actual continuation. Replacing RET with an
    # unconditional jump would silently lose this observable stack behavior.
    root = _asm("add qword ptr [rsp],2; mov eax,42; ret")
    with mmap.mmap(-1, mmap.PAGESIZE * 2, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        base = ctypes.addressof(ctypes.c_char.from_buffer(page))
        splice = _splice(root, base)
        original = _asm("sub rsp,8; call -0x800; ud2; add rsp,8; ret")
        candidate = bytes.fromhex("4883ec08") + splice.code + bytes.fromhex("0f0b 4883c408 c3")
        page[:len(root)] = root
        page[0x800:0x800 + len(original)] = original
        page[0x1000:0x1000 + len(candidate)] = candidate
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(base), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        function = ctypes.CFUNCTYPE(ctypes.c_uint64)
        assert function(base + 0x800)() == function(base + 0x1000)() == 42


def test_preserved_frame_does_not_silently_accept_unknown_relative_control():
    root = _asm("push rbp; mov rbp,rsp; loop label; label: leave; ret")
    with pytest.raises(NativeInlineError, match="cannot widen"):
        _splice(root, 0x555550001000)


@_NATIVE
def test_grown_fixed_point_keeps_shared_call_target_inside_synthetic_extent():
    from scopt.validate_sym.helper_fixed_point import optimize_helpers

    # Expansion grows across the original external function at +0x40.
    # Its CALL must still reach shared source code, not a copied instruction
    # with a coincidentally equal synthetic address.
    root = NativeFrameBody(0x1000, _asm(
        "push rbp; mov rbp,rsp; call 0x100; call 0x40; leave; ret"))
    child = NativeFrameBody(0x1100, _asm("mov eax,1; " + "add eax,1; " * 40 + "ret"))
    graph = (root, child)
    result = optimize_helpers(graph, 65536)
    assert len(result.bodies[0].code) > 0x40
    assert result.stop_reason == "fixed_point"
    again = optimize_helpers(result.bodies, 65536)
    assert again.bodies == result.bodies
    assert again.inlined_calls == again.folded_branches == 0
    with mmap.mmap(-1, mmap.PAGESIZE * 2, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        base = ctypes.addressof(ctypes.c_char.from_buffer(page))
        request = replace(_request(root.code), target_abs=base)
        splice = _build(request, graph, selected_root=True,
                        preserve_root_frame=True, fixed_point_budget=65536)
        verify_helper_graph_splice_body(replace(request, splice=splice))
        assert splice.call_lowering.stop_reason == "fixed_point"
        assert splice.call_lowering.nested_calls_eliminated == 1
        assert splice.call_lowering.nested_calls_retained == 1
        assert (base + 0x40).to_bytes(8, "little") in splice.code
        external = _asm("add eax,1; ret")
        original = _asm("sub rsp,8; call -0x800; add rsp,8; ret")
        candidate = bytes.fromhex("4883ec08") + splice.code + bytes.fromhex("4883c408 c3")
        page[:len(root.code)] = root.code
        page[0x40:0x40 + len(external)] = external
        page[0x100:0x100 + len(child.code)] = child.code
        page[0x800:0x800 + len(original)] = original
        page[0x1000:0x1000 + len(candidate)] = candidate
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(base), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        call = ctypes.CFUNCTYPE(ctypes.c_uint32)
        assert call(base + 0x800)() == call(base + 0x1000)() == 42


def test_framed_root_repeats_inline_specialize_cleanup_until_stable():
    from scopt.validate_sym.helper_fixed_point import optimize_helpers

    graph = (
        NativeFrameBody(0x1000, _asm("push rbp; mov rbp,rsp; call 0x100; add eax,7; leave; ret")),
        NativeFrameBody(0x1100, _asm("call 0x100; test eax,eax; jne slow; mov eax,35; ret; slow: call 0x300; ret")),
        NativeFrameBody(0x1200, _asm("xor eax,eax; ret")),
    )
    result = optimize_helpers(graph, 65536)
    assert result.rounds >= 3
    assert result.inlined_calls == 2 and result.folded_branches == 1
    assert optimize_helpers(result.bodies, 65536).bodies == result.bodies
    request = _request(graph[0].code)
    splice = _build(request, graph, selected_root=True,
                    preserve_root_frame=True, fixed_point_budget=65536)
    assert splice.call_lowering.stop_reason == "fixed_point"
    assert splice.call_lowering.optimization_rounds == result.rounds
    assert not any(i.is_call for i in sweep(splice.code, 0))
    verify_helper_graph_splice_body(replace(request, splice=splice))


@_NATIVE
def test_fixed_point_preserves_rip_data_when_growth_crosses_its_address():
    from scopt.validate_sym.helper_fixed_point import optimize_helpers

    # Original RIP memory address is +0x40, outside the original short root
    # but inside its expanded synthetic extent. It must remain shared data.
    root = NativeFrameBody(0x1000, _asm(
        "push rbp; mov rbp,rsp; call 0x100; add eax,[rip+0x31]; leave; ret"))
    child = NativeFrameBody(0x1100, _asm("mov eax,1; " + "add eax,1; " * 40 + "ret"))
    graph = (root, child)
    original_rip = next(i.rip_target for i in sweep(root.code, root.address) if i.rip_target is not None)
    result = optimize_helpers(graph, 65536)
    assert result.inlined_calls == 1 and result.stop_reason == "fixed_point"
    assert len(result.bodies[0].code) > original_rip - root.address
    assert next(i.rip_target for i in sweep(result.bodies[0].code, root.address)
                if i.rip_target is not None) == original_rip
    assert optimize_helpers(result.bodies, 65536).bodies == result.bodies
    with mmap.mmap(-1, mmap.PAGESIZE * 2, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        base = ctypes.addressof(ctypes.c_char.from_buffer(page))
        request = replace(_request(root.code), target_abs=base)
        splice = _build(request, graph, selected_root=True,
                        preserve_root_frame=True, fixed_point_budget=65536)
        verify_helper_graph_splice_body(replace(request, splice=splice))
        assert splice.call_lowering.nested_calls_eliminated == 1
        original = _asm("sub rsp,8; call -0x800; add rsp,8; ret")
        candidate = bytes.fromhex("4883ec08") + splice.code + bytes.fromhex("4883c408 c3")
        page[:len(root.code)] = root.code
        off = original_rip - root.address
        page[off:off+4] = (1).to_bytes(4, 'little')
        page[0x100:0x100 + len(child.code)] = child.code
        page[0x800:0x800 + len(original)] = original
        page[0x1000:0x1000 + len(candidate)] = candidate
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(base), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        call = ctypes.CFUNCTYPE(ctypes.c_uint32)
        assert call(base + 0x800)() == call(base + 0x1000)() == 42
