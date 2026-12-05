"""Inlining must expose simplification which makes another call inlineable."""
from __future__ import annotations

from dataclasses import replace
import ctypes
import mmap
import platform

import pytest

from scopt.decode.x86 import sweep
from scopt.model.native import InlineCall, NativeFrameBody
from scopt.validate_sym.helper_fixed_point import optimize_helpers
from scopt.validate_sym.native_helper_graph import _asm, _build, verify_helper_graph_splice_body
from scopt.validate_sym.native_inline import NativeInlineError
from tests.unit.test_native_helper_graph import _request


def graph():
    # The unresolved slow call prevents closure until a constant return from
    # the grandchild eliminates the branch. Only then can the root inline it.
    return (NativeFrameBody(0x1000, _asm('call 0x100; add eax,7; ret')),
            NativeFrameBody(0x1100, _asm('call 0x100; test eax,eax; jne slow; mov eax,35; ret; slow: call 0x300; ret')),
            NativeFrameBody(0x1200, _asm('xor eax,eax; ret')))


def test_fixed_point_requires_inline_then_fold_then_new_inline():
    bodies = graph()
    with pytest.raises(NativeInlineError):
        _build(_request(bodies[0].code), bodies, selected_root=True)
    result = optimize_helpers(bodies, 4096)
    assert result.rounds >= 3
    assert result.inlined_calls == 2
    assert result.folded_branches == 1
    assert result.stop_reason == 'fixed_point'
    assert not any(i.is_call for i in sweep(result.bodies[0].code, 0x1000))
    request = _request(bodies[0].code)
    splice = _build(request, bodies, selected_root=True, fixed_point_budget=4096)
    assert splice.call_lowering.optimization_rounds == result.rounds
    recovered = InlineCall.from_json(replace(request, splice=splice).to_json())
    verify_helper_graph_splice_body(recovered)
    with pytest.raises(NativeInlineError):
        verify_helper_graph_splice_body(replace(recovered, splice=replace(recovered.splice, code=b'\x90')))


@pytest.mark.skipif(platform.machine() != 'x86_64' or platform.system() != 'Linux', reason='native x86 fixture')
def test_expanded_code_returns_expected_native_value():
    bodies = graph()
    splice = _build(_request(bodies[0].code), bodies, selected_root=True, fixed_point_budget=4096)
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        code = splice.code + b'\xc3'
        for body in bodies:
            offset = body.address - bodies[0].address
            page[offset:offset + len(body.code)] = body.code
        page[2048:2048 + len(code)] = code
        address = ctypes.addressof(ctypes.c_char.from_buffer(page))
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(address), ctypes.c_size_t(len(page)), mmap.PROT_READ | mmap.PROT_EXEC) == 0
        assert ctypes.CFUNCTYPE(ctypes.c_uint32)(address)() == 42
        assert ctypes.CFUNCTYPE(ctypes.c_uint32)(address + 2048)() == 42


def test_budget_and_recursive_graph_stop_without_depth_counter():
    root = NativeFrameBody(0x1000, _asm('call 0x100; ret'))
    child = NativeFrameBody(0x1100, _asm('mov eax,1; mov ecx,2; mov edx,3; ret'))
    result = optimize_helpers((root, child), 1)
    assert result.stop_reason == 'growth_budget'
    assert result.bodies[0] == root
    recursive = NativeFrameBody(0x1000, _asm('call 0; ret'))
    result = optimize_helpers((recursive,), 4096)
    assert result.stop_reason == 'fixed_point'
    assert result.inlined_calls == 0


@pytest.mark.parametrize('barrier', ['call 0x300', 'mov eax,edi', 'mov al,1'])
def test_unknown_calls_and_partial_register_writes_kill_constants(barrier):
    body = NativeFrameBody(0x1000, _asm(f'xor eax,eax; {barrier}; test eax,eax; jne out; mov eax,3; out: ret'))
    result = optimize_helpers((body,), 4096)
    assert result.folded_branches == 0


def test_unknown_join_does_not_inherit_linear_predecessor_constant():
    body = NativeFrameBody(0x1000, _asm('test edi,edi; je join; xor eax,eax; join: test eax,eax; jne out; mov eax,3; out: ret'))
    assert optimize_helpers((body,), 4096).folded_branches == 0


def test_arithmetic_constants_and_dead_register_moves_are_resimplified():
    body = NativeFrameBody(0x1000, _asm('mov eax,7; mov eax,7; sub eax,7; jne slow; mov eax,42; ret; slow: call 0x300; ret'))
    result = optimize_helpers((body,), 4096)
    assert result.folded_branches == 1
    instructions = sweep(result.bodies[0].code, body.address)
    assert not any(i.is_call for i in instructions)
    assert sum(i.mnemonic == 'mov' for i in instructions) == 2


def test_zero_extension_is_not_removed_as_a_redundant_partial_move():
    body = NativeFrameBody(0x1000, _asm('movabs rax,0x100000007; mov eax,7; ret'))
    result = optimize_helpers((body,), 4096)
    assert result.bodies[0].code == body.code


def test_indirect_call_barrier_does_not_disable_optimization_of_other_calls():
    root = NativeFrameBody(0x1000, _asm('push rbp; mov rbp,rsp; call rdi; call 0x100; test eax,eax; jne slow; mov eax,42; leave; ret; slow: call 0x300; leave; ret'))
    leaf = NativeFrameBody(0x1100, _asm('xor eax,eax; ret'))
    result = optimize_helpers((root, leaf), 4096)
    assert result.stop_reason == 'fixed_point'
    assert result.inlined_calls == result.folded_branches == 1
    calls = [i for i in sweep(result.bodies[0].code, root.address) if i.is_call]
    assert len(calls) == 1 and calls[0].branch_target is None
    assert optimize_helpers(result.bodies, 4096).bodies == result.bodies
