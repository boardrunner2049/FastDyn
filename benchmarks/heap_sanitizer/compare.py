"""Time the FreeRTOS queue interval in counterbalanced fresh-process blocks."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import itertools
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import time


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def environment(checkout):
    return dict(os.environ, FASTDYN_REPO_ROOT=str(checkout),
                PYTHONPATH=str(checkout / "src"),
                FASTDYN_QEMU=str(checkout / "third_party/common/qemu/build/qemu-system-arm"))


def pairs(args, root, stream):
    configs = Path("configs/heap_sanitizer")
    for block in range(args.pairs):
        for mode in (("baseline_pair", "pair") if block % 2 == 0 else ("pair", "baseline_pair")):
            dest = args.output / f"{block}-{mode}"
            before_cpu, start = child_cpu(), time.perf_counter_ns()
            if mode == "pair":
                subprocess.run([sys.executable, "tools/heap_sanitizer_pair.py",
                                "--left", configs / "left.toml", "--right", configs / "right.toml",
                                "--output", dest], env=environment(root),
                               check=True, stdout=subprocess.DEVNULL, timeout=120)
            else:
                dest.mkdir()

                def original(side):
                    work = dest / side
                    env = dict(environment(args.reference.resolve()), FASTDYN_MONITOR_PORT="0",
                               FASTDYN_QMP_SOCKET=str(work / "qmp.sock"),
                               FASTDYN_QEMU_MEMORY_DIR=str(work / "memory"))
                    with (dest / f"{side}.log").open("w") as log:
                        subprocess.run(["fastdyn", "-q", "run", "-c", configs / "baseline.toml",
                                        "-o", work], env=env, check=True, timeout=30,
                                       stdout=log, stderr=subprocess.STDOUT)

                with ThreadPoolExecutor(2) as pool:
                    list(pool.map(original, ("first", "second")))
            sample = dict(block=block, mode=mode, wall_ns=time.perf_counter_ns() - start,
                          child_cpu_seconds=child_cpu() - before_cpu)
            if mode == "pair":
                for side in ("left", "right"):
                    data = json.loads((dest / side / "run-artifacts/heap_sanitizer/result.json").read_text())
                    if (data["status"], data["allocations"], data["frees"]) != ("completed", 70, 64):
                        raise RuntimeError(data)
                    sample[f"{side}_vcpu_ns"] = data["vcpu_thread_ns"]
            print(json.dumps(sample), file=stream, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path, help="built original FastDyn checkout")
    parser.add_argument("output", type=Path, help="new output directory")
    parser.add_argument("--blocks", type=int, default=30)
    parser.add_argument("--pairs", type=int, default=0)
    args = parser.parse_args()
    root = Path.cwd()
    args.output.mkdir(parents=True)
    orders = list(itertools.permutations(("baseline", "left", "right")))
    with (args.output / "samples.jsonl").open("x") as stream:
        for block in range(args.blocks):
            for mode in orders[block % len(orders)]:
                checkout = args.reference.resolve() if mode == "baseline" else root
                env = environment(checkout)
                work = args.output / f"{block}-{mode}"
                start = time.perf_counter_ns()
                result = subprocess.run(
                    ["fastdyn", "-q", "run", "-c", f"configs/heap_sanitizer/{mode}.toml",
                     "-o", work], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, timeout=30)
                wall = time.perf_counter_ns() - start
                (args.output / f"{block}-{mode}.log").write_text(result.stdout)
                result.check_returncode()
                if mode == "baseline":
                    elapsed = re.search(r"\[BENCH\]\[queue_workload\] elapsed_ns=(\d+).*work_units=2", result.stdout)
                    if elapsed is None:
                        raise RuntimeError(result.stdout)
                    stats = {"guest_interval_ns": int(elapsed[1])}
                else:
                    stats = json.loads((work / "run-artifacts/heap_sanitizer/result.json").read_text())
                    if (stats["status"], stats["allocations"], stats["frees"]) != ("completed", 70, 64):
                        raise RuntimeError(stats)
                print(json.dumps(dict(stats, block=block, mode=mode, wall_ns=wall)), file=stream, flush=True)
        pairs(args, root, stream)


if __name__ == "__main__":
    main()
