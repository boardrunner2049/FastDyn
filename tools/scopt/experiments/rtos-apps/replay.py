"""Replay one trusted RTOS image. Requires Linux x86-64, Python 3.10+ and cc."""
import argparse
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time

import operation_review

HERE = Path(__file__).resolve().parent
BOARDS = {
    "zephyr": ("mps2-an385", "cortex-m3", {"mbedTLS": "RESULT t 0", "FatFs": "RESULT f 0"}),
    "freertos": ("mps2-an385", "cortex-m3", {"lwIP-httpd": "RESULT h 0"}),
    **{name: ("mps2-an385", "cortex-m3", {name: "RESULT service 0"})
       for name in ("mongoose", "bearssl", "wolfssl")},
    **{name: ("mps2-an385", "cortex-m3", {"first": "RESULT first 1",
                                       "sequential": "RESULT sequential 64",
                                       "server": "RESULT server 16"})
       for name in ("mongoose-load", "lwip-load")},
    **{name: ("mps2-an385", "cortex-m3", {}) for name in operation_review.SERVICES},
    "nuttx-size-review": ("mps2-an500", "cortex-m7", {}),
    "nuttx-review": ("mps2-an500", "cortex-m7", {}),
    "nuttx": ("mps2-an500", "cortex-m7", {}),
}


def qmp(stream, command):
    stream.write(json.dumps({"execute": command, "id": command}).encode() + b"\n")
    while True:
        response = json.loads(stream.readline())
        if response.get("id") == command:
            return response["return"]


def check_results(board, console):
    data = console.read_text(errors="replace").splitlines()
    if "ALLDONE" not in data or any("CMDERR" in line for line in data):
        raise ValueError(f"Guest command failed. See {console}")
    if board != "nuttx":
        jobs = BOARDS[board][2]
        for name, line in jobs.items():
            if line not in data:
                raise ValueError(f"{name} failed. See {console}")
        return list(jobs)

    jobs = json.loads((HERE / "nuttx-jobs.json").read_text())
    sections = re.split(r"(?m)^APP (\d+)\n", "\n".join(data))
    for index, job in enumerate(jobs):
        label, body = sections[1 + 2 * index:3 + 2 * index]
        checks = [value for _, value in job.get("verify", [])]
        if "expect" in job:
            checks.append(job["expect"])
        if int(label) != index + 1 or not checks or any(value not in body for value in checks):
            raise ValueError(f"{job['name']} failed. See {console}")
    if len(sections) != 2 * len(jobs) + 1:
        raise ValueError("Unexpected guest job count")
    return [job["name"] for job in jobs]


