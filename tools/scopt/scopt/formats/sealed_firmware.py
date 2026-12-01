"""Verification for exhaustive, fail-closed Cortex-M SuperCache captures."""

from __future__ import annotations

from collections import Counter
import hashlib
import io
from pathlib import Path
from typing import Any

from elftools.elf.elffile import ELFFile

from .sc_records import read_sc

CF_USE_ICOUNT = 0x2000
CF_MEMI_ONLY = 0x1000
CF_NOIRQ = 0x10000
TRACE_SCHEMA = "scopt-sealed-coverage-v1"
MANIFEST_SCHEMA = "scopt.sealed_firmware_coverage/1"


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def executable_ranges(elf_path: Path) -> tuple[tuple[int, int], ...]:
    elf = ELFFile(io.BytesIO(elf_path.read_bytes()))
    if elf["e_machine"] != "EM_ARM":
        raise ValueError("sealed firmware producer currently requires an ARM ELF")
    ranges = []
    for segment in elf.iter_segments():
        if segment["p_type"] != "PT_LOAD" or not segment["p_flags"] & 1:
            continue
        start = int(segment["p_vaddr"])
        end = start + int(segment["p_filesz"])
        # ELF loaders zero-fill p_memsz - p_filesz. Include an odd trailing
        # file byte only when the other byte of its halfword is mapped.
        if end & 1 and segment["p_memsz"] > segment["p_filesz"]:
            end += 1
        if start >= end or (start | end) & 1:
            raise ValueError("executable PT_LOAD ranges must be nonempty and halfword aligned")
        ranges.append((start, end))
    if not ranges:
        raise ValueError("ELF has no executable PT_LOAD range")
    ranges.sort()
    if any(left[1] > right[0] for left, right in zip(ranges, ranges[1:])):
        raise ValueError("executable PT_LOAD ranges overlap")
    return tuple(ranges)


def range_argument(ranges: tuple[tuple[int, int], ...]) -> str:
    return ",".join(f"{start:x}-{end:x}" for start, end in ranges)


def parse_trace(text: str) -> dict[str, Any]:
    lines = text.splitlines()
    if len(lines) < 3 or lines[-1] != "end":
        raise ValueError("sealed coverage trace is truncated")
    head = lines[0].split()
    if len(head) != 4 or head[0] != TRACE_SCHEMA:
        raise ValueError("unknown sealed coverage trace schema")
    context = tuple(int(value, 16) for value in head[1:])
    include_it = False
    context_pages = False
    ranges: list[tuple[int, int]] = []
    rows: list[tuple[int, ...]] = []
    for line in lines[1:-1]:
        fields = line.split()
        if fields == ["context-pages"] and not ranges and not context_pages:
            context_pages = True
        elif fields == ["thumb-it"] and not ranges and not include_it:
            include_it = True
        elif len(fields) == 3 and fields[0] == "range":
            ranges.append((int(fields[1], 16), int(fields[2], 16)))
        elif len(fields) == 9 and fields[0] == "tb":
            rows.append(tuple(int(value, 16) for value in fields[1:7]) +
                        tuple(int(value) for value in fields[7:]))
        else:
            raise ValueError(f"invalid sealed coverage trace row: {line!r}")
    positions = [row[0] for row in rows]
    expected = [pc for start, end in ranges for pc in range(start, end, 2)]
    if positions != expected:
        raise ValueError("trace has a missing, duplicate, or reordered Thumb entry")
    flags, cs_base, cflags = context
    if any((row[3], row[4], row[5]) != context for row in rows):
        raise ValueError("trace changed translation context during exhaustive sweep")
    if any(row[6] <= 0 or row[7] != 1 for row in rows):
        raise ValueError("exhaustive fallback records must contain exactly one guest instruction")
    return {"context": {"flags": flags, "cs_base": cs_base, "cflags": cflags},
            "ranges": tuple(ranges), "rows": tuple(rows), "thumb_it": include_it, "context_pages": context_pages}


def _it_entries(elf_path: Path) -> set[tuple[int, int]]:
    entries = set()
    with elf_path.open("rb") as stream:
        for segment in ELFFile(stream).iter_segments("PT_LOAD"):
            if not segment["p_flags"] & 1:
                continue
            code = segment.data()
            if len(code) & 1 and segment["p_memsz"] > segment["p_filesz"]:
                code += b"\x00"
            base = int(segment["p_vaddr"])
            for i in range(0, len(code) - 1, 2):
                it = code[i]
                if code[i + 1] != 0xbf or not (it & 15) or it >> 4 == 15:
                    continue
                pos = i + 2
                while it and pos + 2 <= len(code):
                    length = 4 if code[pos + 1] >> 3 >= 0x1d else 2
                    if pos + length > len(code):
                        break
                    entries.add((base + pos, it))
                    pos += length
                    it = ((it & 0xe0) | ((it << 1) & 31)) if it & 7 else 0
    return entries


