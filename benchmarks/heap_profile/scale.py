"""Measure allocation-count pressure with identical FreeRTOS binaries per comparison."""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
import platform
from pathlib import Path
import re
import subprocess
import time

import psutil
from elftools.elf.elffile import ELFFile

from fastdyn import paths
from census import run_one


PIN = "dbf70559b27d39c1fdb68dfb9a32140b6a6777a0"


def build(root: Path, kernel: Path, out: Path, calls: int, batch: int) -> None:
    board = root / "tests/firmwares/freertos_stm32f429i_discovery"
    command = ["arm-none-eabi-gcc", "-mcpu=cortex-m4", "-mthumb", "-mfpu=fpv4-sp-d16",
               "-mfloat-abi=hard", "-g", "-O0", "-ffreestanding", "-ffunction-sections",
               "-fdata-sections", "-nostdlib", f"-DSCALE_CALLS={calls}", f"-DSCALE_BATCH={batch}",
               f"-I{board}", f"-I{kernel / 'include'}", f"-I{kernel / 'portable/GCC/ARM_CM4F'}",
               str(board / "main.c"), str(root / "benchmarks/heap_profile/queue_scale.c"),
               *(str(kernel / f) for f in ["tasks.c", "list.c", "queue.c", "portable/GCC/ARM_CM4F/port.c",
                                          "portable/MemMang/heap_4.c"]),
               "-Wl,--wrap=vTaskDelay,--gc-sections", f"-Wl,-T,{board / 'stm32f429_flash.ld'}",
               "-lgcc", "-o", str(out)]
    subprocess.run(command, check=True, capture_output=True)
    out.with_suffix(".build.json").write_text(json.dumps(command, indent=2) + "\n")


def config(root: Path, binary: Path, mode: str, calls: int) -> str:
    with binary.open("rb") as stream:
        symbols = {s.name: s.entry.st_value & ~1 for s in ELFFile(stream).get_section_by_name(".symtab").iter_symbols()}
    text = (root / "configs/heap_sanitizer/left.toml").read_text().split("[CPU.cpu0.plugins.heap_sanitizer]")[0]
    text = "\n".join(f"binary = {json.dumps(str(binary))}" if line.startswith("binary =") else line
                     for line in text.splitlines())
    if mode in {"baseline", "profile"}:
        text += (f'\n[[CPU.cpu0.virtuals]]\nat = "{symbols["Reset_Handler"]:#x}"\n'
                 'instruction = "benchmark_start"\n'
                 f'[[CPU.cpu0.virtuals]]\nat = "{symbols["heap_scale_done"]:#x}"\n'
                 'instruction = "benchmark_end"\nargs = ["0"]\n')
        if mode == "profile":
            text += '\n[CPU.cpu0.plugins.heap_profile]\nenabled = true\nallocator_model = "freertos"\n'
    else:
        text += (f'\n[CPU.cpu0.plugins.heap_sanitizer]\nenabled = true\nplacement = "{mode}"\n'
                 'allocator_model = "freertos"\narena_base = 0x60000000\narena_size = 0x20000000\n'
                 f'history_limit = {calls + 64}\nfinish_at = "heap_scale_done"\nfinish_hits = 1\n')
    return text


