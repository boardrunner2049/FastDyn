"""Check SysTick work counts on a FastDyn Cortex-M4 QEMU, including optional replay."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "firmware_index"))
from check_cflags_settings import connect, qmp
from compare import lookup_command, lookup_environment, phase


# SysTick reload, measured interrupts, expected foreground iterations.
CASES = {
    "1ms": (167_999, 2048, 42_664_578),
    "100us": (16_799, 4096, 8_529_154),
    "no-timer": (0, 2048, 12_800_000),
}


def build_guest(directory, case):
    reload, interrupts, _ = CASES[case]
    obj = directory / f"{case}.o"
    elf = directory / f"{case}.elf"
    definitions = ["--defsym", f"reload={reload}", "--defsym", f"iterations={interrupts}"]
    if case == "no-timer":
        definitions.extend(["--defsym", "NO_TIMER=1"])
    subprocess.run(["arm-none-eabi-as", *definitions, Path(__file__).with_name("systick.S"),
                    "-o", obj], check=True)
    subprocess.run(["arm-none-eabi-ld", "-Ttext=0x08004000", "-e", "reset",
                    obj, "-o", elf], check=True)
    return elf


def check_guest(qemu, elf, expected, rr=None):
    command = lookup_command(qemu, elf)
    if rr:
        mode, path = rr
        command[command.index("-icount") + 1] += f",rr={mode},rrfile={path}"
    run = subprocess.run(command, env=lookup_environment("on"), input=b"xxx",
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
    result = re.search(rb"^LOOP-READY\r?\n([0-9a-f]{8})\r?\nLOOP-DONE$", run.stdout, re.M)
    if run.returncode or result is None or int(result[1], 16) != expected:
        raise RuntimeError(f"{qemu} failed on {elf.name}: {run.stdout.decode(errors='replace')}")


def check_iothread_removal(qemu, elf, expected):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "qmp.sock"
        cmd = lookup_command(qemu, elf) + ["-S", "-qmp", f"unix:{path},server=on,wait=off"]
        with subprocess.Popen(cmd, env=lookup_environment("on"), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            try:
                with connect(path, proc) as sock, sock.makefile("rwb", buffering=0) as monitor:
                    if "QMP" not in json.loads(monitor.readline()):
                        raise RuntimeError("Missing QMP greeting")
                    qmp(monitor, "qmp_capabilities")
                    qmp(monitor, "object-add", **{"qom-type": "iothread", "id": "extra"})
                    if not any(row["id"] == "extra" for row in qmp(monitor, "query-iothreads")):
                        raise RuntimeError("IOThread was not created")
                    # A native semihost read can block monitor commands. Supply
                    # all three guest gates before starting the vCPU.
                    proc.stdin.write(b"xxx")
                    proc.stdin.flush()
                    qmp(monitor, "cont")
                    phase(proc, b"LOOP-READY")
                    qmp(monitor, "object-del", id="extra")
                    if any(row["id"] == "extra" for row in qmp(monitor, "query-iothreads")):
                        raise RuntimeError("IOThread survived object-del")
                    remaining, _ = proc.communicate(timeout=30)
                    if proc.returncode or f"{expected:08x}\nLOOP-DONE".encode() not in remaining:
                        raise RuntimeError(f"IOThread removal guest failed: {remaining!r}")
            finally:
                if proc.poll() is None:
                    proc.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path, nargs="+", help="one or more ARM system executables")
    parser.add_argument("--record-replay", action="store_true",
                        help="record the 1 ms guest with each build and replay on every build")
    parser.add_argument("--iothread-removal", action="store_true",
                        help="remove an extra IOThread while the 1 ms guest is executing")
    args = parser.parse_args()
    executables = [path.resolve(strict=True) for path in args.qemu]
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for name, (_, _, expected) in CASES.items():
            elf = build_guest(directory, name)
            for qemu in executables:
                check_guest(qemu, elf, expected)
                print(f"{qemu} {name} {expected:,} iterations")
                if name == "1ms" and args.iothread_removal:
                    check_iothread_removal(qemu, elf, expected)
                    print(f"{qemu} live IOThread removal passed")
            if name == "1ms" and args.record_replay:
                for index, producer in enumerate(executables):
                    recording = directory / f"run-{index}.rr"
                    check_guest(producer, elf, expected, ("record", recording))
                    for consumer in executables:
                        check_guest(consumer, elf, expected, ("replay", recording))
                        print(f"Replay passed from {producer} to {consumer}")


if __name__ == "__main__":
    main()
