import pytest
from keystone import KS_ARCH_X86, KS_MODE_64, Ks

from scopt.model.native import NativeFrameBody
from scopt.validate_sym.helper_return import has_intact_return_word


@pytest.mark.parametrize("assembly,expected", [
    ("push rbx; sub rsp,16; mov [rsp+8], rdi; add rsp,16; pop rbx; ret", True),
    ("test edi, edi; je alternate; ret; alternate: jmp 0xf00", True),
    ("test edi, edi; je join; push rax; join: ret", False),
    ("mov rax, [rsp]; ret", True),
    ("push rbx; mov qword ptr [rsp+1], 0; pop rbx; ret", False),
    ("mov [rdi], rsi; ret", False),
    ("mov [rsp], rdi; ret", False),
    ("pop rax; push rax; ret", False),
    ("mov rsp, rax; ret", False),
    ("mov esp, eax; ret", False),
    ("call 0xf00; ret", False),
    ("jmp rax", False),
])
def test_private_return_reaches_original_stack_word(assembly, expected):
    base = 0x1000
    code, _ = Ks(KS_ARCH_X86, KS_MODE_64).asm(assembly, base)
    assert has_intact_return_word(NativeFrameBody(base, bytes(code))) == expected