def sample_memory(child) -> dict:
    peak, samples = 0, 0
    tree_peak = 0
    frontend_peak = 0
    peak_members = []
    while child.is_alive():
        total = 0
        has_qemu = False
        current_members = []
        try:
            parent = psutil.Process(child.pid)
            members = list({p.pid: p for p in [parent, *parent.children(recursive=True)]}.values())
        except psutil.Error:
            members = []
        for process in members:
            try:
                memory = process.memory_full_info()
                total += memory.pss
                current_members.append(dict(pid=process.pid, name=process.name(), pss=memory.pss, rss=memory.rss))
                if process.pid == child.pid:
                    frontend_peak = max(frontend_peak, memory.pss)
                if "qemu-system-" in process.name():
                    has_qemu = True
                    # VmHWM retains a peak observed between sampler polls, until exit.
                    status = Path(f"/proc/{process.pid}/status").read_text()
                    high = int(re.search(r"VmHWM:\s+(\d+)", status)[1]) * 1024
                    peak = max(peak, high)
                    samples += 1
            except (psutil.Error, OSError, TypeError):
                pass
        # Before exec, vfork can expose the same Python address space through two
        # /proc entries. Summing their PSS double-counts that address space.
        if has_qemu and total > tree_peak:
            tree_peak = total
            peak_members = current_members
        time.sleep(.001)
    return dict(qemu_rss_peak=peak, tree_pss_peak=tree_peak, samples=samples,
                tree_peak_members=peak_members,
                frontend_pss_peak=frontend_peak,
                tree_scope="frontend + QEMU during QEMU execution; excludes pre-exec clones",
                caveat="sampled; final process peak can be missed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=lambda p: Path(p).resolve())
    parser.add_argument("--kernel", type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--calls", nargs="+", type=int, default=[64, 640, 6400, 32000])
    parser.add_argument("--batches", nargs="+", type=int, default=[1, 8, 64])
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--memory-repetitions", type=int, default=3)
    parser.add_argument("--memory-only", action="store_true")
    args = parser.parse_args()
    if subprocess.check_output(["git", "-C", args.kernel, "rev-parse", "HEAD"], text=True).strip() != PIN:
        parser.error(f"expected FreeRTOS-Kernel {PIN}")
    root = paths.repo_root()
    os.chdir(root)
    args.output.mkdir(parents=True, exist_ok=False)
    if (args.repetitions < 1 or args.memory_repetitions < 1 or
            any(n < 1 or n > 32000 for n in args.calls) or
            any(b < 1 or b > 64 or any(n % b for n in args.calls) for b in args.batches)):
        parser.error("positive repetitions; calls 1..32000, batches 1..64 dividing every call count")
    metadata = dict(schema="fastdyn.heap_scale/1", kernel=PIN, repetitions=args.repetitions,
                    host=platform.platform(),
                    plugin_sha256=hashlib.sha256((root / "build/libfastdyn.so").read_bytes()).hexdigest(),
                    qemu_sha256=hashlib.sha256((root / "third_party/common/qemu/build/qemu-system-arm").read_bytes()).hexdigest(),
                    memory_repetitions=args.memory_repetitions,
                    memory_sampler_version=2,
                    cpu_affinity=sorted(os.sched_getaffinity(0)),
                    supercache=False, cache_state="cold fresh process",
                    workload="introduced queue churn on FreeRTOS; not production corpus",
                    calls=args.calls, batches=args.batches,
                    compiler=subprocess.check_output(["arm-none-eabi-gcc", "--version"], text=True).splitlines()[0],
                    fastdyn_revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                    source_sha256=hashlib.sha256((root / "benchmarks/heap_profile/queue_scale.c").read_bytes()).hexdigest())
    (args.output / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    with (args.output / "scale.jsonl").open("x") as stream:
        for calls in args.calls:
            for batch in args.batches:
                binary = args.output / f"queue-{calls}-{batch}.elf"
                build(root, args.kernel, binary, calls, batch)
                digest = hashlib.sha256(binary.read_bytes()).hexdigest()
                profile_repeat = -args.memory_repetitions - 1
                for repeat in range(profile_repeat, 0 if args.memory_only else args.repetitions):
                    # First confirms entry sizes/counts; other negatives sample memory separately.
                    modes = ["profile"] if repeat == profile_repeat else ["baseline", "left", "right"]
                    if repeat >= 0:
                        modes = modes[repeat % 3:] + modes[:repeat % 3]
                    for mode in modes:
                        case = args.output / f"{calls}-{batch}-{repeat}-{mode}"
                        case.mkdir()
                        cfg = case / "config.toml"
                        cfg.write_text(config(root, binary, mode, calls))
                        child = multiprocessing.get_context("spawn").Process(
                            target=run_one, args=(str(cfg), str(case / "work"), 120, str(case / "run.log")))
                        started = time.monotonic_ns()
                        child.start()
                        memory = sample_memory(child) if profile_repeat < repeat < 0 else None
                        child.join(125)
                        if child.is_alive():
                            child.terminate()
                            child.join()
                            raise RuntimeError(f"run timed out: {case}")
                        if child.exitcode:
                            raise RuntimeError(f"run failed: {case}")
                        row = dict(calls=calls, batch=batch, mode=mode, repeat=repeat,
                                   wall_ns=time.monotonic_ns() - started, firmware_sha256=digest,
                                   diagnostic=repeat < 0, memory=memory)
                        artifact = case / "work/run-artifacts"
                        if mode in {"left", "right"}:
                            result = json.loads((artifact / "heap_sanitizer/result.json").read_text())
                            if (result["status"], result["allocations"], result["frees"]) != ("completed", calls + 6, calls):
                                raise RuntimeError(f"incomparable workload: {result}")
                            row["heap"] = result
                            row["guest_interval_ns"] = result["guest_interval_ns"]
                        else:
                            row["guest_interval_ns"] = int(re.search(r"elapsed_ns=(\d+)", (case / "run.log").read_text())[1])
                            if mode == "profile":
                                counts = json.loads((artifact / "heap_profile/counts.json").read_text())
                                if counts["status"] != "observed" or [e["calls"] for e in counts["entries"]] != [calls + 6, calls]:
                                    raise RuntimeError(f"bad census: {counts}")
                                row["counts"] = counts
                        print(json.dumps(row), file=stream, flush=True)
                        print(calls, batch, repeat, mode, row["guest_interval_ns"], flush=True)


if __name__ == "__main__":
    main()