def run(args, tmp, out):
    machine, cpu, _ = BOARDS[args.board]
    if args.firmware:
        elf = args.firmware.resolve(strict=True)
    else:
        elf = tmp / "firmware.elf"
        with gzip.open(HERE / "images" / (args.board + ".elf.gz"), "rb") as src:
            elf.write_bytes(src.read())
    observer = args.observer.resolve() if args.observer else tmp / "clock.so"
    if not args.observer:
        subprocess.run(["cc", "-O2", "-shared", "-fPIC", str(HERE / "vcpu-clock.c"),
                    "-o", str(observer), "-ldl"], check=True)
    accel = "tcg,thread=single,tb-size=96"
    if args.cache:
        cache = tmp / "private.sc"
        subprocess.run(["cp", "--reflink=auto", str(args.cache), str(cache)], check=True)
        accel += ",supercache=" + str(cache)
    if args.record:
        accel += ",supercache=" + str(args.record.resolve())
    qemu = shutil.which(args.qemu)
    if not qemu:
        raise ValueError(f"Missing QEMU executable {args.qemu}")
    qemu = str(Path(qemu).resolve())
    sock = tmp / "qmp"
    argv = ["setarch", "x86_64", "-R", qemu, "-M", machine, "-cpu", cpu,
            "-kernel", str(elf), "-display", "none", "-monitor", "none", "-serial", "stdio",
            "-icount", "shift=4,sleep=off", "-accel", accel, "-S", "-qmp",
            f"unix:{sock},server=on,wait=off", "-semihosting-config", "enable=on,target=native"]
    env = dict(os.environ, LD_PRELOAD=str(observer), RTOS_APP_CLOCK=str(out / "clock.bin"))
    if args.capture:
        env["QEMU_SC_CAPTURE"] = str(out / "capture.scm")
    console = out / "console.log"
    with console.open("wb", buffering=0) as log, socket.socket(socket.AF_UNIX) as link:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, cwd=out, env=env)
        try:
            end = time.monotonic() + args.timeout
            link.settimeout(args.timeout)
            while True:
                try:
                    link.connect(str(sock))
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if proc.poll() is not None or time.monotonic() >= end:
                        raise RuntimeError(f"QEMU startup failed. See {console}")
                    time.sleep(0.01)
            with link.makefile("rwb", buffering=0) as io:
                json.loads(io.readline())
                qmp(io, "qmp_capabilities")
                cpu_info, = qmp(io, "query-cpus-fast")
                tid = cpu_info["thread-id"]
                if not (Path("/proc") / str(tid) / "exe").samefile(qemu):
                    raise ValueError("Unexpected vCPU executable")
                qmp(io, "cont")
                while b"ALLDONE\n" not in console.read_bytes().replace(b"\r", b""):
                    if proc.poll() is not None or time.monotonic() >= end:
                        raise RuntimeError(f"Guest did not finish. See {console}")
                    time.sleep(0.02)
                if (args.cache or args.record) and b"supercache: discarding" in console.read_bytes():
                    raise ValueError("Runtime rejected cache. Check the QEMU and observer identities.")
                if args.board in operation_review.BOARDS:
                    spans = operation_review.windows(args.board, console.read_text(errors="replace"))
                else:
                    jobs = ["empty", *check_results(args.board, console)]
                    spans = {job: (2*i, 2*i+1) for i, job in enumerate(jobs)}
                events = list(struct.iter_unpack("=QQQ", (out / "clock.bin").read_bytes()))
                markers = list(struct.iter_unpack("<IIII", (out / "markers.bin").read_bytes()))
                ids = range(1, max(end for _, end in spans.values()) + 2)
                if markers != [(0x54505041, 0x31454D49, i, 0xA713B99E) for i in ids]:
                    raise ValueError("Guest boundary sequence mismatch")
                if [(i, thread) for i, thread, ns in events] != [(i, tid) for i in ids]:
                    raise ValueError("Missing timestamp or unexpected vCPU thread")
                results = {job: events[end][2] - events[start][2] for job, (start, end) in spans.items()}
                if min(results.values()) <= 0:
                    raise ValueError("Invalid CPU time delta")
                qmp(io, "quit")
                proc.wait(timeout=15)
                return results
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=BOARDS)
    parser.add_argument("--reverse", action="store_true", help="Reverse the NuttX operation-review command order")
    parser.add_argument("--firmware", type=Path, help="Trusted firmware ELF built for this workload")
    parser.add_argument("--qemu", default="qemu-system-arm")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cache", type=Path, help="Replay a private copy of an existing cache")
    mode.add_argument("--record", type=Path, help="Record or extend an ordinary cache at this path")
    parser.add_argument("--capture", action="store_true", help="Write the SCOPT capture sidecar")
    parser.add_argument("--observer", type=Path, help="Persistent clock.so used to train the cache")
    parser.add_argument("--out", required=True, type=Path, help="New output directory")
    parser.add_argument("--timeout", type=float, default=120)
    args = parser.parse_args()
    if (args.cache or args.record) and not args.observer:
        parser.error("Cached runs require --observer pointing to the same library used for training")
    if args.firmware is None and not (HERE / "images" / (args.board + ".elf.gz")).is_file():
        parser.error("Supply --firmware from network-services/build.py for this workload")
    if args.reverse and args.board != "nuttx-review":
        parser.error("--reverse is supported for the NuttX operation review")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    if args.reverse:
        (out / "reverse.flag").touch()
    with tempfile.TemporaryDirectory() as tmp:
        results = run(args, Path(tmp), out)
    output = json.dumps(results, indent=2)
    (out / "result.json").write_text(output + "\n")
    print(output)
