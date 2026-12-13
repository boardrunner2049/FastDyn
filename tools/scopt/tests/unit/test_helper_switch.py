import ctypes
import mmap
import platform
from dataclasses import replace

import pytest
from keystone import Ks, KS_ARCH_X86, KS_MODE_64

from scopt.analysis.helper_jump_table import _read_tables
from scopt.decode.x86 import sweep
from scopt.model.native import NativeFrameBody
from scopt.validate_sym.helper_switch import specialize_helper_switch
from scopt.validate_sym.native_inline import NativeInlineError
from scopt.validate_sym.native_helper_graph import _compile_graph
from scopt.validate_sym.selected_helper import _preserve_frame


def _fixture(case, prefix=""):
    asm = f"""
        push rbx
        {prefix}
        test esi, esi
        je fallback
        cmp edi, 1
        ja miss
        lea rcx, [rip + table]
        movsxd rax, dword ptr [rcx + rdi*4]
        add rax, rcx
        jmp rax
    zero:
        {case}
        pop rbx
        ret
    one:
        mov eax, 27
        pop rbx
        ret
    miss:
        mov eax, 29
        pop rbx
        ret
    fallback:
        call elsewhere
        pop rbx
        ret
    elsewhere:
        mov eax, 37
        ret
    table:
        .long zero - table
        .long one - table
    """
    base = 0x1000
    source = bytes(Ks(KS_ARCH_X86, KS_MODE_64).asm(asm, base)[0])
    body = NativeFrameBody(base, source[:-8])
    tables = _read_tables(body.code, base, lambda addr, n: source[addr-base:addr-base+n])
    assert len(tables) == 1
    return source, body, tables


@pytest.mark.skipif(platform.machine() != "x86_64" or platform.system() != "Linux",
                    reason="executes native SysV x86-64 code")
@pytest.mark.parametrize("case,retains_address", [
    ("mov eax, 21; mov ecx, 34; xor edx, edx", False),  # all dispatch outputs overwritten
    ("mov rax, rcx", True),                             # return exact shared table address
    ("sbb eax, eax", True),                             # consume ADD's carry flag
])
@pytest.mark.parametrize("transfer", ("synthetic-return", "private-call", "direct-return"))
def test_native_switch_matches_shared_code_in_both_run_time_paths(case, retains_address, transfer):
    source, body, tables = _fixture(case)
    for selector in (0, 1):
        result = specialize_helper_switch(body, (("rdi", selector),), tables)
        assert result.resolved_tables == 1 and result.shared_exits == 1
        insns = sweep(result.body.code, result.body.address)
        assert all(i.mnemonic != "movsxd" for i in insns)
        assert not any(i.mnemonic == "cmp" for i in insns)
        if selector == 0:
            assert any(i.is_lea for i in insns) == retains_address
        with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
            original = ctypes.addressof(ctypes.c_char.from_buffer(page))
            bias = original - body.address
            code, lowering = _compile_graph(result.body.address, bias + result.body.address, 5,
                                            (result.body,), shared_references=True,
                                            switch_call_frame=transfer == "private-call",
                                            switch_direct_return=transfer == "direct-return")
            assert lowering.root_transfer == transfer
            if transfer == "direct-return":
                assert not any(i.is_ret for i in sweep(code, 0))
            page[:len(source)] = source
            page[1024:1025+len(code)] = code + b"\xc3"
            assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(original), ctypes.c_size_t(len(page)),
                                              mmap.PROT_READ | mmap.PROT_EXEC) == 0
            f = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64)
            for flag in (0, 1):
                assert f(original)(selector, flag) == f(original + 1024)(selector, flag)


@pytest.mark.skipif(platform.machine() != "x86_64" or platform.system() != "Linux",
                    reason="executes native SysV x86-64 code")
@pytest.mark.parametrize("call_frame", (True, False))
def test_private_return_exposes_exact_relocated_continuation(call_frame):
    source, body, tables = _fixture("mov rax, [rsp + 8]")
    result = specialize_helper_switch(body, (("rdi", 0),), tables)
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        original = ctypes.addressof(ctypes.c_char.from_buffer(page))
        target = original + result.body.address - body.address
        code, _ = _compile_graph(result.body.address, target, 6, (result.body,),
                                 shared_references=True, switch_call_frame=call_frame,
                                 switch_direct_return=not call_frame)
        page[:len(source)] = source
        page[1024:1025+len(code)] = code + b"\xc3"
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(original), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        f = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64)
        assert f(original + 1024)(0, 1) == original + 1024 + len(code)
        assert (len(code) - 6) % 8 == 0


