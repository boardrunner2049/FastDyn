"""Verify public HMP log transitions while a separate MTTCG vCPU hits a warm TB.

Requires Linux x86-64, a symbolized FastDyn ARM system QEMU, Cortex-M4,
MTTCG, GDB with Python and hardware watchpoints, and ARM GNU binutils.
Each supplied QEMU must pass enabling and disabling. An experimental build
with a deliberately late observation gate can be supplied as a negative control.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import socket
import subprocess
import tempfile
import threading
import time

from compare import lookup_command, lookup_environment

HERE = Path(__file__).resolve().parent
TRACE = re.compile(r"^Trace \d+: \S+ \[[^/]+/([0-9a-f]+)/", re.MULTILINE)


def assemble(directory):
    obj = directory / "guest.o"
    elf = directory / "guest.elf"
    subprocess.run(["arm-none-eabi-as", "-mcpu=cortex-m4", "-mthumb",
                    HERE / "log_switch_loop.S", "-o", obj], check=True)
    subprocess.run(["arm-none-eabi-ld", "-T", HERE / "cflags_probe.ld",
                    obj, "-o", elf], check=True)
    symbols = subprocess.check_output(["arm-none-eabi-nm", elf], text=True)
    probe, = [int(line.split()[0], 16) & ~1 for line in symbols.splitlines()
              if line.split()[-1:] == ["probe"]]
    return elf, probe


def request(stream, name, arguments=None):
    data = {"execute": name}
    if arguments is not None:
        data["arguments"] = arguments
    stream.write((json.dumps(data) + "\r\n").encode())
    while True:
        reply = json.loads(stream.readline())
        if "return" in reply:
            return reply["return"]
        if "error" in reply:
            raise ValueError(reply["error"])


def change_log(directory, next_level, finished, errors):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(25)
            deadline = time.monotonic() + 25
            while True:
                try:
                    client.connect(str(directory / "qmp.sock"))
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if finished.wait(0.01) or time.monotonic() >= deadline:
                        raise TimeoutError("QMP socket was unavailable")
            with client.makefile("rwb", buffering=0) as stream:
                assert "QMP" in json.loads(stream.readline())
                request(stream, "qmp_capabilities")
                while not (directory / "send-command").exists():
                    if finished.wait(0.01) or time.monotonic() >= deadline:
                        raise TimeoutError("vCPU missed the warm reference lookup")
                reply = request(stream, "human-monitor-command", {"command-line": "log " + next_level})
                if reply != "":
                    raise ValueError(f"HMP log failed: {reply!r}")
                # The assertion receipt is already durable when the writer resumes.
                # Ask QEMU to exit normally, irrespective of guest loop speed.
                request(stream, "quit")
    except Exception as error:
        errors.append(error)


def scenario(qemu, elf, pc, direction, directory, expect_missed_enable):
    initial, requested = ("int", "int,exec") if direction == "enable" else ("int,exec", "int")
    command = lookup_command(qemu, elf)
    index = command.index("-icount")
    del command[index:index + 2]
    accelerator = command.index("-accel") + 1
    command[accelerator] = "tcg,thread=multi,tb-size=32"
    command += ["-dfilter", f"0x{pc:x}+2", "-d", initial, "-D", directory / "guest.log",
                "-qmp", f"unix:{directory / 'qmp.sock'},server=on,wait=off"]
    args = ["gdb", "-q", "-nx", "-batch", "-ex", "set confirm off",
            "-ex", f"set $lookup_guest_pc = {pc}", "-ex", "break main",
            "-ex", "run " + shlex.join(map(str, command[1:])),
            "-x", HERE / "log_switch.gdb", "--args", qemu]
    done = threading.Event()
    errors = []
    monitor = threading.Thread(target=change_log, args=(directory, requested, done, errors),
                               daemon=True)
    monitor.start()
    try:
        proc = subprocess.run(args, env=lookup_environment("on", {"FASTDYN_LOG_SWITCH_DIR": str(directory)}),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=35)
    finally:
        done.set()
        monitor.join(timeout=26)
    result = directory / "transition.json"
    if proc.returncode or not result.is_file() or monitor.is_alive() or errors:
        raise RuntimeError(f"{qemu} {direction}: {errors}\n{proc.stdout[-3000:]}")
    record = json.loads(result.read_bytes())
    observed = [int(value, 16) for value in TRACE.findall(record["lookup_log"])]
    expected = [pc] if direction == "enable" and not expect_missed_enable else []
    if observed != expected:
        raise ValueError(f"{qemu} {direction}: observed {observed}, expected {expected}")
    record.update(direction=direction, hmp_command="log " + requested, observed=observed)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", nargs="+", type=Path)
    parser.add_argument("--late-control", action="append", type=Path, default=[],
                        help="known diagnostic with late publication, expected to miss the enable observation")
    parser.add_argument("--output", type=Path, help="optional JSON receipt")
    args = parser.parse_args()
    cases = [(p, False) for p in args.qemu] + [(p, True) for p in args.late_control]
    output = []
    with tempfile.TemporaryDirectory(prefix="lookup-log-switch-") as temp:
        root = Path(temp)
        elf, probe = assemble(root)
        for path, late in cases:
            binary = path.resolve(strict=True)
            rows = []
            for direction in ("enable", "disable"):
                with tempfile.TemporaryDirectory(dir=root) as current:
                    rows.append(scenario(binary, elf, probe, direction, Path(current), late))
            output.append({"qemu": str(binary), "sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                           "late_control": late, "transitions": rows})
            print(f"{binary} verified both public HMP transitions")
        if args.output:
            args.output.write_text(json.dumps({"guest_sha256": hashlib.sha256(elf.read_bytes()).hexdigest(),
                                               "executables": output}, indent=2) + "\n")


if __name__ == "__main__":
    main()
