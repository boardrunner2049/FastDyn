"""Verify entry ABI, indirect calls, nested wrappers and size overflow in a guest."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

from elftools.elf.elffile import ELFFile
from fastdyn import paths


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=lambda p: Path(p).resolve())
    parser.add_argument("--model", choices=["libc", "zephyr", "riot"], default="libc")
    args = parser.parse_args()
    root = paths.repo_root()
    args.output.mkdir(parents=True, exist_ok=False)
    binary = args.output / "probe.elf"
    subprocess.run(["arm-none-eabi-gcc", "-mcpu=cortex-m4", "-mthumb", "-O1", "-g",
                    "-ffreestanding", "-nostdlib", root / "tests/integration/heap_profile/probe.c",
                    f"-Wl,-T,{root}/tests/firmwares/freertos_stm32f429i_discovery/stm32f429_flash.ld",
                    "-o", binary], check=True)
    with binary.open("rb") as stream:
        symbols = {s.name: s.entry.st_value & ~1 for s in ELFFile(stream).get_section_by_name(".symtab").iter_symbols()}
    config = (root / "configs/heap_sanitizer/left.toml").read_text().split("[CPU.cpu0.plugins.heap_sanitizer]")[0]
    config = config.replace("tests/binaries/heap_sanitizer/queue_workload.elf", str(binary))
    config += f'\n[CPU.cpu0.plugins.heap_profile]\nenabled = true\nallocator_model = "{args.model}"\n'
    for symbol, instruction, arg in [("Reset_Handler", "benchmark_start", "start"),
                                      ("profile_done", "benchmark_end", "pass"),
                                      ("profile_failed", "benchmark_end", "failed")]:
        config += f'\n[[CPU.cpu0.virtuals]]\nat = "{symbols[symbol]:#x}"\ninstruction = "{instruction}"\nargs = ["{arg}"]\n'
    cfg = args.output / "config.toml"
    cfg.write_text(config)
    with (args.output / "run.log").open("w") as log:
        subprocess.run([sys.executable, "-c",
                        "from fastdyn.runner import run_config; import sys; run_config(sys.argv[1], sys.argv[2])",
                        cfg, args.output / "work"], cwd=root, stdout=log, stderr=log, check=True, timeout=30)
    assert "[BENCH][pass]" in (args.output / "run.log").read_text()
    artifacts = args.output / "work/run-artifacts/heap_profile"
    manifest = json.loads((artifacts / "manifest.json").read_text())
    result = json.loads((artifacts / "counts.json").read_text())
    assert result["status"] == "observed"
    counts = {entry["symbol"]: row for entry, row in zip(manifest["entries"], result["entries"])}
    assert counts["malloc"]["calls"] == 9  # includes calloc's inner call; NOT ten logical objects
    assert counts["malloc"]["zero"] == 1
    assert counts["malloc"]["under_4k"] == 5
    assert counts["malloc"]["at_4k"] == 1 and counts["malloc"]["over_4k"] == 2
    assert counts["malloc"]["projected_payload_if_success"] == 11 * 4096
    assert counts["calloc"]["calls"] == 2 and counts["calloc"]["size_overflow"] == 1
    assert counts["calloc"]["requested_bytes"] == 21
    assert counts["realloc"]["calls"] == 1 and counts["realloc"]["requested_bytes"] == 512
    assert counts["free"]["calls"] == 1
    if args.model == "riot":
        for name, size in [("tlsf_malloc", 37), ("tlsf_realloc", 51),
                           ("gc_alloc", 59), ("gc_realloc", 77)]:
            assert counts[name]["calls"] == 1 and counts[name]["requested_bytes"] == size
    if args.model == "zephyr":
        assert counts["sys_heap_aligned_realloc"]["requested_bytes"] == 93
    print("heap profile guest ABI and arithmetic passed")


if __name__ == "__main__":
    main()
