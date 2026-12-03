"""Check interrupt selection, nesting and migration on FastDyn Cortex-M4 QEMU.

Requires Python 3, ARM GNU binutils, and a QEMU build with the cortexm machine
and armv7m_nvic.bounded-scan property. The optional reference may predate it.
"""
import argparse
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "firmware_index"))
from check_cflags_settings import connect, qmp

# (external line, number of implemented external lines)
CASES = ((31, 32), (32, 64), (37, 64), (239, 240))
TIMEOUT = 15


def build_guest(directory, high, migration=False):
    stem = "migration" if migration else f"irq-{high}"
    obj, elf = directory / (stem + ".o"), directory / (stem + ".elf")
    defines = ["--defsym", f"HIGH={high}"]
    if migration:
        defines.extend(["--defsym", "MIGRATE=1"])
    subprocess.run(["arm-none-eabi-as", *defines, Path(__file__).with_name("nested.S"),
                    "-o", obj], check=True)
    subprocess.run(["arm-none-eabi-ld", "-Ttext=0", "-e", "reset", obj, "-o", elf],
                   check=True)
    return elf


def command(executable, mode, lines, elf):
    argv = [executable, "-M", f"cortexm,num-irq={lines},memory-backend=ram0",
            "-m", "1M", "-object", "memory-backend-ram,id=ram0,size=1M",
            "-global", "cortexm-soc.ram_baseaddr0=0x20000000", "-cpu", "cortex-m4",
            "-kernel", elf, "-semihosting-config", "enable=on,target=native",
            "-nographic", "-monitor", "none", "-serial", "none"]
    if mode != "reference":
        argv.extend(["-global", f"armv7m_nvic.bounded-scan={mode}"])
    return argv


def require_pass(returncode, output):
    if returncode or b"NVIC-PASS" not in output.splitlines() or b"NVIC-FAIL" in output:
        raise RuntimeError(f"guest exit={returncode}\n{output.decode(errors='replace')}")


@contextmanager
def emulator(directory, role, argv):
    log = directory / f"{role}.log"
    monitor = directory / f"{role}.qmp"
    wire = directory / f"{role}.qtest"
    opts = ["-qmp", f"unix:{monitor},server=on,wait=off"]
    if role == "destination":
        opts.extend(["-incoming", "defer", "-qtest", f"unix:{wire},server=on,wait=off",
                     "-qtest-log", "/dev/null"])
    with log.open("wb") as output, ExitStack() as stack:
        proc = stack.enter_context(subprocess.Popen(argv + opts, stdin=subprocess.DEVNULL,
                                                    stdout=output, stderr=subprocess.STDOUT))
        try:
            conn = stack.enter_context(connect(monitor, proc))
            stream = stack.enter_context(conn.makefile("rwb", buffering=0))
            if "QMP" not in json.loads(stream.readline()):
                raise RuntimeError("invalid QMP greeting")
            qmp(stream, "qmp_capabilities")
            yield proc, stream, log, wire
        except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"{role} ({argv[0]}): {exc}\n"
                               f"{log.read_text(errors='replace')[-3000:]}") from exc
        finally:
            if proc.poll() is None:
                proc.kill()


def wait_for(description, check):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.02)
    raise TimeoutError(f"timed out waiting for {description}")


def qtest(stream, command):
    stream.write((command + "\n").encode())
    fields = stream.readline().split()
    if not fields or fields[0] != b"OK":
        raise RuntimeError(f"qtest {command!r} returned {fields!r}")
    return int(fields[1], 0) if len(fields) > 1 else None


def migrate(directory, elf, source, destination):
    high, lines = CASES[-1]

    with emulator(directory, "source", command(*source, lines, elf)) as src:
        src_proc, src_qmp, src_log, _ = src

        def guest_ready():
            if src_proc.poll() is not None:
                raise RuntimeError(f"source exited {src_proc.returncode} before migration")
            return b"NVIC-MIGRATE" in src_log.read_bytes().splitlines()

        wait_for("the high IRQ to disable itself", guest_ready)
        qmp(src_qmp, "stop")
        with emulator(directory, "destination", command(*destination, lines, elf)) as dst:
            dst_proc, dst_qmp, dst_log, wire = dst
            uri = "unix:" + str(directory / "migration.sock")
            qmp(dst_qmp, "migrate-incoming", uri=uri)
            qmp(src_qmp, "migrate", uri=uri)

            def transferred():
                result = qmp(src_qmp, "query-migrate")
                if result.get("status") in ("failed", "cancelled"):
                    raise RuntimeError(f"migration failed: {result}")
                return result.get("status") == "completed"

            wait_for("migration to complete", transferred)
            wait_for("the incoming VM to pause",
                     lambda: qmp(dst_qmp, "query-status")["status"] == "paused")

            with connect(wire, dst_proc) as conn, conn.makefile("rwb", buffering=0) as stream:
                current = qtest(stream, "readl 0xe000ed04") & 0x1ff
                enabled = qtest(stream, f"readb {0xe000e100 + high // 8:#x}")
                active = qtest(stream, f"readb {0xe000e300 + high // 8:#x}")
                bit = 1 << (high % 8)
                if current != 16 + high or enabled & bit or not active & bit:
                    raise RuntimeError(f"restored IRQ {high}: VECTACTIVE={current}, "
                                       f"enable byte={enabled:#x}, active byte={active:#x}")
                # Release the guest to nest IRQ 0 and test RETTOBASE on return.
                qtest(stream, "writel 0x20000000 1")
            try:
                qmp(dst_qmp, "cont")
            except ConnectionError:
                # Semihosting exit can close QMP before its cont reply is sent.
                # The exit status and guest completion marker below verify resume.
                pass
            require_pass(dst_proc.wait(timeout=TIMEOUT), dst_log.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True, help="QEMU with bounded-scan")
    parser.add_argument("--reference", type=Path,
                        help="original QEMU for guest and bidirectional migration checks")
    args = parser.parse_args()
    qemu = args.qemu.resolve(strict=True)
    device = subprocess.run([qemu, "-device", "armv7m_nvic,help"], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=TIMEOUT)
    if device.returncode or b"bounded-scan=<bool>" not in device.stdout:
        parser.error(f"{qemu} does not expose armv7m_nvic.bounded-scan")

    off, on = (qemu, "off"), (qemu, "on")
    builds = [off, on]
    transfers = [(off, on), (on, on)]
    if args.reference:
        original = (args.reference.resolve(strict=True), "reference")
        builds.insert(0, original)
        transfers.extend([(original, on), (on, original)])

    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for high, lines in CASES:
            elf = build_guest(directory, high)
            for executable, mode in builds:
                label = f"IRQ {high}/{lines} lines ({mode}, {executable})"
                try:
                    run = subprocess.run(command(executable, mode, lines, elf),
                                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, timeout=TIMEOUT)
                    require_pass(run.returncode, run.stdout)
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    raise RuntimeError(f"{label}: {exc}") from exc
                print(f"Passed {label}")

        elf = build_guest(directory, CASES[-1][0], migration=True)
        for source, destination in transfers:
            label = f"{source[1]} to {destination[1]}"
            with tempfile.TemporaryDirectory(dir=directory) as run_dir:
                migrate(Path(run_dir), elf, source, destination)
            print(f"Passed migration {label} with IRQ 239 disabled and active")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
