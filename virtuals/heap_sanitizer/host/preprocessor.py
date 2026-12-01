"""Prepare a finite, single-core Cortex-M heap check."""
from __future__ import annotations

import hashlib
import json
from importlib.metadata import version
from uuid import uuid4

from fastdyn.machine import VirtualInstruction
from fastdyn.virtual_preprocessing import (
    ConfigurationHelp, RunContext, RunDefinition, RunPrepareResult,
    VirtualDefinition, VirtualPreparationError, register_run_preprocessor, register_virtual,
)
from _fastdyn_virtual_utils.allocators import MODELS


def _integer(settings, key, low, high):
    value = settings.get(key)
    if type(value) is not int or not low <= value <= high:
        raise VirtualPreparationError(f"heap_sanitizer.{key} must be in [{low}, {high}]")
    return value


class HeapPreparation:
    def prepare(self, ctx: RunContext) -> RunPrepareResult:
        """Validate the declared ABI and produce entry hooks and a run manifest."""
        s = ctx.settings
        allowed = {"enabled", "placement", "allocator_model", "arena_base", "arena_size",
                   "history_limit", "finish_at", "finish_hits", "input_id", "preallocate"}
        if unknown := set(s) - allowed:
            raise VirtualPreparationError(f"unknown heap_sanitizer settings: {sorted(unknown)}")
        unsafe = ctx.capabilities & {"finline", "fuzzing", "fmu", "twintrace",
                                     "external_memory_access", "additional_run_plugins"}
        if (ctx.cpu_count != 1 or ctx.architecture != "arm" or ctx.machine != "cortexm"
                or ctx.cpu not in {"cortex-m3", "cortex-m4"} or unsafe):
            raise VirtualPreparationError(f"heap_sanitizer requires one CPU-only Cortex-M3/M4: {unsafe}")
        placement = s.get("placement")
        model = s.get("allocator_model")
        if placement not in ("left", "right") or model != "freertos":
            raise VirtualPreparationError("expected left/right placement and freertos allocator_model")
        # Restrict synthetic RAM to Cortex-M external RAM, beyond SRAM bit-band aliases.
        base = _integer(s, "arena_base", 0x60000000, 0x7fffffff)
        size = _integer(s, "arena_size", 1, 0x80000000 - base)
        if (base | size) & 4095 or any(lo < base + size and hi >= base for lo, hi in ctx.device_ranges):
            raise VirtualPreparationError("arena must be 4 KiB aligned and clear of configured devices")
        limit = _integer(s, "history_limit", 1, 0x7fffffff)
        bins = s.get("preallocate", [])
        if not isinstance(bins, list):
            raise VirtualPreparationError("heap_sanitizer.preallocate must be an array of tables")
        for bin_config in bins:
            if not isinstance(bin_config, dict) or set(bin_config) != {"size", "count"}:
                raise VirtualPreparationError("each preallocate bin requires size and count")
            bin_size = _integer(bin_config, "size", 4096, size)
            _integer(bin_config, "count", 1, limit)
            if bin_size % 4096:
                raise VirtualPreparationError("preallocate bin size must be a multiple of 4096")
        bins = sorted(bins, key=lambda entry: entry["size"])
        if len({entry["size"] for entry in bins}) != len(bins):
            raise VirtualPreparationError("preallocate bin sizes must be distinct")
        if (sum(entry["count"] for entry in bins) > limit or
                sum((entry["size"] + 8192) * entry["count"] for entry in bins) > size):
            raise VirtualPreparationError("preallocate bins exceed the history or arena budget")
        hits = _integer({**s, "finish_hits": s.get("finish_hits", 1)}, "finish_hits", 1, 0xffffffff)
        api, = MODELS[model].apis
        entries = {"start": "Reset_Handler", "alloc": api.allocate, "free": api.free,
                   "finish": s.get("finish_at")}
        if not isinstance(entries["finish"], str):
            raise VirtualPreparationError("finish_at must name the workload completion function")
        symbols = {key: ctx.analysis.symbols.lookup(name).code_address for key, name in entries.items()}
        if len(set(symbols.values())) != len(symbols):
            raise VirtualPreparationError("allocator, reset and completion hooks must be distinct")
        input_id = s.get("input_id", "no-external-input")
        if not isinstance(input_id, str):
            raise VirtualPreparationError("input_id must be a string")
        digest = hashlib.sha256(ctx.binary.read_bytes()).hexdigest()
        manifest = ctx.plugin_artifact_path("manifest.json")
        manifest.write_text(json.dumps({
            "fastdyn_version": version("fastdyn"), "firmware_sha256": digest,
            "input_id": input_id, "epoch": uuid4().hex, "reset": "fresh_process",
            "replica": placement, "allocator_model": model, "entry_points": entries,
            "entry_addresses": symbols, "alignment": 8, "arena_base": base,
            "arena_size": size, "history_limit": limit, "finish_hits": hits,
            "preallocate": bins,
            "allocator_apis": ["pvPortMalloc(size) -> pointer", "vPortFree(pointer)"],
            "capabilities": sorted(ctx.capabilities), "coverage": "cpu-data-only",
            "live_access_instrumentation": "none", "nonreuse": "execution_epoch",
            "optimized_paths": {"supercache": "supercache" in ctx.capabilities},
            "status": "incomplete",
        }, indent=2) + "\n")
        result = ctx.plugin_artifact_path("result.json")
        result.unlink(missing_ok=True)
        plan = ctx.plugin_artifact_path("plan.txt")
        plan.write_text(
            f"{base} {size} {limit} {int(placement == 'right')} {hits} {symbols['start']}\n"
            f"{len(bins)}\n" + "".join(f"{b['size']} {b['count']}\n" for b in bins))

        def finalize():
            if result.exists():
                data = json.loads(manifest.read_text())
                data.update(json.loads(result.read_text()))
                manifest.write_text(json.dumps(data, indent=2) + "\n")

        return RunPrepareResult(
            virtuals=[VirtualInstruction(at=pc, instruction=f"heap_sanitizer_{key}",
                                         args=["*"] if key in ("alloc", "free") else [])
                      for key, pc in symbols.items()],
            artifacts=[manifest, plan], cleanup=[finalize], cache_artifacts=[],
        )


for entry in ("start", "alloc", "free", "finish"):
    register_virtual(VirtualDefinition(name=f"heap_sanitizer_{entry}"))
register_run_preprocessor(RunDefinition(
    name="heap_sanitizer", prepare=HeapPreparation(),
    enabled=lambda ctx: ctx.settings.get("enabled", False),
    help=ConfigurationHelp("Guard every declared FreeRTOS heap allocation.",
                           '[CPU.cpu0.plugins.heap_sanitizer]\nenabled = true\nplacement = "left"\n'
                           'allocator_model = "freertos"\narena_base = 0x60000000\n'
                           'arena_size = 0x1000000\nhistory_limit = 1024\nfinish_at = "vTaskDelay"\n'
                           '# Optional guarded bins, consumed once per epoch\n'
                           'preallocate = [{size = 4096, count = 128}]',
                           "docs/HeapSanitizer.md"),
))
