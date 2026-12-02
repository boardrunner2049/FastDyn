"""Inventory allocator entry calls without changing the guest allocator."""
from __future__ import annotations

import hashlib
import json

from elftools.elf.elffile import ELFFile

from fastdyn.machine import VirtualInstruction
from fastdyn.virtual_preprocessing import (
    ConfigurationHelp, RunDefinition, RunPrepareResult, VirtualDefinition,
    VirtualPreparationError, register_run_preprocessor, register_virtual,
)
from _fastdyn_virtual_utils.allocators import MODELS


# (symbol, kind, size register, multiplier register, observation layer).
# Different layers are reported separately, NEVER summed as logical allocations.
EXTRA = {
    "freertos": [],
    "threadx": [("_tx_block_allocate", "allocate", -1, -1, "block_pool"),
                ("_tx_block_release", "free", -1, -1, "block_pool")],
    "chibios": [("chHeapAllocAligned", "allocate", 1, -1, "heap"),
                ("chCoreAllocFromTop", "allocate", 0, -1, "core"),
                ("chCoreAllocFromBase", "allocate", 0, -1, "core"),
                ("chPoolAlloc", "allocate", -1, -1, "pool"),
                ("chPoolFree", "free", -1, -1, "pool")],
    "zephyr": [("k_calloc", "calloc", 0, 1, "api"),
               ("k_realloc", "realloc", 1, -1, "api"),
               ("k_aligned_alloc", "allocate", 1, -1, "api"),
               ("k_heap_alloc", "allocate", 1, -1, "heap"),
               ("k_heap_aligned_alloc", "allocate", 2, -1, "heap"),
               ("k_heap_realloc", "realloc", 2, -1, "heap"),
               ("k_heap_free", "free", -1, -1, "heap"),
               ("sys_heap_alloc", "allocate", 1, -1, "sys_heap"),
               ("sys_heap_aligned_alloc", "allocate", 2, -1, "sys_heap"),
               ("sys_heap_realloc", "realloc", 2, -1, "sys_heap"),
               ("sys_heap_aligned_realloc", "realloc", 3, -1, "sys_heap"),
               ("sys_heap_free", "free", -1, -1, "sys_heap"),
               ("k_mem_slab_alloc", "allocate", -1, -1, "slab"),
               ("k_mem_slab_free", "free", -1, -1, "slab"),
               # Zephyr applications can use libc independently of k_malloc.
               # Keep that API layer separate from its sys_heap backing calls.
               ("malloc", "allocate", 0, -1, "libc"),
               ("calloc", "calloc", 0, 1, "libc"),
               ("realloc", "realloc", 1, -1, "libc"),
               ("aligned_alloc", "allocate", 1, -1, "libc"),
               ("free", "free", -1, -1, "libc")],
    "nuttx": [("calloc", "calloc", 0, 1, "api"),
              ("realloc", "realloc", 1, -1, "api"),
              ("memalign", "allocate", 1, -1, "api"),
              ("mm_malloc", "allocate", 1, -1, "mm"),
              ("mm_calloc", "calloc", 1, 2, "mm"),
              ("mm_zalloc", "allocate", 1, -1, "mm"),
              ("mm_realloc", "realloc", 2, -1, "mm"),
              ("mm_memalign", "allocate", 2, -1, "mm"),
              ("mm_free", "free", -1, -1, "mm")],
    "rtthread": [("rt_calloc", "calloc", 0, 1, "api"),
                 ("rt_realloc", "realloc", 1, -1, "api"),
                 ("rt_malloc_align", "allocate", 0, -1, "aligned_wrapper"),
                 ("rt_memheap_alloc", "allocate", 1, -1, "memheap"),
                 ("rt_memheap_realloc", "realloc", 2, -1, "memheap"),
                 ("rt_memheap_free", "free", -1, -1, "memheap")],
    "libc": [("calloc", "calloc", 0, 1, "api"), ("realloc", "realloc", 1, -1, "api")],
    "riot": [("calloc", "calloc", 0, 1, "api"),
             ("realloc", "realloc", 1, -1, "api"),
             ("__wrap_malloc", "allocate", 0, -1, "libc_wrapper"),
             ("__wrap_free", "free", -1, -1, "libc_wrapper"),
             ("tlsf_malloc", "allocate", 1, -1, "tlsf"),
             ("tlsf_realloc", "realloc", 2, -1, "tlsf"),
             ("tlsf_free", "free", -1, -1, "tlsf"),
             ("memarray_alloc", "allocate", -1, -1, "memarray"),
             ("memarray_free", "free", -1, -1, "memarray"),
             # Language-managed objects are a separate layer from backing storage.
             ("gc_alloc", "allocate", 0, -1, "micropython_gc"),
             ("gc_realloc", "realloc", 1, -1, "micropython_gc"),
             ("gc_free", "free", -1, -1, "micropython_gc")],
}


