"""Convergence of executable IR, excluding audit history and generation numbers."""
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from enum import Enum

from .canon import canonical_json, sha256_id


def _value(value):
    if isinstance(value, bytes):
        return {"bytes": value.hex()}
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return {f.name: _value(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return sorted([[_value(k), _value(v)] for k, v in value.items()],
                      key=lambda item: canonical_json(item[0]))
    if isinstance(value, (tuple, list)):
        return [_value(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_value(v) for v in value), key=canonical_json)
    return value


def state_digest(ws, b3):
    units = [(u.uid, u.code, u.sites, u.reloc, u.bindings, u.native_fragments,
              u.splice_applied, u.retired_exit_slots, ws.annotations(u.uid),
              u.key, u.vaddrs, u.insns, u.opmarks, u.ldst, u.static_exits,
              u.body_end, u.pool_start, u.insn0_start, u.recovery)
             for u in ws.units()]
    # Rewrites record how code was reached, not the resulting executable state.
    overlay = None if b3 is None else {
        name: getattr(b3, name) for name in
        ("exits", "variants", "unit_code", "facts", "firmware_regions")}
    return sha256_id(canonical_json(_value(
        (units, ws.sections, ws.layout(), ws.pinned(), overlay))))


def code_bytes(ws, b3):
    size = sum(len(u.code) + (0 if u.splice_applied else
               sum(max(0, request.growth) for request in u.native_fragments))
               for u in ws.units())
    if b3 is not None:
        from .manager_b3 import stub_bytes_estimate
        size += sum(stub_bytes_estimate(len(exit.slots), any(s.predicate for s in exit.slots))
                    for exit in b3.exits.values())
        size += sum(len(v.code) for v in b3.variants.values())
        # Region copies consume code even before final linking.
        size += sum(sum(len(ws.unit(m.source_uid).code) for m in r.members)
                    for r in b3.firmware_regions.values())
    return size
