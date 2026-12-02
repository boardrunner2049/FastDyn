"""Hot-site root lowering and receipt checks using ordinary SysV x86-64 code."""

import ctypes
from dataclasses import replace
import mmap
import platform
from types import SimpleNamespace

import pytest

from scopt.decode.x86 import sweep
from scopt.importer.native_callee import NativeCalleeResolver
from scopt.model.native import InlineCall, NativeFrameBody
from scopt.validate_sym.native_helper_graph import _build, verify_helper_graph_splice_body
from scopt.validate_sym.native_inline import NativeInlineError
from tests.unit.test_native_helper_graph import _request


def test_selected_root_folds_immediate_leaf_and_retains_branch_continuations():
    # xor eax,eax; test edi,edi; je ret; call child; add eax,1; ret
    root = NativeFrameBody(0x1000, bytes.fromhex("31c0 85ff 7408 e8f5000000 83c001 c3"))
    child = NativeFrameBody(0x1100, bytes.fromhex("b82a000000 c3"))
    cold = NativeFrameBody(0x1200, bytes.fromhex("b877777777 c3"))
    request = _request(root.code)
    splice = _build(request, (root, child, cold), selected_root=True)
    instructions = sweep(splice.code, 0)
    assert splice.frame_chain == (child,)
    assert not any(i.is_call or i.is_ret for i in instructions)
    assert bytes.fromhex("b82a000000 83c001") in splice.code
    branch = next(i for i in instructions if i.mnemonic == "je")
    assert branch.branch_target == next(i.end for i in instructions if i.mnemonic == "add")
    assert splice.call_lowering.nested_calls_eliminated == 1
    assert splice.call_lowering.nested_calls_retained == 0
    assert splice.call_lowering.copied_body_instances == 2
    recovered = InlineCall.from_json(replace(request, splice=splice).to_json())
    verify_helper_graph_splice_body(recovered)


@pytest.mark.parametrize("child", [
    "488b0424 c3",        # Reads return slot
    "e8fbffffff c3",      # Self-recursive call
    "e8fb000000 c3",      # An additional call depth
    "e2fe c3",            # LOOP rel8 needs rebasing
])
def test_selected_root_declines_unmodeled_children(child):
    root = NativeFrameBody(0x1000, bytes.fromhex("e8fb000000 83c001 c3"))
    graph = (root, NativeFrameBody(0x1100, bytes.fromhex(child)))
    with pytest.raises(NativeInlineError, match="root requires"):
        _build(_request(root.code), graph, selected_root=True)


def test_selected_tail_wrapper_receipt_reports_shared_call():
    root = NativeFrameBody(0x1000, bytes.fromhex("4883ef04 e9f7000000"))
    child = NativeFrameBody(0x1100, bytes.fromhex("488b0424 c3"))
    splice = _build(_request(root.code), (root, child), selected_root=True)
    instructions = sweep(splice.code, 0)
    assert sum(i.is_call for i in instructions) == 1
    assert splice.frame_chain == ()
    assert splice.call_lowering.root_transfer == "shared-wrapper"
    assert splice.call_lowering.wrapper_calls_introduced == 1
    assert splice.call_lowering.nested_calls_eliminated == 0


@pytest.mark.skipif(platform.machine() != "x86_64" or platform.system() != "Linux",
                    reason="executes native SysV x86-64 code")
def test_selected_branch_and_tail_match_native_calls():
    child = NativeFrameBody(0x1100, bytes.fromhex("8d4703 c3"))   # x + 3
    roots = [("31c0 85ff 7408 e8f5000000 83c001 c3", (0, 9)),  # x ? child(x)+1 : 0
             ("83c701 e9f8000000", (4, 9))]                    # tail child(x+1)
    for source, expected in roots:
        root = NativeFrameBody(0x1000, bytes.fromhex(source))
        splice = _build(_request(root.code), (root, child), selected_root=True)
        assert not any(i.is_call or i.is_ret for i in sweep(splice.code, 0))
        with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
            base = ctypes.addressof(ctypes.c_char.from_buffer(page))
            page[:len(root.code)] = root.code
            page[256:256 + len(child.code)] = child.code
            page[512:513 + len(splice.code)] = splice.code + b"\xc3"
            assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(base), ctypes.c_size_t(len(page)),
                                              mmap.PROT_READ | mmap.PROT_EXEC) == 0
            func = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)
            for arg, result in zip((0, 5), expected, strict=True):
                assert func(base)(arg) == func(base + 512)(arg) == result


