"""Check helper entry facts against native x86-64 execution and CFG barriers."""
import ctypes
import mmap
import platform

import pytest

from scopt.model.native import NativeFrameBody
from scopt.validate_sym.helper_fixed_point import optimize_helpers
from scopt.validate_sym.native_helper_graph import _asm


def _root(assembly):
    return NativeFrameBody(0x1000, _asm(assembly))


@pytest.mark.skipif(platform.system() != "Linux" or platform.machine() != "x86_64",
                    reason="native x86-64 SysV ABI")
@pytest.mark.parametrize("arg,answer", [(0, 7), (0x100, 99), (1, 7)])
def test_two_callers_get_different_native_bodies(arg, answer):
    root = _root("mov rax,rdi; test ah,ah; jne nz; mov eax,7; ret; nz: mov eax,99; ret")
    ordinary = optimize_helpers((root,), 4096)
    result = optimize_helpers((root,), 4096, (("rdi", arg),))
    assert result.root_folded_branches == 1
    assert ordinary.root_folded_branches == 0
    # Exercise both emitted alternatives, with an invocation matching the
    # particular caller fact required by the specialized alternative.
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        for off, code in [(0, ordinary.bodies[0].code), (256, result.bodies[0].code)]:
            page[off:off + len(code)] = code
        addr = ctypes.addressof(ctypes.c_char.from_buffer(page))
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(addr), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        invoke = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64)
        assert invoke(addr)(arg) == invoke(addr + 256)(arg) == answer


@pytest.mark.parametrize("prefix,comparison", [
    ("mov dil,sil", "test edi,edi"),       # partial write
    ("mov eax,edi; cpuid", "test ecx,ecx"),  # implicit write
    ("call 0x300", "test edi,edi"),       # returning unknown call
    ("test esi,esi; je join; mov edi,1; join:", "test edi,edi"),
    ("test edi,edi; inc esi", ""),        # flags clobber
])
def test_control_flow_and_register_barriers(prefix, comparison):
    assembly = "; ".join(x for x in (prefix, comparison, "je z; mov eax,3; ret; z: mov eax,4; ret") if x)
    result = optimize_helpers((_root(assembly),), 4096, (("rdi", 0), ("rcx", 0)))
    assert result.root_folded_branches == 0


def test_backedge_to_root_entry_kills_entry_fact():
    root = _root("again: cmp edi,0; je done; sub edi,1; jmp again; done: ret")
    result = optimize_helpers((root,), 4096, (("rdi", 2),))
    assert result.root_folded_branches == 0


def test_root_context_is_never_substituted_into_an_unrelated_child():
    root = _root("test edi,edi; je z; mov eax,3; ret; z: mov eax,4; ret")
    child = NativeFrameBody(0x1100, _asm("mov edi,1; call -0x100; ret"))
    result = optimize_helpers((root, child), 4096, (("rdi", 0),))
    assert result.root_folded_branches == 1
    assert result.bodies[1].code == child.code


@pytest.mark.parametrize("facts", [(("rax", 1),), (("rdi", -1),),
                                  (("edi", 0),), (("rdi", True),),
                                  (("rdi", 0), ("rdi", 1))])
def test_rejects_non_argument_or_contradictory_facts(facts):
    with pytest.raises(ValueError, match="argument"):
        optimize_helpers((_root("ret"),), 4096, facts)


@pytest.mark.parametrize("assembly", [
    "cmp edi,0; jne other; mov eax,1; ret; other: jmp rdi",
    "cmp edi,0; jne other; lea rax,[rip]; ret; other: ret",
    "cmp edi,0; jne other; mov eax,1; ret; .byte 0xcc; other: ret",
    "again: sub edi,1; loop again; ret",
])
def test_context_needs_a_closed_original_cfg(assembly):
    from scopt.validate_sym.native_inline import NativeInlineError

    with pytest.raises(NativeInlineError) as error:
        optimize_helpers((_root(assembly),), 4096, (("rdi", 0),))
    assert error.value.reason == "helper_argument_cfg"


def test_regular_frame_setup_preserves_untouched_argument():
    root = _root("push rbp; mov rbp,rsp; test edi,edi; je z; mov eax,3;"
                 "pop rbp; ret; z: mov eax,4; pop rbp; ret")
    result = optimize_helpers((root,), 4096, (("rdi", 0),))
    assert result.root_folded_branches == 1


@pytest.mark.parametrize("comparison,argument", [("test edi,edi", 29), ("cmp edi,29", 29)])
def test_remove_dead_flags_from_folded_compare(comparison, argument):
    from scopt.decode.x86 import sweep

    # Exercise both a folded taken edge and its fallthrough. Each path kills
    # the comparison flags before a potentially faulting divide or a return.
    root = _root(f"{comparison}; je z; mov ecx,edi; mov eax,esi; xor edx,edx;"
                 "div ecx; ret; z: sub eax,eax; ret")
    optimized = optimize_helpers((root,), 4096, (("rdi", argument),))
    assert optimized.root_folded_branches == 1
    assert all(insn.mnemonic not in ("cmp", "test")
               for insn in sweep(optimized.bodies[0].code, root.address))


@pytest.mark.parametrize("observation", [
    "mov eax,edi; adc edx,0", "lahf", "pushfq; pop rax", "mov eax,[rsi]",
    "mov [rsi],eax", "call 0x300", "inc esi", "div ecx", "ret",
])
def test_keep_flags_across_early_observation(observation):
    from scopt.decode.x86 import sweep

    tail = observation if observation == "ret" else f"{observation}; xor eax,eax; ret"
    root = _root(f"test edi,edi; je slow; {tail}; slow: mov eax,3; ret")
    optimized = optimize_helpers((root,), 4096, (("rdi", 1),))
    assert optimized.root_folded_branches == 1
    assert any(insn.mnemonic == "test" for insn in sweep(optimized.bodies[0].code, root.address))
