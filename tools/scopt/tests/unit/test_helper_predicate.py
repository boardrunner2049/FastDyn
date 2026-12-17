"""Context folding across a native call and exact state at the shared successor."""
import ctypes
from dataclasses import replace
import mmap
import platform

import pytest

from scopt.decode.x86 import sweep
from scopt.model.native import InlineCall, NativeFrameBody
from scopt.validate_sym.helper_fixed_point import optimize_helpers
from scopt.validate_sym.native_helper_graph import _asm, _build, verify_helper_graph_splice_body
from scopt.validate_sym.native_inline import NativeInlineError
from tests.unit.test_native_helper_graph import _request


def _predicate():
    return _asm("lea eax,[rdi-12]; cmp eax,3; jbe yes; xor eax,eax; ret; yes: mov eax,1; ret")


def _caller():
    # Both arms record the leftover CALL word, the child result and flags
    # before altering flags. UD2 after RET makes whole-root closure fail.
    return _asm("sub rsp,8; call 0x100; test al,al; jne yes; mov ecx,10; jmp snap;"
                "yes: mov ecx,20; snap: mov rdx,[rsp-8]; mov [rsi],rdx; mov [rsi+8],rax;"
                "mov [rsi+16],rcx; mov [rsi+24],rdi; pushfq; pop rdx; mov [rsi+32],rdx;"
                "add rsp,8; ret; ud2")


@pytest.mark.skipif(platform.machine() != 'x86_64' or platform.system() != 'Linux', reason='native x86 fixture')
@pytest.mark.parametrize('value,expected', [(0, 10), (11, 10), (12, 20), (15, 20), (16, 10), (2**32 + 12, 20)])
def test_original_and_private_execution_agree_at_shared_successor(value, expected):
    root = NativeFrameBody(0x1000, _caller())
    child = NativeFrameBody(0x1100, _predicate())
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        address = ctypes.addressof(ctypes.c_char.from_buffer(page))
        request = replace(_request(root.code), target_abs=address)
        splice = _build(request, (root, child), selected_root=True, fixed_point_budget=4096,
                        caller_arguments=(('rdi', value),))
        assert splice.call_lowering.nested_calls_eliminated == 1
        assert splice.call_lowering.folded_branches == 2
        assert splice.call_lowering.shared_exits == 1
        assert splice.frame_chain == (child,)
        recovered = InlineCall.from_json(replace(request, splice=splice).to_json())
        verify_helper_graph_splice_body(recovered)
        with pytest.raises(NativeInlineError):
            verify_helper_graph_splice_body(replace(recovered, splice=replace(splice, frame_chain=())))

        page[:len(root.code)] = root.code
        page[256:256 + len(child.code)] = child.code
        page[512:512 + len(splice.code) + 1] = splice.code + b'\xc3'
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(address), ctypes.c_size_t(len(page)),
                                         mmap.PROT_READ | mmap.PROT_EXEC) == 0
        outputs = []
        for offset in (0, 512):
            values = (ctypes.c_uint64 * 5)()
            ctypes.CFUNCTYPE(None, ctypes.c_uint64, ctypes.POINTER(ctypes.c_uint64))(address + offset)(value, values)
            outputs.append(tuple(values))
        assert outputs[0] == outputs[1]
        saved_return = next(i.end for i in sweep(root.code, address) if i.is_call)
        assert outputs[1][:4] == (saved_return, int(expected == 20), expected, value)


@pytest.mark.parametrize('child,argument,range_folding', [
    (_predicate(), 'rsi', True),
    (_predicate(), 'rdi', False),
    (_asm('mov eax,[rdi]; test eax,eax; je zero; ret; zero: ret'), 'rdi', True),
    (_asm('mov eax,[rsp]; test eax,eax; je zero; ret; zero: ret'), 'rdi', True),
])
def test_unproven_predicate_keeps_original_call(child, argument, range_folding):
    root = NativeFrameBody(0x1000, _caller())
    with pytest.raises(NativeInlineError):
        _build(_request(root.code), (root, NativeFrameBody(0x1100, child)), selected_root=True,
               fixed_point_budget=4096, caller_arguments=((argument, 14),), range_folding=range_folding)


def test_signed_overflow_indexed_address_and_unknown_join():
    body = NativeFrameBody(0x1000, _asm("lea eax,[rdi+rsi*4-1]; cmp eax,1; jl small; mov ecx,0; ret;"
                                          "small: mov ecx,1; ret"))
    for rdi, rsi in ((0, 0), (2, 0), (1 << 31, 1), (2**64-1, 1)):
        facts = (('rdi', rdi), ('rsi', rsi))
        result = optimize_helpers((body,), 4096, facts)
        assert result.folded_branches == 1
        insns = sweep(result.bodies[0].code, body.address)
        signed = ctypes.c_int32(rdi + 4 * rsi - 1).value
        assert next(i.op_str for i in insns if i.mnemonic == 'mov') == f'ecx, {int(signed < 1)}'
    assert optimize_helpers((body,), 4096, (('rdi', 0),)).folded_branches == 0


def test_legacy_receipt_reproduces_original_range_encodings():
    # Frozen source and legacy encoding include widening both unsigned branches.
    root = NativeFrameBody(0x1000, bytes.fromhex(
        "8d870000ffff83f80376168d47f883f801760e31c083ff100f94c083e00131ffc3b801000000ebf3"))
    facts = (('rdi', 2),)
    result = optimize_helpers((root,), 4096, facts, range_folding=False)
    assert result.bodies[0].code == bytes.fromhex(
        "8d870000ffff83f8030f861a0000008d47f883f8010f860e00000031c083ff100f94c083e00131ffc3b801000000e9f0ffffff")
    # Earlier receipts have no range_folding field. Their verifier must take
    # the exact original lowering path after deserialization.
    req = _request(_predicate())
    splice = _build(req, (NativeFrameBody(req.elf_address, req.callee_code),), selected_root=True,
                    fixed_point_budget=4096, caller_arguments=facts, range_folding=False)
    doc = replace(req, splice=splice).to_json()
    assert 'range_folding' not in doc['splice']
    verify_helper_graph_splice_body(InlineCall.from_json(doc))
    doc['splice']['range_folding'] = 1
    with pytest.raises(ValueError):
        InlineCall.from_json(doc)