def verify(elf_path: Path, trace_path: Path, cache_path: Path,
           qemu_path: Path) -> dict[str, Any]:
    declared = executable_ranges(elf_path)
    trace = parse_trace(trace_path.read_text())
    if trace["ranges"] != declared:
        raise ValueError("producer ranges differ from executable ELF PT_LOAD ranges")
    cache = read_sc(cache_path, strict=True)
    records = set()
    contexts = Counter()
    for record in cache.records:
        key = (record.pc, record.page_addr0, record.page_addr1, record.flags,
               record.cs_base, record.cflags, record.guest_size, record.icount)
        records.add(key)
        contexts[record.flags, record.cs_base, record.cflags] += 1
    missing = [row[0] for row in trace["rows"] if row not in records]
    if missing:
        raise ValueError(f"cache lacks {len(missing)} traced entries; first={missing[0]:#x}")
    expected = len(trace["rows"])
    hot = sum(record.icount > 1 for record in cache.records)
    canonical = tuple(trace["context"][field] for field in ("flags", "cs_base", "cflags"))
    icount = bool(canonical[2] & CF_USE_ICOUNT)
    it_entries = set()
    if trace["thumb_it"]:
        if not icount or canonical[1] & (0xff << 24):
            raise ValueError("IT coverage needs an ordinary instruction-counted canonical context")
        it_entries = _it_entries(elf_path)
        physical = {row[0]: (row[1], row[2], row[6]) for row in trace["rows"]}
        for pc, it in it_entries:
            page0, page1, size = physical[pc]
            key = (pc, page0, page1, canonical[0], canonical[1] | (it << 24),
                   canonical[2], size, 1)
            if key not in records:
                raise ValueError(f"cache lacks required IT singleton at {pc:#x}, ITSTATE={it:#x}")
    extra_pages = []
    extra_entries = 0
    page_trace = Path(str(trace_path) + ".pages")
    if trace["context_pages"]:
        physical = {row[0]: (row[1], row[2], row[6]) for row in trace["rows"]}
        seen_pages = set()
        for line in page_trace.read_text().splitlines():
            first, last, flags, cs, cf = (int(x, 16) for x in line.split())
            scope = (first, last, flags, cs, cf)
            if (scope in seen_pages or first >> 10 != (last - 1) >> 10 or
                    cs & (0xff << 24) or cf not in {canonical[2], canonical[2] | CF_NOIRQ | CF_MEMI_ONLY | 1}):
                raise ValueError("invalid or duplicate context page")
            seen_pages.add(scope)
            if not any(lo <= first < last <= hi for lo, hi in declared) or (first | last) & 1:
                raise ValueError("context page outside declared ranges")
            states = [(pc, 0) for pc in range(first, last, 2)]
            states.extend((pc, it) for pc, it in it_entries if first <= pc < last)
            for pc, it in states:
                page0, page1, size = physical[pc]
                if (pc, page0, page1, flags, cs | (it << 24), cf, size, 1) not in records:
                    raise ValueError(f"missing context page singleton {pc:#x}/{cs:#x}, IT={it:#x}")
            extra_entries += len(states)
            extra_pages.append([first, last, flags, cs, cf])
    return {
        "schema": MANIFEST_SCHEMA,
        "contract": {
            "lookup": "exact-pc-direct-index; fail-closed on missing context",
            "jit_fallback": False,
            "guest_hash_validation": False,
            "fault_recovery": icount,
            "precise_guest_state_restore": icount,
            "recovery_requires_cached_next_key": icount,
            "sealed_runtime": "icount" if icount else "legacy",
            "io_rewind_to_cached_instruction": icount,
            "ordinary_deadline_may_use_canonical_singleton": icount,
            "interrupt_poll_at_tb_entry": True,
            "optional_interrupt_poll_bypass": None if icount else "QEMU_SC_SEALED_SKIP_IRQ=1",
            "user_verified_immutable_firmware": True,
        },
        "ranges": [{"start": start, "end": end,
                    "halfword_entries": (end - start) // 2}
                   for start, end in declared],
        "context": trace["context"],
        "verified_context_pages": extra_pages,
        "other_cached_contexts": [
            {"flags": flags, "cs_base": cs, "cflags": cflags, "cached_records": count}
            for (flags, cs, cflags), count in sorted(contexts.items())
            if (flags, cs, cflags) != canonical
        ],
        "coverage": {"scope": "all declared Thumb halfwords in the canonical context",
                     "verified_context_page_entries": extra_entries,
                     "verified_it_entries": len(it_entries),
                     "expected_halfword_entries": expected,
                     "verified_fallback_entries": expected,
                     "cache_records": len(cache.records),
                     "multi_instruction_hot_records": hot,
                     "complete": True},
        "identities": {"firmware": sha256_file(elf_path),
                       "qemu": sha256_file(qemu_path),
                       "cache": sha256_file(cache_path),
                       "trace": sha256_file(trace_path),
                       **({"context_pages": sha256_file(page_trace)} if trace["context_pages"] else {})},
    }
