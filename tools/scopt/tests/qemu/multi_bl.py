#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Replay a scopt-emitted multi-instruction Thumb BL slot on real Cortex-M4 TCG.

Run with FastDyn scopt, its CPU layout (SCOPT_ENVLAYOUT_PATH or QEMU DWARF),
Arm binutils, setarch and the matching QEMU.
"""
import argparse
import json
import os
from pathlib import Path
import re
import select
import shutil
import socket
import subprocess
import tempfile
import time

from scopt.analysis.envlayout import produce_envlayout, sha256_file
from scopt.decode.guest_symbols import load_guest_image
from scopt.decode.search import CF_PCREL
from scopt.formats.envlayout_v1 import find_envlayout
from scopt.formats.sc_records import write_sc
from scopt.importer.import_cache import import_snapshot
from scopt.link import LinkResultV2, UnitLink, lookup_tails
from scopt.lookup_state_reuse import LookupStateBindings
from scopt.multi_bl import MultiBL, _has_runtime_marker, chain_public, chain_pure_static_public


def captured_fixture(capture, scm, symbols, elf, executable, *, source_icount=4):
    snapshot = import_snapshot(sc=str(capture), scms=[str(scm)], firmware=elf).snapshot
    units = tuple(snapshot.units())
    source, = (u for u in units if symbols["source"] in u.vaddrs and u.icount == source_icount)
    tail, = lookup_tails(source)
    header = snapshot.header
    tb_ret = header.code_address + snapshot.run_info.tb_ret_off
    image = load_guest_image(elf)
    witness, = (u for u in units if symbols["witness"] in u.vaddrs and
                _has_runtime_marker(u, image, header.target_page_bits, header.code_address, tb_ret))
    layout = find_envlayout(sha256_file(executable)) or produce_envlayout(executable)
    # This fixture launches its own M4 without a plugin and uses the helper
    # binding from the live capture. Run the production proof and publisher.
    lookup = LookupStateBindings(snapshot, layout, "cortex-m4", executable.name, tail.func, {})
    return source, units, MultiBL(lookup, image, frozenset(), witness.uid, tb_ret)


def publish_fixture(capture, scm, output, symbols, elf, executable, *, pcrel=False, pure_static=False):
    source, units, binding = captured_fixture(capture, scm, symbols, elf, executable)
    assert bool(source.key.cflags & CF_PCREL) == pcrel
    header = binding.source.header
    link = LinkResultV2(ok=True, header=header,
                        units=tuple(UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset,
                                             u.record, u.code + u.search) for u in units))
    apply = chain_pure_static_public if pure_static else chain_public
    result = apply(link, binding)
    assert source.uid in result["affected"], result
    write_sc(output, header, [(u.record, u.body) for u in link.units])
    return header.code_address + source.tc_offset


def run(args, env):
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, timeout=20)
    assert result.returncode == 0 and "scopt-multi-bl-pass" in result.stdout, result.stdout
    return result.stdout


def interrupt_state(trace, memfault):
    # R8 counts SysTick deliveries. R9 folds the stacked PC in delivery order.
    records = re.findall(r"R08=([a-f0-9]+) R09=([a-f0-9]+)[^\n]*\n"
                         rf"R12=[^\n]+ R15={memfault:08x}\b", trace)
    assert records and len(set(records)) == 1, records
    return tuple(int(s, 16) for s in records[0])


class GdbRemote:
    """The ARM gdbstub accepts hex packets on this local Unix socket."""

    def __init__(self, sock):
        self.sock = sock

    def send(self, command):
        data = command.encode()
        self.sock.sendall(b"$" + data + b"#" + f"{sum(data) & 255:02x}".encode())
        assert self.sock.recv(1) == b"+"

    def receive(self):
        assert self.sock.recv(1) == b"$"
        data = bytearray()
        while True:
            char = self.sock.recv(1)
            if char == b"#":
                break
            if not char:
                raise RuntimeError("guest debugger disconnected")
            data.extend(char)
        assert int(self.sock.recv(2, socket.MSG_WAITALL), 16) == sum(data) & 255
        self.sock.sendall(b"+")
        return data.decode()

    def command(self, command):
        self.send(command)
        return self.receive()

    def regs(self):
        raw = bytes.fromhex(self.command("g"))
        return [int.from_bytes(raw[i:i + 4], "little") for i in range(0, 16 * 4, 4)]


def debug_replay(command, env, root, inspect):
    path = root / "guest-gdb"
    args = command + ["-S", "-gdb", f"unix:{path},server=on,wait=off"]
    with subprocess.Popen(args, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as qemu:
        try:
            deadline = time.monotonic() + 8
            while not path.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(5)
                sock.connect(str(path))
                gdb = GdbRemote(sock)
                assert gdb.command("?").startswith(("S", "T"))
                assert gdb.command("M20000000,4:01000000") == "OK"
                gdb.send("c")
                output = bytearray()
                while b"scopt-multi-bl-debug-ready" not in output:
                    assert select.select([qemu.stdout], [], [], 5)[0], bytes(output)
                    chunk = os.read(qemu.stdout.fileno(), 4096)
                    assert chunk, bytes(output)
                    output.extend(chunk)
                # Stop at the handshake after the warm-up completed.
                sock.sendall(b"\x03")
                assert gdb.receive().startswith(("S", "T"))
                inspect(gdb)
                gdb.send("c")
                output.extend(qemu.communicate(timeout=5)[0])
                assert qemu.returncode == 0 and b"scopt-multi-bl-pass" in output, bytes(output)
        finally:
            if qemu.poll() is None:
                qemu.kill()


def warm_breakpoint(gdb, symbols):
    target = symbols["target"]
    assert gdb.command(f"Z0,{target:x},2") == "OK"
    assert gdb.command("M20000000,4:00000000") == "OK"
    assert gdb.command("c").startswith(("S05", "T05"))
    regs = gdb.regs()
    assert (regs[15], regs[14], regs[7], regs[5]) == (
        target, symbols["returned"] | 1, 128, 127)
    assert gdb.command(f"z0,{target:x},2") == "OK"
    assert gdb.command("s").startswith(("S05", "T05"))
    regs = gdb.regs()
    assert (regs[15], regs[5]) == (target + 2, 128)


def setup_guest(root, source, executable, *, assembler_options=()):
    obj, elf = root / "guest.o", root / "guest.elf"
    subprocess.run(["arm-none-eabi-as", *assembler_options, source, "-o", obj], check=True)
    subprocess.run(["arm-none-eabi-ld", "-Ttext=0x08004000", "-e", "reset", obj, "-o", elf],
                   check=True)
    syms = subprocess.check_output(["arm-none-eabi-nm", elf], text=True)
    symbols = {name: int(addr, 16) for addr, _, name in
               (line.split() for line in syms.splitlines() if len(line.split()) == 3)}
    args = ["setarch", os.uname().machine, "-R", executable, "-M", "cortexm,memory-backend=ram0",
            "-cpu", "cortex-m4", "-m", "32M", "-object", "memory-backend-ram,id=ram0,size=32M",
            "-global", "cortexm-soc.ram_baseaddr0=0x20000000", "-global",
            "armv7m.init-nsvtor=0x08004000", "-display", "none", "-icount",
            "shift=4,sleep=off,align=off", "-semihosting-config", "enable=on,target=native",
            "-kernel", elf]

    def command(cache):
        return args + ["-accel", f"tcg,thread=single,tb-size=32,supercache={cache}"]

    env = {k: v for k, v in os.environ.items() if not k.startswith(("QEMU_SC", "QEMU_TB"))}
    env.update(QEMU_TB_DIRECT_BL="on",
               QEMU_SCOPT_SEALED_RANGES="8004400-8004402,8004800-8004802",
               QEMU_SCOPT_SEALED_TRACE=str(root / "coverage"))
    return elf, symbols, command, env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    parser.add_argument("--pcrel", action="store_true", help="Exercise ordinary PC-relative translation.")
    parser.add_argument("--pure-static", choices=("branch", "fallthrough"),
                        help="Exercise the non-linking exit in ordinary PC-relative translation.")
    args = parser.parse_args()
    executable = args.qemu.resolve(strict=True)
    source = Path(__file__).with_suffix(".S")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        asm = ["--defsym", "SCOPT_PURE_STATIC=1"] if args.pure_static else []
        if args.pure_static == "fallthrough":
            asm.extend(("--defsym", "SCOPT_PAGE_FALLTHROUGH=1"))
        elf, symbols, command, env = setup_guest(root, source, executable, assembler_options=asm)
        pcrel = bool(args.pcrel or args.pure_static)
        if pcrel:
            env.pop("QEMU_SCOPT_SEALED_RANGES")
            env.pop("QEMU_SCOPT_SEALED_TRACE")
        capture, scm, candidate = root / "capture.sc", root / "capture.scm", root / "candidate.sc"
        reference = root / "control.trace"
        run(command(capture) + ["-d", "exec,cpu", "-D", reference], env | {"QEMU_SC_CAPTURE": str(scm)})
        host_source = publish_fixture(capture, scm, candidate, symbols, elf, executable, pcrel=pcrel,
                                      pure_static=bool(args.pure_static))
        trace = root / "trace"
        stats = root / "restore.json"
        run(command(candidate) + ["-d", "exec,cpu", "-D", trace], env | {"QEMU_SC_RESTORE_STATS": str(stats)})
        assert json.loads(stats.read_bytes())["direct_bl_links_installed"] > 0
        log = trace.read_text()
        control = interrupt_state(reference.read_text(), symbols["memfault"])
        assert interrupt_state(log, symbols["memfault"]) == control and control[0] >= 2
        target = re.search(rf"Trace 0: (0x[0-9a-f]+) \[[^/]+/0*{symbols['target']:x}/", log)
        assert target and f"Linking TBs {host_source:#x} index 0 -> {target[1]}" in log
        debug_replay(command(candidate), env, root, lambda gdb: warm_breakpoint(gdb, symbols))
        # Wrong-mode replay discards the cache and performs ordinary translation.
        wrong = root / "wrong-mode.sc"
        shutil.copyfile(candidate, wrong)
        wrong_env = env | {"QEMU_TB_DIRECT_BL": "off"}
        if "QEMU_SCOPT_SEALED_RANGES" in env:
            wrong_env["QEMU_SCOPT_SEALED_TRACE"] = str(root / "wrong.coverage")
        out = run(command(wrong), wrong_env)
        assert "discarding v7 file: runtime signature" in out
        transfer = args.pure_static or "multi-instruction BL"
        print(f"Passed {transfer} linking, {control[0]} SysTick interrupts "
              f"(stacked-PC checksum {control[1]:08x}), MPU XN, warm breakpoint, step and option mismatch")


if __name__ == "__main__":
    main()
