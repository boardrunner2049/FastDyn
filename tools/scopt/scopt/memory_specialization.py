"""One cache-wide admission decision for memory-aware public TB chaining.

History is evidence about a complete cold capture. The published feature bit
requires the producer's runtime to reject subsequent activation, including
activation after a direct link has warmed. A clean-looking set of TBs alone
is never evidence that an MPU or debugger was absent.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable

from .canon import canonical_json, sha256_id
from .formats.sc_semantic import FEAT_MEMORY_SPECIALIZATION as FEATURE
from .formats.scm_v1 import ExecutionModes

MODES = ("mpu", "watchpoints", "breakpoints", "debugger", "single_step",
         "one_insn_per_tb", "unsupported_cpu_or_execution_mode")
ALL_MODES = (1 << len(MODES)) - 1
CAPABILITY = b"scopt.memory-contract/1:7f\0"


def capture_history(captures: Iterable[Any], header: Any, records: Iterable[Any]) -> dict:
    """Bind complete producer observations to all records of one cold cache.

    Warm, partial, merged, legacy and derived captures need fresh preparation;
    none establishes the history of every byte in the original cache.
    """
    files = tuple(captures)
    unknown = {"status": "unknown", "reason": "requires one complete cold capture with execution history"}
    if len(files) != 1:
        return unknown
    capture = files[0]
    info, end = capture.run_info, capture.end
    rows = [c.body for c in capture.chunks if isinstance(c.body, ExecutionModes)]
    if (not capture.clean or capture.rejected_chunks or len(rows) != 1 or info is None
            or end is None or info.header_record_count_at_load != 0
            or end.overflow or end.capture_error or end.write_errors
            or end.committed != header.record_count or len(capture.tbs) != header.record_count):
        return unknown
    row = rows[0]
    if (row.version != 1 or row.covered != ALL_MODES or row.observed & ~ALL_MODES
            or row.cpu_entered != 1
            or (info.code_address, info.code_size, info.runtime_signature) !=
               (header.code_address, header.code_size, header.runtime_signature)):
        return unknown
    expected = tuple(r.to_bytes() for r in records)
    if (len(expected) != header.record_count or any(
            slot not in capture.tbs or capture.tbs[slot].record != record
            for slot, record in enumerate(expected))):
        return unknown
    return {"status": "complete", **asdict(row), "records": len(expected),
            "record_digest": sha256_id(b"".join(expected))}


@dataclass(frozen=True)
class MemorySpecialization:
    """Immutable assumptions shared by every local proof in this SuperCache."""

    snapshot_id: str
    runtime_signature: int
    history_digest: str
    absent: tuple[str, ...] = MODES

    def receipt(self) -> dict:
        """Serializable, content-bound contract included in the pass receipt."""
        return {"schema": "scopt.memory-specialization/1", **asdict(self),
                "required_feature": FEATURE, "enforcement": "reject_activation"}


def specialize_cache(source: Any, cpu_model: str, layout: Any) -> MemorySpecialization:
    """Inspect global compatibility once, before considering any chain site."""
    history = getattr(source, "execution_history", None) or {}
    if (history.get("status") != "complete" or history.get("version") != 1
            or history.get("covered") != ALL_MODES or history.get("cpu_entered") != 1
            or not isinstance(history.get("observed"), int)
            or not 0 <= history["observed"] <= ALL_MODES):
        raise ValueError("--chain-memory-bl: execution history unknown; recapture with the memory-contract runtime")
    observed = history.get("observed", ALL_MODES)
    if observed:
        names = ", ".join(name for bit, name in enumerate(MODES) if observed & (1 << bit))
        raise ValueError(f"--chain-memory-bl: unsupported features observed in SuperCache: {names}")
    units = source.units()
    if (history.get("records") != source.header.record_count or len(units) != source.header.record_count
            or history.get("record_digest") != sha256_id(b"".join(u.record for u in units))):
        raise ValueError("--chain-memory-bl: execution history does not cover this SuperCache")
    if (cpu_model not in ("cortex-m3", "cortex-m4") or not all(layout.has_field(n) for n in
            ("neg.can_do_io", "regs[15]", "regs[14]"))):
        raise ValueError("--chain-memory-bl: unsupported cache-wide CPU/layout contract")
    # CF_NOIRQ and CF_MEMI_ONLY are ordinary icount MMIO/deadline replay.
    # Parallel TCG, debugger stepping and custom compilation modes are not.
    allowed_cflags = 0xFF000000 | 0x1FF | 0x1000 | 0x2000 | 0x10000 | 0x20000
    if any(u.key.cflags & ~allowed_cflags for u in units):
        raise ValueError("--chain-memory-bl: unsupported compilation mode in SuperCache")
    return MemorySpecialization(source.snapshot_id, source.header.runtime_signature,
                                sha256_id(canonical_json(dict(history))))