class HeapProfilePreparation:
    def prepare(self, ctx):
        s = ctx.settings
        if set(s) - {"enabled", "allocator_model", "activity_symbols"}:
            raise VirtualPreparationError("unknown heap_profile setting")
        model = s.get("allocator_model")
        if model not in EXTRA or ctx.architecture != "arm" or ctx.cpu_count != 1:
            raise VirtualPreparationError("heap_profile requires one ARM32 CPU and a known allocator_model")
        with ctx.binary.open("rb") as stream:
            elf = ELFFile(stream)
            if elf.elfclass != 32 or not elf.little_endian:
                raise VirtualPreparationError("heap_profile supports little-endian ARM32 ELF only")
            entry = elf.header.e_entry & ~1
        api, = MODELS["libc" if model == "riot" else model].apis
        layer = {"threadx": "byte_pool", "chibios": "heap"}.get(model, "api")
        descriptions = [(api.allocate, "allocate", api.size_argument, -1, layer),
                        (api.free, "free", -1, -1, layer), *EXTRA[model]]
        activity = s.get("activity_symbols", [])
        if not isinstance(activity, list) or len(activity) > 8 or not all(isinstance(x, str) for x in activity):
            raise VirtualPreparationError("heap_profile.activity_symbols must contain at most 8 function names")
        descriptions += [(name, "activity", -1, -1, "activity") for name in activity]
        symbols = {symbol.name: symbol.code_address
                   for symbol in ctx.analysis.symbols.all(kind="function")}
        entries, missing, seen = [], [], set()
        for name, kind, size, multiplier, layer in descriptions:
            if name not in symbols:
                if kind == "activity":
                    raise VirtualPreparationError(f"heap_profile activity symbol not found: {name}")
                missing.append(name)
                continue
            address = symbols[name]
            if address in seen:
                raise VirtualPreparationError(f"heap_profile ambiguous allocator alias at {address:#x}")
            seen.add(address)
            entries.append(dict(symbol=name, address=address, kind=kind, size_arg=size,
                                multiplier_arg=multiplier, layer=layer))
        manifest = ctx.plugin_artifact_path("manifest.json")
        manifest.write_text(json.dumps(dict(
            schema="fastdyn.heap_profile/1", allocator_model=model,
            firmware_sha256=hashlib.sha256(ctx.binary.read_bytes()).hexdigest(),
            entries=entries, missing_symbols=missing,
            coverage="declared entry calls; no return/lifetime observation",
            successes=None, peak_live_objects=None,
            note="Nested wrappers/layers must not be summed. Missing symbols do not prove no allocation.",
            pointer_bits=32, projection_granule=4096, live_access_instrumentation="none",
        ), indent=2) + "\n", encoding="utf-8")
        result = ctx.plugin_artifact_path("counts.json")
        result.unlink(missing_ok=True)
        plan = ctx.plugin_artifact_path("plan.txt")
        plan.write_text(f"{len(entries)}\n" + "".join(
            f"{row['size_arg']} {row['multiplier_arg']}\n" for row in entries), encoding="utf-8")
        rules = [VirtualInstruction(at=row["address"], instruction="heap_profile_entry", args=[str(i)])
                 for i, row in enumerate(entries)]
        # Also activates zero-symbol profiles, so missing coverage is an artifact, not silence.
        if not entries:
            rules.append(VirtualInstruction(at=entry, instruction="heap_profile_entry", args=["-1"]))
        return RunPrepareResult(virtuals=rules, artifacts=[manifest, plan], cache_artifacts=[])


register_virtual(VirtualDefinition(name="heap_profile_entry"))
register_run_preprocessor(RunDefinition(
    name="heap_profile", prepare=HeapProfilePreparation(),
    enabled=lambda ctx: ctx.settings.get("enabled", False),
    help=ConfigurationHelp("Count allocator entry attempts; preserve the original allocator.",
                           '[CPU.cpu0.plugins.heap_profile]\nenabled = true\nallocator_model = "threadx"',
                           "docs/HeapProfile.md"),
))
