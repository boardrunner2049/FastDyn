"""Build a Cortex-M4 lookup replay from little-endian 32-bit guest PCs in execution order."""

import argparse
from pathlib import Path
import random
import struct
import subprocess
from tempfile import TemporaryDirectory


# Board geometry for the ArduCopter lookup studies. Each guest stub is one Thumb halfword.
VECTOR = 0x08004000
FLASH_END = 0x084F2370
HARNESS = 0x08330000
HARNESS_SIZE = 1024
SEQUENCE = 0x20010000
RAM_END = 0x22000000


def build(stream, output, sweeps, shuffle):
    if not stream or len(stream) % 4 or SEQUENCE + len(stream) + 4 > RAM_END:
        raise ValueError("expected a nonempty array of 32-bit PCs that fits in guest RAM")
    if not 1 <= sweeps <= 255:
        raise ValueError("sweeps must be between 1 and 255")
    pcs = [pc for (pc,) in struct.iter_unpack("<I", stream)]
    if shuffle is not None:
        random.Random(shuffle).shuffle(pcs)
    flash = bytearray(FLASH_END - VECTOR)
    data = bytearray()
    signature = 0
    for pc in pcs:
        if (pc & 1 or not VECTOR + 8 <= pc < FLASH_END
                or HARNESS <= pc < HARNESS + HARNESS_SIZE):
            raise ValueError(f"PC {pc:#010x} does not fit an ArduCopter replay stub")
        struct.pack_into("<H", flash, pc - VECTOR, 0xBD00)  # pop {pc}
        data.extend(struct.pack("<I", pc | 1))
        signature = ((signature >> 1) | ((signature & 1) << 31)) ^ (pc | 1)

    template = Path(__file__).with_name("lookup_replay.S.in").read_text()
    asm = template.replace("TRACE_SIGNATURE", hex(signature)).replace("TRACE_SWEEPS", str(sweeps))
    script = f"""ENTRY(reset)
PHDRS {{ flash PT_LOAD FLAGS(5); seq PT_LOAD FLAGS(4); }}
SECTIONS {{
 .targets_pre {VECTOR:#x} : {{*(.targets_pre)}} :flash
 .harness {HARNESS:#x} : {{*(.harness)}} :flash
 .targets_post {HARNESS + HARNESS_SIZE:#x} : {{*(.targets_post)}} :flash
 .sequence {SEQUENCE:#x} : {{*(.sequence)}} :seq
 /DISCARD/ : {{ *(.ARM.attributes) *(.comment) }}
}}"""
    with TemporaryDirectory() as temp:
        work = Path(temp)
        (work / "guest.S").write_text(asm)
        (work / "guest.ld").write_text(script)
        (work / "trace.bin").write_bytes(data)
        (work / "pre.bin").write_bytes(flash[8:HARNESS - VECTOR])
        (work / "post.bin").write_bytes(flash[HARNESS - VECTOR + HARNESS_SIZE:])
        subprocess.run(["arm-none-eabi-as", "guest.S", "-o", "guest.o"], cwd=work, check=True)
        subprocess.run(["arm-none-eabi-ld", "-T", "guest.ld", "guest.o", "-o", "guest.elf"],
                       cwd=work, check=True)
        output.write_bytes((work / "guest.elf").read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stream", type=Path, help="ordered guest PCs, little-endian u32, Thumb bit clear")
    parser.add_argument("output", type=Path, help="output guest ELF")
    parser.add_argument("--sweeps", type=int, default=32)
    parser.add_argument("--shuffle", type=int, metavar="SEED", help="permute the same destinations")
    args = parser.parse_args()
    build(args.stream.read_bytes(), args.output, args.sweeps, args.shuffle)