def test_direct_return_declines_a_store_through_a_helper_argument():
    _, body, tables = _fixture("mov [rsi], rax")
    result = specialize_helper_switch(body, (("rdi", 0),), tables)
    with pytest.raises(NativeInlineError, match="stack depth is unproven"):
        _compile_graph(result.body.address, 0x70000000 + result.body.address, 6,
                       (result.body,), shared_references=True, switch_direct_return=True)


@pytest.mark.parametrize("facts", [(("rdi", 1 << 32),), (("rdi", 4),), (("rsi", 1),)])
def test_unknown_and_out_of_range_full_width_index(facts):
    _, body, tables = _fixture("xor eax,eax")
    # The CMP uses EDI, but the table address uses the entire RDI.
    with pytest.raises(NativeInlineError, match="one proven index"):
        specialize_helper_switch(body, facts, tables)


def test_dead_return_clears_keep_flags_values_and_observations():
    # ECX is dead at the caller but its first zero is read locally.
    # ESI remains live after RET and the final XOR establishes the flags.
    case = ("pop rbx; xor ecx,ecx; mov eax,ecx; xor edx,edx; "
            "xor esi,esi; xor r11d,r11d; ret")
    _, root, tables = _fixture(case)
    ordinary = specialize_helper_switch(root, (("rdi", 0),), tables)
    trimmed = specialize_helper_switch(root, (("rdi", 0),), tables,
                                       dead_return_regs=("rcx", "rdx", "r11"))
    assert trimmed.dead_return_clears == ("rdx",)
    assert len(ordinary.body.code) - len(trimmed.body.code) == 2
    assert bytes.fromhex("31c9 89c8 31f6 4531db c3") in trimmed.body.code


def test_join_discards_disagreeing_selector_and_retains_loop_edges():
    _, body, tables = _fixture("xor eax,eax", "test edx,edx; je join; mov edi,1; join:")
    with pytest.raises(NativeInlineError, match="one proven index"):
        specialize_helper_switch(body, (("rdi", 0),), tables)
    converged = specialize_helper_switch(body, (("rdi", 1),), tables)
    assert converged.resolved_tables == 1

    _, loop, loop_tables = _fixture("xor eax,eax", "loophead: sub edx,1; jne loophead")
    copied = specialize_helper_switch(loop, (("rdi", 0),), loop_tables).body
    assert any(i.mnemonic == "jne" and i.branch_target < i.address for i in sweep(copied.code, copied.address))


def test_missing_evidence_or_malformed_destination_refuses():
    _, body, tables = _fixture("ret")
    with pytest.raises(NativeInlineError, match="missing switch"):
        specialize_helper_switch(body, (), tables)
    bad = replace(tables[0], targets=(body.address - 1, *tables[0].targets[1:]))
    with pytest.raises(NativeInlineError, match="outside helper"):
        specialize_helper_switch(body, (("rdi", 0),), (bad,))


@pytest.mark.skipif(platform.machine() != "x86_64" or platform.system() != "Linux",
                    reason="executes native SysV x86-64 code")
def test_fold_partial_setcc_and_byte_wrap_preserves_upper_register_and_runtime_check():
    setup = """
        mov eax, 0xffffffff
        cmp edi, 0
        setne al
        add ah, 1
        test ah, ah
        jne miss
        test eax, 0x80000000
        je miss
        and al, 1
        test al, al
        jne miss
    """
    source, body, tables = _fixture("mov eax,21; mov ecx,34; xor edx,edx", setup)
    result = specialize_helper_switch(body, (("rdi", 0),), tables)
    specialized = sweep(result.body.code, result.body.address)
    assert all(i.mnemonic != "setne" for i in specialized)
    assert any(i.mnemonic == "test" and i.op_str == "esi, esi" for i in specialized)
    assert result.folded_branches >= 3
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE) as page:
        original = ctypes.addressof(ctypes.c_char.from_buffer(page))
        code, _ = _preserve_frame(result.body, original + result.body.address - body.address, 5,
                                  shared_references=True)
        page[:len(source)] = source
        page[1024:1025+len(code)] = code + b"\xc3"
        assert ctypes.CDLL(None).mprotect(ctypes.c_void_p(original), ctypes.c_size_t(len(page)),
                                          mmap.PROT_READ | mmap.PROT_EXEC) == 0
        f = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64)
        for mode, answer in [(0, 37), (1, 21)]:
            assert f(original)(0, mode) == f(original + 1024)(0, mode) == answer
