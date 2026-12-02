"""Run a bounded allocator-entry census through FastDyn's public run API."""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import traceback

import psutil

from fastdyn import paths
from fastdyn.runner import run_config


ACTIVITY = {"freertos": "vTaskDelay", "threadx": "_tx_thread_sleep",
            "zephyr": "z_impl_k_sleep", "chibios": "__port_switch",
            "nuttx": "nsh_main", "rtthread": "finsh_thread_entry"}


def run_one(config: str, work: str, seconds: float, log: str, stimulus=None) -> None:
    """Run in a fresh Python process with an explicit observation-window stop."""
    timers = []
    stop = threading.Event()
    readers = []

    def exercise_shell(handle):
        issued = completed = 0
        pending = False
        buffer = b""
        error = None
        prompts = stimulus.get("prompts", [stimulus["prompt"]] * (len(stimulus["commands"]) + 1))
        if len(prompts) != len(stimulus["commands"]) + 1 or not all(prompts):
            raise ValueError("serial dialogue requires one ready/completion marker per step")
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(.1)
                while not stop.is_set():
                    try:
                        connection.connect(stimulus["socket"])
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        stop.wait(.02)
                with open(stimulus["serial"], "wb") as output:
                    while not stop.is_set():
                        try:
                            data = connection.recv(4096)
                        except socket.timeout:
                            continue
                        if not data:
                            break
                        output.write(data)
                        output.flush()
                        buffer = (buffer + data)[-65536:]
                        marker = prompts[issued].encode()
                        if marker not in buffer:
                            continue
                        buffer = b""
                        if pending:
                            completed += 1
                        if issued == len(stimulus["commands"]):
                            break
                        connection.sendall((stimulus["commands"][issued] +
                                            stimulus.get("line_ending", "\n")).encode())
                        issued += 1
                        pending = True
        except OSError as exc:
            error = str(exc)
        Path(stimulus["result"]).write_text(json.dumps(dict(
            issued=issued, completed=completed, error=error,
            commands=stimulus["commands"], prompt=stimulus["prompt"])))
        if completed == len(stimulus["commands"]):
            handle.shutdown()

    def adjust(handle):
        if not shutil.which("lsof"):
            raise RuntimeError("FastDyn shutdown requires lsof; install it before running the census")
        for machine in handle.machines.values():
            if not machine.qemu_target_opts.monitor_port:
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    machine.qemu_target_opts.monitor_port = sock.getsockname()[1]
        timer = threading.Timer(seconds, handle.shutdown)
        timer.daemon = True
        timers.append(timer)
        timer.start()
        if stimulus:
            reader = threading.Thread(target=exercise_shell, args=(handle,), daemon=True)
            readers.append(reader)
            reader.start()

    with open(log, "w", encoding="utf-8") as output:
        os.dup2(output.fileno(), 1)
        os.dup2(output.fileno(), 2)
        try:
            run_config(config, work, adjust=adjust)
        finally:
            stop.set()
            for timer in timers:
                timer.cancel()
            for reader in readers:
                reader.join(6)


