"""Check executed Thumb TB flags across startup, live monitor changes and GDB single-step.

Run with one built FastDyn QEMU to check its behavior, or with a second executable
to compare every observation. Requires ARM GNU binutils, Linux and Python 3.
"""
import argparse
from contextlib import ExitStack
import hashlib
import itertools
import json
import mmap
from pathlib import Path
import re
import socket
import struct
import subprocess
import tempfile
import time

from compare import lookup_command, lookup_environment


SOURCE = Path(__file__).parent
TRACE = re.compile(r"Trace 0: \S+ \[[\da-f]+/([\da-f]+)/([\da-f]+)/([\da-f]+)\]", re.I)
COUNT = 0x1ff
NO_GOTO_TB = 0x200
NO_GOTO_PTR = 0x400
SINGLE_STEP = 0x800
TEST_BITS = COUNT | NO_GOTO_TB | NO_GOTO_PTR | SINGLE_STEP
COMBINATIONS = list(itertools.product((False, True), repeat=2))
# Reach both globals enabled, then clear them in each possible order.
CHANGES = [("one", True), ("log", True), ("one", False), ("log", False),
           ("log", True), ("one", True), ("log", False), ("one", False)]


def build_guest(directory):
    obj, elf = directory / "probe.o", directory / "probe.elf"
    subprocess.run(["arm-none-eabi-as", "-mcpu=cortex-m4", "-mthumb", SOURCE / "cflags_probe.S",
                    "-o", obj], check=True)
    subprocess.run(["arm-none-eabi-ld", "-T", SOURCE / "cflags_probe.ld", obj, "-o", elf], check=True)
    nm = subprocess.check_output(["arm-none-eabi-nm", elf], text=True)
    symbols = {t[2]: int(t[0], 16) for line in nm.splitlines()
               if len(t := line.split()) == 3 and t[2] in ("park", "probe")}
    return elf, symbols["park"], symbols["probe"]


def connect(path, proc):
    deadline = time.monotonic() + 10
    while proc.poll() is None and time.monotonic() < deadline:
        conn = socket.socket(socket.AF_UNIX)
        conn.settimeout(10)
        try:
            conn.connect(str(path))
            return conn
        except (FileNotFoundError, ConnectionRefusedError):
            conn.close()
            time.sleep(.01)
    raise RuntimeError(f"QEMU did not open {path} (exit {proc.poll()})")


def qmp(stream, name, **arguments):
    stream.write((json.dumps({"execute": name, "arguments": arguments}) + "\n").encode())
    while line := stream.readline():
        reply = json.loads(line)
        if "event" in reply:
            continue
        if "return" not in reply:
            raise RuntimeError(f"{name} failed: {reply}")
        return reply["return"]
    raise ConnectionError(f"QMP disconnected during {name}")


class GuestDebugger:
    """Only the GDB remote serial packets used by the Cortex-M probe."""

    def __init__(self, conn):
        self.conn = conn

    def byte(self):
        data = self.conn.recv(1)
        if not data:
            raise ConnectionError("GDB disconnected")
        return data

    def packet(self):
        data = bytearray()
        byte = self.byte()
        while byte != b"#":
            data.extend(byte)
            byte = self.byte()
        checksum = int(self.byte() + self.byte(), 16)
        if checksum != sum(data) & 255:
            raise ValueError("Invalid GDB packet checksum")
        self.conn.sendall(b"+")
        return data.decode()

    def send(self, command):
        data = command.encode()
        self.conn.sendall(b"$" + data + b"#" + f"{sum(data) & 255:02x}".encode())
        while (byte := self.byte()) != b"+":
            # A QMP stop can produce an unsolicited GDB notification before the ACK.
            if byte != b"$" or not self.packet().startswith(("T", "S")):
                raise ValueError(f"Unexpected GDB response before acknowledgement of {command}")

    def request(self, command):
        self.send(command)
        if self.byte() != b"$":
            raise ValueError(f"Missing GDB response to {command}")
        return self.packet()

    def stopped(self):
        if not self.request("?").startswith(("T", "S")):
            raise ValueError("Guest did not stop")

    def registers(self):
        return struct.unpack_from("<16I", bytes.fromhex(self.request("g")))


