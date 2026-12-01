"""Compile small Cortex-M probes and check their terminal structured results."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
BOARD = Path("tests/firmwares/freertos_stm32f429i_discovery")
FIRMWARE = "tests/binaries/heap_sanitizer/queue_workload.elf"


def run(args, test):
    name, side, case, write, page, offset, reason = test
    dest = args.output / name
    dest.mkdir()
    elf = dest / "probe.elf"
    subprocess.run([
        "arm-none-eabi-gcc", "-mcpu=cortex-m4", "-mthumb", "-O1", "-g", "-ffreestanding",
        "-nostdlib", f"-DCASE={case}", f"-DWRITE={write}", f"-DINDEX={page}",
        f"-DOFFSET={offset}", str(HERE / "probe.c"), f"-Wl,-T,{BOARD}/stm32f429_flash.ld",
        "-o", str(elf),
    ], check=True)
    cfg = Path(f"configs/heap_sanitizer/{side}.toml").read_text()
    cfg = cfg.replace(FIRMWARE, str(elf)).replace("STM32F429", "generic-cortexm")
    cfg = cfg.replace('"vTaskDelay"', '"probe_done"').replace("finish_hits = 2", "finish_hits = 1")
    if args.preallocate:
        bins = "[{size = 4096, count = 8}, {size = 12288, count = 2}]"
        if case == 12:
            bins = "[{size = 12288, count = 1}]"
        cfg += f"\npreallocate = {bins}\n"
    if case == 12:
        cfg = cfg.replace("history_limit = 1024", "history_limit = 1")
    if case in (5, 11):
        cfg = cfg.replace("[Machine]", f'[Machine]\nsupercache = "{dest}/tcg.cache"\n'
                                      'supercache_flat = true')
    config = dest / "probe.toml"
    config.write_text(cfg)
    runs = 2 if case in (5, 11) else 1
    for attempt in range(runs):
        work = dest / f"run-{attempt}"
        with (dest / f"console-{attempt}").open("w") as log:
            proc = subprocess.run(["fastdyn", "-q", "run", "-c", config, "-o", work],
                                  stdout=log, stderr=subprocess.STDOUT, timeout=30)
        manifest = json.loads((work / "run-artifacts/heap_sanitizer/manifest.json").read_text())
        assert manifest["reason"] == reason, (name, manifest)
        assert (proc.returncode == 0) == (reason == "workload_endpoint"), (name, proc.returncode)
        if reason in ("use_after_free", "spatial_guard"):
            assert manifest["access"] == ("write" if write else "read"), (name, manifest)
            assert 0x08000000 <= manifest["pc"] < 0x08100000, (name, manifest)
            if case in (5, 11):
                assert manifest["address"] == manifest["pointer"] + 4096 * page + offset
                assert manifest["free_return_pc"] and manifest["allocation_id"] == 1
        if case == 0:
            assert manifest["allocations"] == manifest["frees"] == 9
        if args.preallocate:
            assert manifest["preallocated_slots"] == (1 if case == 12 else 10)
            assert manifest["preallocated_hits"] > 0
            if case == 13:
                assert manifest["allocations"] > manifest["preallocated_hits"]
        if case == 14:
            assert "allocation_id" not in manifest
    return name


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=lambda s: Path(s).resolve())
    p.add_argument("--preallocate", action="store_true", help="exercise guarded bins and fallback")
    args = p.parse_args()
    args.output.mkdir(parents=True)
    tests = []
    def add(side, case, reason, write=0, page=0, offset=0):
        tests.append((f"{side}-{case}-{write}-{page}-{offset}", side, case, write, page, offset, reason))
    for side in ("left", "right"):
        for case in (0, 10):
            add(side, case, "workload_endpoint")
        for write in (0, 1):
            add(side, 1, "spatial_guard", write)
            add(side, 2, "spatial_guard", write)
            add(side, 4, "spatial_guard", write)
            for page in range(3):
                add(side, 5 if page == 1 else 11, "use_after_free", write, page, 7 if page else 0)
    add("right", 3, "workload_endpoint", 1)
    if args.preallocate:
        for side in ("left", "right"):
            add(side, 13, "workload_endpoint")
            add(side, 14, "unallocated_arena")
    for case, reason in [(6, "double_free"), (7, "interior_free"), (8, "invalid_free"),
                         (9, "slot_budget"), (12, "slot_budget")]:
        add("left", case, reason)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(lambda test: run(args, test), tests):
            print(result, flush=True)


if __name__ == "__main__":
    main()
