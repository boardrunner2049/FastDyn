"""GCC-style helper jump tables use bounded, immutable signed ELF offsets."""

from dataclasses import replace
from pathlib import Path
import platform
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from elftools.elf.elffile import ELFFile

from scopt.analysis.helper_jump_table import HelperJumpTable, _segment_slice, read_helper_tables


_SOURCE = """
.text
.globl helper_switch
.type helper_switch,@function
helper_switch:
    cmp $1, %edi
    ja fallback
    lea offsets(%rip), %rcx
    mov %edi,%eax
    movslq (%rcx,%rax,4),%rax
    add %rcx,%rax
    jmp *%rax
first:
    mov $3,%eax
    ret
second:
    mov $7,%eax
    ret
fallback:
    xor %eax,%eax
    ret
.size helper_switch, .-helper_switch
.section .rodata
.balign 4
offsets:
    .long second-offsets
    .long first-offsets
"""


def _image(tmp_path, source=_SOURCE):
    if platform.machine() != "x86_64" or not shutil.which("as") or not shutil.which("ld"):
        pytest.skip("requires x86-64 GNU as and ld")
    obj, image = tmp_path / "switch.o", tmp_path / "switch.so"
    subprocess.run(["as", "--64", "-o", obj], input=source, text=True, check=True)
    subprocess.run(["ld", "-shared", "-o", image, obj], check=True)
    with image.open("rb") as stream:
        elf = ELFFile(stream)
        syms = elf.get_section_by_name(".symtab")
        root, = syms.get_symbol_by_name("helper_switch")
        text = elf.get_section_by_name(".text")
        addr, size = root["st_value"], root["st_size"]
        off = addr - text["sh_addr"]
        cases = tuple(syms.get_symbol_by_name(label)[0]["st_value"] for label in ("second", "first"))
        return SimpleNamespace(path=str(image), elf_address=addr, code=text.data()[off:off+size]), cases


def test_elf_switch_reads_exact_relative_destinations_and_round_trips(tmp_path):
    root, cases = _image(tmp_path)
    table, = read_helper_tables(root)
    assert table.targets == cases
    assert table.index_reg == "rax"
    assert HelperJumpTable.from_json(table.to_json()) == table
    assert table.guard == root.elf_address < table.load < table.jump


@pytest.mark.parametrize("old,new", [
    ("ja fallback", "jg fallback"),
    ("mov %edi,%eax", "mov %esi,%eax"),
    ("movslq (%rcx,%rax,4),%rax", "movslq (%rcx,%rax,2),%rax"),
    ("add %rcx,%rax", "add %rdx,%rax"),
    (".section .rodata", ".data"),
    (".long second-offsets", ".long second+1-offsets"),
    (".long second-offsets", ".long offsets-offsets"),
    ("jmp *%rax", "dispatch: jmp *%rax"),
])
def test_refuses_invalid_table_or_noncanonical_dispatch(tmp_path, old, new):
    asm = _SOURCE.replace(old, new)
    if new == "dispatch: jmp *%rax":
        asm = asm.replace("xor %eax,%eax", "jmp dispatch")
    root, _ = _image(tmp_path, asm)
    assert read_helper_tables(root) == ()


def test_refuses_stale_root_or_truncated_image(tmp_path):
    root, _ = _image(tmp_path)
    assert read_helper_tables(SimpleNamespace(**{**vars(root), "code": root.code[1:]})) == ()
    Path(root.path).write_bytes(b"")
    assert read_helper_tables(root) == ()


def test_table_range_requires_one_readonly_file_backed_extent_and_no_writable_alias():
    segment = dict(p_vaddr=0x2000, p_offset=0x100, p_memsz=16, p_filesz=12, p_flags=4)
    assert _segment_slice([segment], 0x2004, 8, 4) == 0x104
    assert _segment_slice([segment], 0x2004, 12, 4) is None
    assert _segment_slice([segment, dict(segment, p_vaddr=0x3000, p_flags=6)], 0x2000, 4, 4) is None


def test_descriptor_rejects_noncanonical_fields():
    table = HelperJumpTable(1, 4, 8, 16, 24, 64, "rax", (5, 9))
    for bad in (replace(table, load=3), replace(table, index_reg="ah"), replace(table, targets=())):
        with pytest.raises(ValueError):
            HelperJumpTable.from_json(bad.to_json())