def configuration(root: Path, target: str, output: Path, binary: Path | None) -> str:
    """Create a private-memory profiling configuration from a runnable example."""
    activity = "zbus_chan_pub" if target == "zephyr-zbus" else ACTIVITY[target.split("-")[0]]
    target = target.split("-")[0]  # e.g. zephyr-zbus uses the Zephyr board/ABI profile
    if target == "freertos":
        text = (root / "configs/heap_sanitizer/left.toml").read_text(encoding="utf-8")
        text = text.split("[CPU.cpu0.plugins.heap_sanitizer]")[0]
    else:
        text = (root / f"configs/introspection/{target}.toml").read_text(encoding="utf-8")
        text = text.split("[CPU.cpu0.plugins.introspection]")[0]
    # Use a private RAM backend, QMP path and monitor port even for sequential runs.
    lines = [line for line in text.splitlines()
             if not line.startswith(("memory_file =", "share =", "qmp_socket =", "monitor_port ="))]
    text = "\n".join(lines).replace('backend = "file"', 'backend = "ram"')
    text = text.replace('backend = "ram"', 'backend = "ram"\nshare = false')
    text = text.replace('serial = "none"', f'serial = {json.dumps("file:" + str(output / "guest.log"))}')
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    text = text.replace("[Machine]", f'[Machine]\nmonitor_port = {port}\n'
                        f'qmp_socket = {json.dumps(str(output / "qmp.sock"))}')
    if binary:
        text = "\n".join(f"binary = {json.dumps(str(binary.resolve()))}" if line.startswith("binary =")
                         else line for line in text.splitlines())
    return text + (f'\n[CPU.cpu0.plugins.heap_profile]\nenabled = true\n'
                   f'allocator_model = "{target}"\nactivity_symbols = ["{activity}"]\n')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=lambda p: Path(p).resolve())
    parser.add_argument("--targets", nargs="+", default=[
        "freertos", "threadx", "chibios", "zephyr", "nuttx", "rtthread"])
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--binaries", type=Path, help="JSON mapping target to source-built ELF path")
    parser.add_argument("--commands", type=Path, help="one guest shell command per line")
    parser.add_argument("--prompt", help="exact guest prompt required before each command")
    args = parser.parse_args()
    if args.seconds < 2 or args.repetitions < 1:
        parser.error("seconds must be >=2 and repetitions >=1")
    if args.commands and (len(args.targets) != 1 or not args.prompt):
        parser.error("commands require one target and an explicit prompt")
    root = paths.repo_root()
    os.chdir(root)
    args.output.mkdir(parents=True, exist_ok=False)
    binaries = json.loads(args.binaries.read_text()) if args.binaries else {}
    metadata = dict(schema="fastdyn.heap_census/1", diagnostic=True,
                    interval=("boot followed by acknowledged shell commands" if args.commands else
                              "bounded wall window including boot; not completed application operations"),
                    seconds=args.seconds, repetitions=args.repetitions, host=platform.platform(),
                    affinity=sorted(os.sched_getaffinity(0)),
                    revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                    qemu_revision=subprocess.check_output(
                        ["git", "-C", "third_party/common/qemu", "rev-parse", "HEAD"], text=True).strip(),
                    plugin_sha256=hashlib.sha256((root / "build/libfastdyn.so").read_bytes()).hexdigest())
    (args.output / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    with (args.output / "census.jsonl").open("x", encoding="utf-8") as out:
        for repeat in range(args.repetitions):
            for target in args.targets:
                case = args.output / f"{target}-{repeat}"
                case.mkdir()
                binary = Path(binaries[target]) if target in binaries else None
                config = case / "config.toml"
                config.write_text(configuration(root, target, case, binary), encoding="utf-8")
                stimulus = None
                if args.commands:
                    commands = args.commands.read_text().splitlines()
                    if not commands or any(not c or len(c) > 128 for c in commands):
                        raise ValueError("commands must contain nonempty lines of at most 128 characters")
                    stimulus = dict(commands=commands, prompt=args.prompt, socket=str(case / "uart"),
                                    serial=str(case / "guest.log"), result=str(case / "stimulus.json"))
                    config.write_text(config.read_text().replace(
                        json.dumps("file:" + str(case / "guest.log")),
                        json.dumps("unix:" + stimulus["socket"] + ",server=on,wait=on")))
                child = multiprocessing.get_context("spawn").Process(
                    target=run_one, args=(str(config), str(case / "work"), args.seconds, str(case / "run.log"), stimulus))
                start = time.monotonic()
                child.start()
                child.join(args.seconds + 60)
                if child.is_alive():
                    # A harness failure is never recorded as a zero-call sample.
                    for member in psutil.Process(child.pid).children(recursive=True):
                        try:
                            member.send_signal(signal.SIGINT)
                        except psutil.NoSuchProcess:
                            pass
                    child.terminate()
                    child.join()
                    raise RuntimeError(f"census harness hung: {case}")
                row = dict(target=target, repeat=repeat, wall_seconds=time.monotonic() - start,
                           exit_code=child.exitcode, artifact=str(case), status="run_error")
                artifacts = case / "work/run-artifacts/heap_profile"
                try:
                    manifest = json.loads((artifacts / "manifest.json").read_text())
                    counts = json.loads((artifacts / "counts.json").read_text())
                    row.update(manifest=manifest, counts=counts,
                               status=counts["status"] if child.exitcode == 0 else "run_error")
                    serial = (case / "guest.log").read_text(errors="replace")
                    row["guest_serial_sha256"] = hashlib.sha256(serial.encode()).hexdigest()
                    row["activity_calls"] = {entry["symbol"]: count["calls"] for entry, count in
                                             zip(manifest["entries"], counts["entries"])
                                             if entry["kind"] == "activity"}
                    if re.search(r"Assertion failed|ASSERTION FAIL|[Pp][Aa][Nn][Ii][Cc]|FATAL ERROR", serial):
                        row["status"] = "guest_failure"
                    elif not any(row["activity_calls"].values()):
                        row["status"] = "activity_unverified"
                    if stimulus:
                        row["stimulus"] = json.loads(Path(stimulus["result"]).read_text())
                        row["input_sha256"] = hashlib.sha256(args.commands.read_bytes()).hexdigest()
                        if row["stimulus"]["completed"] != len(stimulus["commands"]) and row["status"] == "observed":
                            row["status"] = "stimulus_incomplete"
                except (OSError, ValueError):
                    row["error"] = traceback.format_exc()
                print(json.dumps(row), file=out, flush=True)
                print(target, repeat, row["status"], flush=True)


if __name__ == "__main__":
    main()