def test_selected_discovery_stops_after_direct_children(monkeypatch):
    resolver = NativeCalleeResolver(None, None, {}, "capture", immediate_helpers=True)
    image = SimpleNamespace(symbols=SimpleNamespace(
        lookup=lambda addr: ("f", 0),
        bounded_function=lambda name, addr: SimpleNamespace(size=6)))
    seen = []
    def read(image, mapping, bias, addr, size):
        seen.append(addr)
        return bytes.fromhex("e8fb000000 c3")
    monkeypatch.setattr(resolver, "_text_bytes", read)
    children = resolver._helper_graph(image, SimpleNamespace(path="qemu"), 0, 0x1000,
                                      bytes.fromhex("e8fb000000 c3"))
    assert seen == [0x1100] and [b.address for b in children] == [0x1100]


def test_exhaustive_graph_records_retained_nested_calls():
    root = NativeFrameBody(0x1000, bytes.fromhex("e8fb000000 83c001 c3"))
    child = NativeFrameBody(0x1100, bytes.fromhex("b82a000000 c3"))
    splice = _build(_request(root.code), (root, child))
    assert splice.call_lowering.root_transfer == "synthetic-return"
    assert splice.call_lowering.nested_calls_retained == 1
    assert splice.call_lowering.nested_calls_eliminated == 0


@pytest.mark.skipif(platform.machine() != "x86_64" or platform.system() != "Linux",
                    reason="executes a native scalar arithmetic fixture")
def test_scalar_tail_uses_native_fast_path_and_preserves_cold_status_updates():
    from scopt.validate_sym.selected_helper import selected_frame_chain

    from scopt.validate_sym.native_helper_graph import _asm

    # Match QEMU's SysV signature: two float32 bit patterns and a status
    # pointer. A negative input or negative sum takes the status-writing path.
    root = NativeFrameBody(0x1000, bytes.fromhex("e9fb000000"))
    child = NativeFrameBody(0x1100, _asm(
        "test edi,edi; js slow; movd xmm0,edi; movd xmm1,esi; addss xmm0,xmm1; "
        "movd eax,xmm0; test eax,eax; js slow; ret; "
        "slow: jmp 0x200"))
    slow = _asm("or dword ptr [rdx],1; mov eax,edi; ret")
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        base = ctypes.addressof(ctypes.c_char.from_buffer(page))
        request = replace(_request(root.code), target_abs=base, symbol="helper_vfp_adds")
        splice = _build(request, (root, child), selected_root=True, scalar_tail=True)
        assert splice.call_lowering.root_transfer == "scalar-fp-fallthrough"
        assert splice.call_lowering.wrapper_calls_introduced == 1
        assert splice.frame_chain == (child,)
        legacy = _build(request, (root, child), selected_root=True)
        assert selected_frame_chain(replace(request, splice=legacy), (child,)) == ()
        assert selected_frame_chain(replace(request, splice=splice), (child,)) == (child,)
        page[:len(root.code)] = root.code
        page[256:256 + len(child.code)] = child.code
        page[768:768 + len(slow)] = slow
        # Match the stack alignment at the original call inside its TCG caller.
        candidate = bytes.fromhex("4883ec08") + splice.code + bytes.fromhex("4883c408 c3")
        page[1024:1024 + len(candidate)] = candidate
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(base), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        func = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                                ctypes.POINTER(ctypes.c_int))
        for a, b, expected in ((0x40600000, 0x3fa00000, (0x40980000, 8)),  # 3.5 + 1.25
                               (0xbf800000, 0x3f800000, (0xbf800000, 9)),  # early fallback
                               (0x3f800000, 0xc0000000, (0x3f800000, 9))):  # late fallback
            for addr in (base, base + 1024):
                status = ctypes.c_int(8)
                assert (func(addr)(a, b, ctypes.byref(status)), status.value) == expected


@pytest.mark.parametrize("before_guard", ["89f7", "4189fb", "8912"])
def test_scalar_fallback_requires_original_arguments_free_scratch_and_unmodified_status(before_guard):
    # Mutating EDI, using the reserved R11, or writing [RDX] before a fallback
    # makes replay from the original scalar C entry unavailable.
    root = NativeFrameBody(0x1000, bytes.fromhex("e9fb000000"))
    child = NativeFrameBody(0x1100, bytes.fromhex(before_guard + " 85ff 7805 f30f58c1 c3 e9f2010000"))
    request = replace(_request(root.code), symbol="helper_vfp_adds")
    splice = _build(request, (root, child), selected_root=True, scalar_tail=True)
    assert splice.call_lowering.root_transfer == "shared-wrapper"
    assert not splice.frame_chain
