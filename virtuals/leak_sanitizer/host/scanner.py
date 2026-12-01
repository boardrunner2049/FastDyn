"""Portable immutable snapshots and deterministic conservative reachability."""
from __future__ import annotations

import argparse
import json
import struct
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

HEADER = struct.Struct('<8sIIIIQQ16sIIIIQQ')
RECORD = struct.Struct('<II')
OBJECT = struct.Struct('<8Q')
ROOT = struct.Struct('<IIQQQ')
REGISTER = struct.Struct('<32sII')
PROVIDER = struct.Struct('<32sII')
MAGIC = b'FDLEAK01'


@dataclass(frozen=True)
class Object:
    id: int
    base: int
    size: int
    caller_pc: int
    entry_pc: int
    operation: int
    span_base: int
    span_size: int
    payload: bytes


@dataclass(frozen=True)
class Root:
    provider: int
    kind: int
    address: int
    owner: int
    data: bytes


@dataclass(frozen=True)
class Snapshot:
    width: int
    byteorder: str
    status: int
    generation: int
    checkpoint: int
    instance: str
    granule: int
    objects: tuple[Object, ...]
    roots: tuple[Root, ...]
    registers: tuple[tuple[str, int, bytes], ...]
    providers: tuple[tuple[str, int, int], ...]
    manifest: bytes = b""


def decode(data: bytes, max_bytes: int = 64 << 20) -> Snapshot:
    """Reject malformed lengths before traversal; no host-width fields on the wire."""
    if not isinstance(data, bytes) or not HEADER.size <= len(data) <= max_bytes:
        raise ValueError('snapshot size or ownership')
    (magic, version, width, endian, status, generation, checkpoint, instance,
     no, nr, ng, np, granule, total) = HEADER.unpack_from(data)
    if (magic != MAGIC or version != 1 or width not in (4, 8) or endian not in (0, 1)
            or total != len(data) or not granule or granule & (granule - 1)):
        raise ValueError('snapshot header')
    limit = 1 << (width * 8)
    objects, roots, registers, providers = [], [], [], []
    offset = HEADER.size
    manifest = b""
    while offset < len(data):
        if len(data) - offset < RECORD.size:
            raise ValueError('short record')
        kind, length = RECORD.unpack_from(data, offset)
        offset += RECORD.size
        if length > len(data) - offset:
            raise ValueError('short record payload')
        record = data[offset:offset + length]
        offset += length
        if kind == 1 and length >= OBJECT.size:
            obj = Object(*OBJECT.unpack_from(record), record[OBJECT.size:])
            if (obj.base >= limit or obj.size > limit - obj.base or not obj.id
                    or obj.span_base >= limit or obj.span_size > limit - obj.span_base
                    or len(obj.payload) > obj.size or (not status and len(obj.payload) != obj.size)):
                raise ValueError('object extent or payload')
            objects.append(obj)
        elif kind == 2 and length >= ROOT.size:
            provider, root_kind, addr, owner, size = ROOT.unpack_from(record)
            if root_kind not in (0, 1) or size != length - ROOT.size or addr >= limit or size > limit - addr or owner >= limit:
                raise ValueError('root extent')
            roots.append(Root(provider, root_kind, addr, owner, record[ROOT.size:]))
        elif kind == 3 and length >= REGISTER.size:
            name, size, provider = REGISTER.unpack_from(record)
            if not size or size != length - REGISTER.size:
                raise ValueError('register extent')
            registers.append((name.rstrip(b'\0').decode('ascii'), provider, record[REGISTER.size:]))
        elif kind == 4 and length == PROVIDER.size:
            name, state, reason = PROVIDER.unpack(record)
            providers.append((name.rstrip(b'\0').decode('ascii'), state, reason))
        elif kind == 5 and not manifest and length <= 65536:
            manifest = record
        else:
            raise ValueError('unknown or short record')
    if [len(objects), len(roots), len(registers), len(providers)] != [no, nr, ng, np]:
        raise ValueError('record counts')
    if len({o.id for o in objects}) != no:
        raise ValueError('duplicate identity')
    ordered = sorted(objects, key=lambda o: (o.base, o.size))
    for a, b in zip(ordered, ordered[1:]):
        if a.base + a.size > b.base:
            raise ValueError('overlapping live objects')
    if not providers or any(r.provider >= np for r in roots) or any(p >= np for _, p, _ in registers):
        raise ValueError('provider reference')
    return Snapshot(width, 'little' if endian == 0 else 'big', status, generation,
                    checkpoint, instance.hex(), granule, tuple(objects), tuple(roots),
                    tuple(registers), tuple(providers), manifest)