def wait_word(memory, offset, value):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if struct.unpack_from("<I", memory, offset)[0] == value:
            return
        time.sleep(.001)
    raise TimeoutError(f"Guest handshake at RAM offset {offset} expected {value}, got {memory[:16].hex()}")


class Probe:
    def __init__(self, stream, debugger, memory, trace, park_pc, probe_pc, one, nochain):
        self.qmp = stream
        self.gdb = debugger
        self.memory = memory
        self.trace = trace
        self.park = park_pc
        self.pc = probe_pc
        self.one = one
        self.nochain = nochain
        self.request = 0
        self.rows = []

    def change(self, setting, enabled):
        if setting == "one":
            command = "one-insn-per-tb " + ("on" if enabled else "off")
            self.one = enabled
        else:
            command = "log " + ("exec,nochain" if enabled else "exec")
            self.nochain = enabled
        response = qmp(self.qmp, "human-monitor-command", **{"command-line": command})
        if response or not qmp(self.qmp, "query-status")["running"]:
            raise RuntimeError(f"Live monitor command {command} failed: {response}")

    def record(self, phase, stepping, **guest):
        bits = 0
        expected_pcs = [self.pc]
        if stepping:
            bits = SINGLE_STEP | NO_GOTO_TB | NO_GOTO_PTR | 1
        elif self.one:
            bits = NO_GOTO_TB | 1
            expected_pcs = list(range(self.pc, self.pc + 8, 2))
        elif self.nochain:
            bits = NO_GOTO_TB
        # QEMU flushes each exec record. Guest acknowledgement or the debug
        # trap occurs after all probe instructions and therefore after the logs.
        data = self.trace.read()
        records = [tuple(int(x, 16) for x in row) for row in TRACE.findall(data)]
        pcs = [pc for pc, flags, cflags in records]
        if pcs != expected_pcs or any(cf & TEST_BITS != bits for pc, flags, cf in records):
            raise ValueError(f"{phase} expected PCs {expected_pcs} and cflags bits {bits:#x}, got {data!r}")
        self.rows.append(dict(phase=phase, one_insn=self.one, nochain=self.nochain, step=stepping,
                              pcs=pcs, flags=[r[1] for r in records], cflags=[r[2] for r in records],
                              **guest))

    def ordinary(self, label):
        self.request += 1
        # Encode first. pack_into can expose its intermediate zero to the guest.
        self.memory[:4] = struct.pack("<I", self.request)
        wait_word(self.memory, 4, self.request)
        result = struct.unpack_from("<I", self.memory, 8)[0]
        if result != 7:
            raise ValueError(f"Guest arithmetic failed in {label}: {result}")
        self.record(label, False, guest_result=result)

    def step_and_continue(self):
        qmp(self.qmp, "stop")
        self.gdb.stopped()
        before = self.gdb.registers()
        # A Thumb address written through GDB must carry the low state bit.
        status = self.gdb.request(f"s{self.pc | 1:x}")
        after = self.gdb.registers()
        change = (after[3] - before[3]) & 0xffffffff
        if status[:3] not in ("T05", "S05") or after[15] != self.pc + 2 or change != 1:
            raise ValueError(f"Single-step failed: stop {status}, PC {after[15]:#x}, r3 delta {change}")
        self.record("guest-gdb-step", True, stop_signal=status[:3], guest_pc=after[15], r3_delta=change)
        self.gdb.send(f"c{self.park | 1:x}")
        self.ordinary("continue-clears-step")

    def exercise(self):
        self.ordinary("startup")
        for setting, enabled in CHANGES:
            self.change(setting, enabled)
            self.ordinary(f"{setting}-{enabled}")
        for one, nochain in COMBINATIONS:
            self.change("one", one)
            self.change("log", nochain)
            self.step_and_continue()
        qmp(self.qmp, "stop")
        base = {cf & ~TEST_BITS for row in self.rows for cf in row["cflags"]}
        if len(base) != 1:
            raise ValueError(f"Non-debug TB flags changed across settings: {base}")
        return base.pop(), self.rows


