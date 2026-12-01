"""Compare on-demand slots with prepared guarded bins on the same build."""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
import subprocess
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=lambda value: Path(value).resolve())
    parser.add_argument("--blocks", type=int, default=30)
    parser.add_argument("--count", type=int, default=128)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    root = Path.cwd()
    modes = ("left", "left_bins", "right", "right_bins")
    for mode in modes:
        side = mode.split("_")[0]
        config = Path(f"configs/heap_sanitizer/{side}.toml").read_text()
        if mode.endswith("_bins"):
            config += f"\npreallocate = [{{size = 4096, count = {args.count}}}]\n"
        (args.output / f"{mode}.toml").write_text(config)
    metadata = {
        "schema": "fastdyn.guarded_bins_timing/1", "blocks": args.blocks,
        "bin_size": 4096, "bin_count": args.count,
        "cpu_affinity": sorted(os.sched_getaffinity(0)), "host": platform.platform(),
        "fastdyn_revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "firmware_sha256": hashlib.sha256(
            Path("tests/binaries/heap_sanitizer/queue_workload.elf").read_bytes()).hexdigest(),
        "qemu_sha256": hashlib.sha256(
            Path("third_party/common/qemu/build/qemu-system-arm").read_bytes()).hexdigest(),
        "plugin_sha256": hashlib.sha256(Path("build/libfastdyn.so").read_bytes()).hexdigest(),
        "source_sha256": {
            name: hashlib.sha256(Path(name).read_bytes()).hexdigest()
            for name in (
                "virtuals/heap_sanitizer/runtime/heap_sanitizer.c",
                "virtuals/heap_sanitizer/host/preprocessor.py",
                "third_party/common/qemu/plugins/api-system.c",
                "third_party/common/qemu/include/qemu/plugin-spans.h",
            )
        },
    }
    orders = list(itertools.permutations(modes))
    with (args.output / "samples.jsonl").open("x") as stream:
        print(json.dumps(metadata), file=stream, flush=True)
        for block in range(args.blocks):
            for mode in orders[block % len(orders)]:
                work = args.output / f"{block}-{mode}"
                start = time.perf_counter_ns()
                with (args.output / f"{block}-{mode}.log").open("w") as log:
                    subprocess.run([
                        "fastdyn", "-q", "run", "-c", args.output / f"{mode}.toml", "-o", work,
                    ], cwd=root, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=30)
                wall = time.perf_counter_ns() - start
                result = json.loads((work / "run-artifacts/heap_sanitizer/result.json").read_text())
                if (result["status"], result["allocations"], result["frees"]) != ("completed", 70, 64):
                    raise RuntimeError(result)
                expected = min(args.count, 70) if mode.endswith("_bins") else 0
                if result["preallocated_hits"] != expected:
                    raise RuntimeError(result)
                print(json.dumps(dict(result, mode=mode, block=block, wall_ns=wall)),
                      file=stream, flush=True)


if __name__ == "__main__":
    main()
