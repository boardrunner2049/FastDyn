import shutil
import subprocess
from types import SimpleNamespace

import pytest
from scopt.analysis.envlayout import sha256_file
from scopt.decode.x86 import decoder
from scopt.grouped_stack_loads import _end_address, _read_group_abi, _reads_flags, prepare_grouped_loads


@pytest.mark.parametrize("base", ["rax", "rbx", "r8", "r12", "r13", "r15"])
def test_end_address_encoding(base):
    op, = decoder().disasm(_end_address(base, 12), 0)
    assert op.mnemonic == "lea" and op.reg_name(op.operands[0].reg) == "esi"
    assert op.reg_name(op.operands[1].mem.base) == base and op.operands[1].mem.disp == 12


@pytest.mark.parametrize(("raw", "reads"), [("0f944514", True), ("0f44c3", True), ("11c3", True),
                                             ("4189c4", False), ("83c304", False)])
def test_intervening_flag_dependencies(raw, reads):
    op, = decoder().disasm(bytes.fromhex(raw), 0)
    assert _reads_flags(op) == reads


def test_reject_unbound_or_unknown_tlb_runtime():
    exe = shutil.which("true")
    lookup = SimpleNamespace(layout=SimpleNamespace(exe_sha256="sha256:" + "00" * 32),
                             source=SimpleNamespace(header=SimpleNamespace(target_page_bits=10)))
    with pytest.raises(ValueError, match="capture-matched"):
        prepare_grouped_loads(lookup, exe)
    lookup.layout.exe_sha256 = sha256_file(exe)
    with pytest.raises(ValueError, match="reviewed"):
        prepare_grouped_loads(lookup, exe)


@pytest.mark.parametrize(("qualifier", "words", "valid"), [
    ("const", "1, 6, 448, 32, 0, 24", True),
    ("const", "1, 0, 448, 32, 0, 24", False),
    ("const", "1, 6, 449, 32, 0, 24", False),
    ("", "1, 6, 448, 32, 0, 24", False),
])
def test_elf_read_group_abi(tmp_path, qualifier, words, valid):
    cc = shutil.which("cc")
    if not cc:
        pytest.skip("ELF producer fixture requires a C compiler")
    exe = tmp_path / "producer"
    src = f"{qualifier} unsigned scopt_tlb_read_group_v1[] = {{{words}}}; int main(void) {{ return 0; }}"
    subprocess.run([cc, "-x", "c", "-", "-Wl,--export-dynamic-symbol=scopt_tlb_read_group_v1", "-o", exe],
                   input=src, text=True, check=True)
    assert _read_group_abi(exe) == valid


@pytest.mark.parametrize("words", [2, 3, 4])
def test_end_tag_proves_every_scalar_access_including_wrap(words):
    z3 = pytest.importorskip("z3")
    sp, tag = z3.BitVecs("sp tag", 32)
    same_primary_bit = z3.Extract(10, 10, sp) == z3.Extract(10, 10, tag)
    solver = z3.Solver()
    solver.add((tag & 63) == 0, z3.Implies((tag & 1023) == 0, same_primary_bit),
               ((sp + 4 * (words - 1)) & 0xfffffc03) == tag)
    for i in range(words):
        address = sp + 4*i
        solver.push()
        solver.add(z3.Or((address & 0xfffffc03) != tag, z3.ULT(address, sp),
                         ((address + 3) & 0xfffffc00) != (sp & 0xfffffc00)))
        assert solver.check() == z3.unsat
        solver.pop()
