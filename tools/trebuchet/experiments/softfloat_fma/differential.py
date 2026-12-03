"""Compare fused results and the entire guest FPSCR across ARM system emulators."""
import argparse
import hashlib
import itertools
import os
from pathlib import Path
import random
import struct
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
SPECIAL = (0, 0x80000000, 1, 0x80000001, 0x007fffff, 0x00800000, 0x3f800000,
           0xbf800000, 0x7f7fffff, 0xff7fffff, 0x7f800000, 0xff800000,
           0x7fc00001, 0x7fa00123, 0xffc00002)
MODES = [sticky | rounding << 22 | flush << 24 | nan << 25
         for sticky in (0, 16) for rounding in range(4)
         for nan in range(2) for flush in range(2)]


def words(values):
    return b"".join(struct.pack("<I", value) for value in values)


def build_inputs(folder):
    rng = random.Random(409731)
    triples = list(itertools.product(SPECIAL, repeat=3))
    triples.extend(tuple(rng.getrandbits(32) for _ in range(3)) for _ in range(4096))
    # A fused operation gives -(2**-46). A multiply rounded before the add gives zero.
    triples.append((0xbf800000, 0x3f800001, 0x3f7ffffe))
    (folder / "inputs.bin").write_bytes(b"".join(words(t) for t in triples))
    (folder / "modes.bin").write_bytes(words(MODES))
    return len(triples)


def build_guest(folder, prime):
    subprocess.run(["arm-none-eabi-as", "--defsym", f"prime={int(prime)}",
                    HERE / "differential.S", "-o", "guest.o"], check=True, cwd=folder)
    guest = folder / "guest.elf"
    subprocess.run(["arm-none-eabi-ld", "-Ttext=0x08004000", "-e", "reset", "guest.o", "-o", guest],
                   check=True, cwd=folder)
    return guest


def qemu_environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QEMU_SC", "QEMU_TB", "QEMU_TCG_HELPER"))}
    env.update(QEMU_TB_FIRMWARE_INDEX="on", QEMU_TCG_HELPER_SPECIALIZE="on", QEMU_TB_DIRECT_BL="on")
    return env


def qemu_args(qemu, guest):
    return [qemu, "-M", "cortexm,memory-backend=ram0", "-cpu", "cortex-m4", "-m", "32M",
            "-object", "memory-backend-ram,id=ram0,size=32M", "-global",
            "cortexm-soc.ram_baseaddr0=0x20000000", "-global", "armv7m.init-nsvtor=0x08004000",
            "-nographic", "-serial", "none", "-monitor", "none", "-icount", "shift=4,sleep=off,align=off",
            "-semihosting-config", "enable=on,target=native", "-accel", "tcg,thread=single,tb-size=32",
            "-kernel", guest]


def run_guest(qemu, guest, triples):
    proc = subprocess.run(qemu_args(qemu, guest), env=qemu_environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, timeout=60, check=True)
    size = triples * len(MODES) * 4 * 8
    if b"FMA-END\n" not in proc.stderr or len(proc.stdout) < size:
        raise ValueError(f"{qemu} returned an incomplete result stream")
    prefix, data = proc.stdout[:-size], proc.stdout[-size:]
    if prefix not in (b"", b"Current CPU type: cortex-m4-arm-cpu\n"):
        raise ValueError(f"{qemu} returned an unexpected prefix {prefix[:100]!r}")
    if struct.unpack_from("<I", data, 32 * (triples - 1))[0] != 0xa8800000:
        raise ValueError(f"{qemu} failed the cancellation witness")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidates", nargs="+", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        count = build_inputs(folder)
        for prime in (False, True):
            guest = build_guest(folder, prime)
            reference = run_guest(args.reference.resolve(), guest, count)
            for exe in args.candidates:
                if run_guest(exe.resolve(), guest, count) != reference:
                    raise ValueError(f"{exe} differs from {args.reference} with prime={prime}")
            print(f"prime={prime} cases={len(reference) // 8} sha256={hashlib.sha256(reference).hexdigest()}")


if __name__ == "__main__":
    main()
