"""Trace idle, WFI, WFE and serial activity on an original, unstripped suite ELF."""
import argparse
import csv
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import BOARDS, check_results

SYMBOLS = {"nuttx": ("up_idle", "uart_cmsdk_send"), "zephyr": ("idle", "uart_cmsdk_apb_poll_out"),
           "bearssl": ("prvIdleTask", None), "wolfssl": ("prvIdleTask", None)}
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("board", choices=SYMBOLS)
parser.add_argument("elf", type=Path)
parser.add_argument("--plugin", required=True, type=Path)
parser.add_argument("--qemu", required=True, type=Path)
args = parser.parse_args()
idle, uart = SYMBOLS[args.board]
symbols = subprocess.check_output(["arm-none-eabi-nm", "-S", args.elf], text=True)
syms = {name: (int(pc, 16), int(size, 16))
        for pc, size, name in re.findall(r"^([0-9a-f]+) ([0-9a-f]+) \w (\S+)$", symbols, re.M)}
pcs = [syms["gate"][0], syms[idle][0], sum(syms[idle]), syms[uart][0] if uart else (1 << 64)-1]
machine, cpu, _ = BOARDS[args.board]
command = [str(args.qemu.resolve()), "-M", machine, "-cpu", cpu, "-kernel", str(args.elf.resolve()),
           "-display", "none", "-monitor", "none", "-serial", "stdio", "-accel", "tcg,thread=single,tb-size=96",
           "-icount", "shift=4,sleep=off", "-semihosting-config", "enable=on,target=native",
           "-plugin", ",".join([str(args.plugin.resolve()), *map(hex, pcs)])]
out = csv.writer(sys.stdout, lineterminator="\n")
out.writerow(["board", "job", "repetition", "idle_instructions", "wait_instructions", "uart_calls"])
for rep in range(3):
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp)/"console"
        with log.open("wb") as stream:
            proc = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, cwd=tmp)
            try:
                deadline = time.monotonic()+120
                while "ALLDONE" not in log.read_text(errors="replace").splitlines():
                    if proc.poll() is not None or time.monotonic()>deadline:
                        raise RuntimeError(log.read_text(errors="replace")[-1000:])
                    time.sleep(0.02)
            finally:
                proc.terminate()
                proc.wait()
        names = ["empty", *check_results(args.board, log)]
        events = re.findall(r"ACTIVITY (\d+) (\d+) (\d+) (\d+)", log.read_text())
        for i, (name, (idx, active, wait, serial)) in enumerate(zip(names, events, strict=True)):
            if int(idx) != i:
                raise ValueError("Unexpected marker order")
            out.writerow([args.board, name, rep, active, wait, serial if uart else ""])
