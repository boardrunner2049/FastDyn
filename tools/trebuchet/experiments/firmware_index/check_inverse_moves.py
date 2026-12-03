"""Run the ArduCopter inverse-MOV witness against a supplied x86-64 FastDyn QEMU.

Requires Linux setarch with ASLR control, ARM GNU binutils, Capstone, and a
cortexm FastDyn build whose QEMU disassembler emits raw OBJD-T/H records.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

from capstone import Cs, CS_ARCH_X86, CS_MODE_64

from compare import lookup_command, lookup_environment


ORIGINAL_GUEST = bytes.fromhex("00b583b0019003461846fff789ff0346184603b05df804fb")


def run(qemu, folder, mode, *, enter_second=False):
    base = folder / f"mode-{mode}-entry-{int(enter_second)}"
    external_entry = ["--defsym", "enter_second=1"] if enter_second else []
    subprocess.run(["arm-none-eabi-as", "--defsym", f"mode={mode}", "--defsym", "iter=256",
                    *external_entry, Path(__file__).with_name("inverse_moves.S"),
                    "-o", base.with_suffix(".o")], check=True)
    guest = base.with_suffix(".elf")
    subprocess.run(["arm-none-eabi-ld", "-Ttext=0x08004000", "--section-start=.probetarget=0x084edfa8",
                    "--section-start=.probe=0x084ee088", "-e", "reset",
                    base.with_suffix(".o"), "-o", guest], check=True)
    trace = base.with_suffix(".log")
    log_args = [] if enter_second else ["-d", "in_asm,out_asm", "-dfilter", "0x084ee088+0x18", "-D", trace]
    result = subprocess.run(["setarch", "x86_64", "-R", *lookup_command(qemu, guest), *log_args],
                            input=b"xyz", stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=lookup_environment("on"), timeout=20)
    expect_success = not enter_second or mode == 0
    marker = b"LOOP-DONE" if expect_success else b"LOOP-FAIL"
    if marker not in result.stdout or (result.returncode == 0) != expect_success:
        raise RuntimeError(f"Unexpected guest state in {base.name}: {result.stdout!r}")
    if enter_second:
        return result.returncode

    blocks = []
    for tb in trace.read_text().split("----------------")[1:]:
        guest_hex = "".join(re.findall(r"OBJD-T: ([0-9a-f]+)", tb))
        out = tb.split("OUT:")[1]
        code = bytes.fromhex("".join(re.findall(r"OBJD-H: ([0-9a-f]+)", out)))
        addresses = re.findall(r"\.quad\s+0x([0-9a-f]+)", out)
        pool = b"".join(int(addr, 16).to_bytes(8, "little") for addr in addresses)
        if not guest_hex or not code or not pool:
            raise RuntimeError("Expected OBJD-T and OBJD-H output and x86-64 literal pools")
        host = int(re.search(r"0x([0-9a-f]+):", out)[1], 16)
        decoded = [(i.address-host, i.size, i.mnemonic, i.op_str)
                   for i in Cs(CS_ARCH_X86, CS_MODE_64).disasm(code, host)]
        assert sum(i[1] for i in decoded) == len(code)
        blocks.append(dict(guest=guest_hex, native_sha256=hashlib.sha256(code + pool).hexdigest(),
                           bytes=len(code + pool), instructions=decoded))
    assert len(blocks) == 2
    return blocks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    args = parser.parse_args()
    qemu = args.qemu.resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        original, nop, deleted = (run(qemu, folder, mode) for mode in range(3))
        assert bytes.fromhex("".join(tb["guest"] for tb in original)) == ORIGINAL_GUEST
        differences = []
        for reference, fixed, compact in zip(original, nop, deleted, strict=True):
            assert reference["native_sha256"] == fixed["native_sha256"]
            changed = []
            for before, after in zip(reference["instructions"], compact["instructions"], strict=True):
                assert before[:3] == after[:3]
                if before[3] != after[3]:
                    changed.append([before, after])
            differences.append(changed)
        print(json.dumps(dict(qemu_sha256=hashlib.sha256(qemu.read_bytes()).hexdigest(),
                              original_and_nop=[(b["bytes"], b["native_sha256"]) for b in original],
                              physical_deletion_operand_changes=differences,
                              independent_entry_exit_codes=[run(qemu, folder, m, enter_second=True)
                                                            for m in (0, 1)]), indent=2))


if __name__ == "__main__":
    main()