def analyze(snapshot: Snapshot, max_scan_bytes: int = 128 << 20,
            timeout_seconds: float = 30) -> dict:
    """Only roots seed traversal; interrupted traversals never produce candidates."""
    started = time.monotonic_ns()
    result = dict(instance=snapshot.instance, generation=snapshot.generation,
                  checkpoint=snapshot.checkpoint, status='analysis_incomplete', candidates=[],
                  providers=[dict(name=n, status=s, reason=r) for n, s, r in snapshot.providers],
                  requested_live_bytes=sum(o.size for o in snapshot.objects),
                  live_objects=len(snapshot.objects))
    if snapshot.status or any(status for _, status, _ in snapshot.providers):
        return {**result, 'reason': 'capture_or_provider_incomplete'}
    if any(len(o.payload) != o.size for o in snapshot.objects):
        return {**result, 'reason': 'missing_payload'}
    if snapshot.manifest:
        profile = json.loads(snapshot.manifest)
        required = profile.get('required_providers')
        if not isinstance(required, list) or not required or not set(required) <= {n for n, _, _ in snapshot.providers}:
            return {**result, 'reason': 'required_root_provider_missing'}
    if len(snapshot.objects) * 64 > max_scan_bytes:
        return {**result, 'reason': 'object_index_budget'}
    ordered = sorted(snapshot.objects, key=lambda o: (o.base, o.size))
    bases = [o.base for o in ordered]
    ends, pages = {}, {}
    index_bytes = len(ordered) * 64
    for obj in ordered:
        ends.setdefault(obj.base + obj.size, []).append(obj)
        if obj.size:
            first, last = obj.base // snapshot.granule, (obj.base + obj.size - 1) // snapshot.granule
            index_bytes += (last - first + 1) * 8
            if index_bytes > max_scan_bytes:
                return {**result, 'reason': 'page_index_budget'}
            for page in range(first, last + 1):
                pages.setdefault(page, []).append(obj)
    lower = min(bases, default=0)
    upper = max(ends, default=0)
    word = struct.Struct(('<' if snapshot.byteorder == 'little' else '>') + ('I' if snapshot.width == 4 else 'Q'))
    reachable, pending = set(), deque()
    scanned = 0
    deadline = time.monotonic() + timeout_seconds

    def resolve(value):
        # Multiple candidates per page also support packed heaps. Requested bounds
        # exclude page padding, while exact ends retain both adjacent identities.
        matches = list(ends.get(value, ()))
        matches.extend(obj for obj in pages.get(value // snapshot.granule, ())
                       if obj.base <= value < obj.base + obj.size)
        for obj in matches:
            if obj.id not in reachable:
                reachable.add(obj.id)
                pending.append(obj)

    def scan(data):
        nonlocal scanned
        scanned += len(data)
        if scanned > max_scan_bytes or time.monotonic() > deadline:
            raise TimeoutError('traversal_budget')
        for offset in range(len(data) - snapshot.width + 1):
            if offset % 16384 == 0 and time.monotonic() > deadline:
                raise TimeoutError('traversal_deadline')
            value, = word.unpack_from(data, offset)
            if lower <= value <= upper:
                resolve(value)

    try:
        for root in snapshot.roots:
            if root.owner:
                resolve(root.owner)
        # Merge touching/overlapping RAM roots: pointer bytes may straddle storage records.
        ranges = sorted((r.address, r.data) for r in snapshot.roots if r.kind == 0)
        start, merged = 0, b''
        for addr, data in ranges:
            if merged and addr <= start + len(merged):
                overlap = start + len(merged) - addr
                shared = min(len(data), overlap)
                if merged[addr - start:addr - start + shared] != data[:shared]:
                    return {**result, 'reason': 'inconsistent_root_overlap'}
                merged += data[overlap:]
            else:
                scan(merged)
                start, merged = addr, data
        scan(merged)
        for root in snapshot.roots:
            if root.kind == 1:
                scan(root.data)
        for _, _, data in snapshot.registers:
            scan(data)
        while pending:
            scan(pending.popleft().payload)
    except TimeoutError as exc:
        return {**result, 'reason': str(exc), 'scanned_bytes': scanned}
    candidates = [dict(allocation_id=o.id, heap='freertos', base=o.base, requested_bytes=o.size,
                       allocation_pc=o.caller_pc, allocator_entry=o.entry_pc,
                       origin_operation=o.operation, starting_state_member=False,
                       mapped_span=[o.span_base, o.span_base + o.span_size])
                  for o in sorted(ordered, key=lambda o: o.id) if o.id not in reachable]
    return {**result, 'status': 'completed', 'candidates': candidates,
            'candidate_payload_bytes': sum(o['requested_bytes'] for o in candidates),
            'reachable_objects': len(reachable), 'scanned_bytes': scanned,
            'scan_ns': time.monotonic_ns() - started}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    args = parser.parse_args()
    print(json.dumps(analyze(decode(args.snapshot.read_bytes())), indent=2))