def scenario(qemu, image, park, pc, one, nochain, directory):
    ram, trace = directory / "ram", directory / "exec.log"
    with ram.open("wb") as f:
        f.truncate(32 << 20)
    command = lookup_command(qemu, image)
    command[command.index("-object") + 1] = f"memory-backend-file,id=ram0,size=32M,share=on,mem-path={ram}"
    if one:
        command[command.index("-accel") + 1] += ",one-insn-per-tb=on"
    command += ["-S", "-qmp", f"unix:{directory}/qmp,server=on,wait=off",
                "-gdb", f"unix:{directory}/gdb,server=on,wait=off", "-D", trace,
                "-d", "exec,nochain" if nochain else "exec", "-dfilter", f"{pc:#x}+8"]
    env = lookup_environment("on", {"QEMU_TCG_HELPER_SPECIALIZE": "off"})
    with (directory / "qemu.log").open("w+b") as output, ram.open("r+b") as f, mmap.mmap(f.fileno(), 0) as memory:
        proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        try:
            with ExitStack() as files:
                monitor = files.enter_context(connect(directory / "qmp", proc))
                stream = files.enter_context(monitor.makefile("rwb", buffering=0))
                if "QMP" not in json.loads(stream.readline()):
                    raise ValueError("Unexpected QMP greeting")
                qmp(stream, "qmp_capabilities")
                debugger = GuestDebugger(files.enter_context(connect(directory / "gdb", proc)))
                if "PacketSize=" not in debugger.request("qSupported"):
                    raise ValueError("Unexpected GDB handshake")
                debugger.stopped()
                qmp(stream, "cont")
                wait_word(memory, 12, 1)
                trace_file = files.enter_context(trace.open())
                probe = Probe(stream, debugger, memory, trace_file, park, pc, one, nochain)
                base, rows = probe.exercise()
                return dict(one=one, nochain=nochain, base_cflags=base, observations=rows)
        except Exception as error:
            output.seek(0)
            raise RuntimeError(f"{qemu} startup one={one}, nochain={nochain}: {error}\n"
                               f"{output.read()[-2000:].decode(errors='replace')}") from error
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path, nargs="+", help="built FastDyn Cortex-M QEMU executables")
    parser.add_argument("--output", type=Path, help="write a JSON receipt with executable hashes and observed keys")
    args = parser.parse_args()
    reference = None
    receipts = []
    with tempfile.TemporaryDirectory(prefix="cflags-") as temp:
        directory = Path(temp)
        elf, park, pc = build_guest(directory)
        guest_sha = hashlib.sha256(elf.read_bytes()).hexdigest()
        for binary in args.qemu:
            binary = binary.resolve(strict=True)
            rows = []
            for one, nochain in COMBINATIONS:
                with tempfile.TemporaryDirectory(dir=directory) as run:
                    rows.append(scenario(binary, elf, park, pc, one, nochain, Path(run)))
            if reference is None:
                reference = rows
            elif rows != reference:
                raise ValueError(f"Executed TB keys or guest observations differ for {binary}")
            receipts.append(dict(qemu_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(), combinations=rows))
            print(f"{binary} verified {sum(len(x['observations']) for x in rows)} guest/TB observations")
    if args.output:
        args.output.write_text(json.dumps(dict(guest_sha256=guest_sha, executables=receipts), indent=2) + "\n")


if __name__ == "__main__":
    main()
