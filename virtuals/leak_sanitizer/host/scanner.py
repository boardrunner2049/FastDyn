"""Portable immutable snapshots and deterministic conservative reachability."""
from __future__ import annotations

import argparse
from bisect import bisect_right
import hashlib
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
LEDGER = struct.Struct('<QQQ')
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
    version: int = 1
    ledger: tuple[int, int, int] | None = None


def decode(data: bytes, max_bytes: int = 64 << 20) -> Snapshot:
    """Reject malformed lengths before traversal; no host-width fields on the wire."""
    if not isinstance(data, bytes) or not HEADER.size <= len(data) <= max_bytes:
        raise ValueError('snapshot size or ownership')
    (magic, version, width, endian, status, generation, checkpoint, instance,
     no, nr, ng, np, granule, total) = HEADER.unpack_from(data)
    if (magic != MAGIC or version not in (1, 2) or width not in (4, 8) or endian not in (0, 1)
            or total != len(data) or not granule or granule & (granule - 1)):
        raise ValueError('snapshot header')
    limit = 1 << (width * 8)
    objects, roots, registers, providers = [], [], [], []
    offset = HEADER.size
    manifest = b""
    ledger = None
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
        elif kind == 5 and not manifest and 0 < length <= 65536:
            manifest = record
        elif kind == 6 and version == 2 and ledger is None and length == LEDGER.size:
            ledger = LEDGER.unpack(record)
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
                    tuple(registers), tuple(providers), manifest, version, ledger)


FREERTOS_PROFILE = 'freertos_queue_v1'
# The profile's architecture contract comes from the pinned QEMU Cortex-M4F
# register descriptions. A register record cannot declare its own completeness.
M4_REGISTER_BYTES = {
    **dict.fromkeys([f'r{i}' for i in range(13)], 4),
    **dict.fromkeys('sp lr pc xpsr msp psp primask control basepri faultmask fpscr'.split(), 4),
    **dict.fromkeys([f'd{i}' for i in range(16)], 8),
}
FREERTOS_PROVIDERS = (
    'cpu_registers', 'globals_excluding_heap', 'all_task_contexts_and_stacks',
    'exception_stack', 'cpu_only_devices_no_references',
)


def _unsigned(value):
    return type(value) is int and 0 <= value < 2**32


def _freertos_evidence(snapshot, profile):
    """Verify that each provider actually supplied the bytes/owners it attests to."""
    if (profile.get('root_profile') != FREERTOS_PROFILE or snapshot.width != 4
            or snapshot.byteorder != 'little' or not snapshot.generation or not snapshot.checkpoint
            or snapshot.instance == '00' * 16):
        return 'inconsistent_snapshot_identity_or_model'
    if snapshot.version < 2:
        return 'legacy_missing_ledger_totals'
    if snapshot.ledger is None:
        return 'missing_ledger_totals'
    allocs, frees, live_bytes = snapshot.ledger
    if (allocs - frees != len(snapshot.objects) or live_bytes != sum(o.size for o in snapshot.objects)
            or any(o.id > allocs or o.operation >= snapshot.checkpoint or o.size == 0 or
                   not o.span_base <= o.base < o.base + o.size <= o.span_base + o.span_size or
                   o.span_base % snapshot.granule or o.span_size % snapshot.granule
                   for o in snapshot.objects)):
        return 'inconsistent_ledger_inventory'
    if tuple(n for n, _, _ in snapshot.providers) != FREERTOS_PROVIDERS:
        return 'required_root_provider_missing'
    registers = {n: data for n, _, data in snapshot.registers}
    if (len(snapshot.registers) != len(M4_REGISTER_BYTES)
            or any(p != 0 for _, p, _ in snapshot.registers)
            or {n: len(data) for n, data in registers.items()} != M4_REGISTER_BYTES):
        return 'incomplete_cpu_registers'
    msp = int.from_bytes(registers['msp'], 'little')
    psp = int.from_bytes(registers['psp'], 'little')

    globals_ = [r for r in snapshot.roots if r.provider == 1]
    stacks = [r for r in snapshot.roots if r.provider == 2]
    exceptions = [r for r in snapshot.roots if r.provider == 3]
    if len(snapshot.roots) != len(globals_) + len(stacks) + len(exceptions):
        return 'unexpected_root_source'
    ranges = profile.get('roots')
    if (not isinstance(ranges, list) or not 0 < len(ranges) <= 32 or
            any(not isinstance(pair, list) or len(pair) != 2 or
                not all(_unsigned(x) for x in pair) for pair in ranges)):
        return 'invalid_global_root_layout'
    if (sorted((r.address, len(r.data)) for r in globals_) != sorted(map(tuple, ranges))
            or any(r.kind != 0 or r.owner or not r.data or r.address < 0x20000000 or
                   r.address + len(r.data) > 0x20030000 for r in globals_)):
        return 'missing_global_root_bytes'
    if not max(r.address + len(r.data) for r in globals_) <= msp <= 0x20030000:
        return 'invalid_exception_stack_pointer'
    if len(exceptions) != 1:
        return 'missing_exception_stack'
    irq = exceptions[0]
    if (irq.kind != int(msp == 0x20030000) or irq.address != msp or
            irq.owner or len(irq.data) != 0x20030000 - msp):
        return 'missing_exception_stack_bytes'

    offsets = profile.get('task_offsets')
    lists = profile.get('task_lists')
    if (not isinstance(offsets, list) or len(offsets) != 7 or
            not all(_unsigned(x) for x in offsets) or not isinstance(lists, list) or
            not 0 < len(lists) <= 32 or not all(_unsigned(x) for x in lists)):
        return 'invalid_scheduler_layout'
    count_off, end_off, head_off, next_off, owner_off, stack_off, saved_sp_off = offsets
    by_base = {o.base: o for o in snapshot.objects}
    if any(not r.owner or r.kind != 1 or r.data or r.address or r.owner not in by_base
           for r in stacks):
        return 'invalid_task_root_owner'

    # Reconstruct the scheduler's task set using captured ordinary memory only.
    # This lets replay detect a lost stack or TCB descriptor even when the header
    # and provider status records still agree about record counts.
    segments = sorted([(r.address, r.data) for r in globals_] +
                      [(o.base, o.payload) for o in snapshot.objects])
    bases = [a for a, _ in segments]

    def read_word(address):
        index = bisect_right(bases, address) - 1
        if index >= 0:
            base, data = segments[index]
            if address + 4 <= base + len(data):
                return struct.unpack_from('<I', data, address - base)[0]
        raise ValueError('missing_scheduler_bytes')

    tasks = set()
    try:
        for address in lists:
            count = read_word(address + count_off)
            sentinel = address + end_off
            node = read_word(sentinel + head_off)
            if count > 128:
                return 'invalid_scheduler_list'
            for _ in range(count):
                if node == sentinel:
                    return 'invalid_scheduler_list'
                tasks.add(read_word(node + owner_off))
                node = read_word(node + next_off)
            if node != sentinel:
                return 'invalid_scheduler_list'
        owners = set(tasks)
        active = set()
        for tcb in tasks:
            stack = read_word(tcb + stack_off)
            saved = read_word(tcb + saved_sp_off)
            if (tcb not in by_base or stack not in by_base or stack in owners
                    or not stack <= saved < stack + by_base[stack].size):
                return 'missing_task_or_stack'
            owners.add(stack)
            if stack <= psp <= stack + by_base[stack].size:
                active.add(tcb)
        if (not tasks or len(active) != 1 or len(owners) != len(stacks)
                or owners != {r.owner for r in stacks}):
            return 'incomplete_task_roots'
        current, count = profile.get('current_task_address'), profile.get('task_count_address')
        if (not _unsigned(current) or not _unsigned(count) or
                read_word(count) != len(tasks) or read_word(current) not in active):
            return 'inconsistent_scheduler_globals'
    except ValueError:
        return 'missing_scheduler_bytes'
    return None


def analyze(snapshot: Snapshot, max_scan_bytes: int = 128 << 20,
            timeout_seconds: float = 30, *, expected_profile: str | None = None) -> dict:
    """Only roots seed traversal; interrupted traversals never produce candidates."""
    started = time.monotonic_ns()
    result = dict(instance=snapshot.instance, generation=snapshot.generation,
                  checkpoint=snapshot.checkpoint, status='analysis_incomplete', candidates=[],
                  snapshot_version=snapshot.version,
                  providers=[dict(name=n, status=s, reason=r) for n, s, r in snapshot.providers],
                  requested_live_bytes=sum(o.size for o in snapshot.objects),
                  live_objects=len(snapshot.objects))
    if snapshot.status or any(status for _, status, _ in snapshot.providers):
        return {**result, 'reason': 'capture_or_provider_incomplete'}
    if any(len(o.payload) != o.size for o in snapshot.objects):
        return {**result, 'reason': 'missing_payload'}
    if len(snapshot.objects) * 64 > max_scan_bytes:
        return {**result, 'reason': 'object_index_budget'}
    deadline = time.monotonic() + timeout_seconds
    try:
        profile = json.loads(snapshot.manifest) if snapshot.manifest else {}
    except (ValueError, RecursionError):
        return {**result, 'reason': 'invalid_capture_manifest'}
    if not isinstance(profile, dict):
        return {**result, 'reason': 'invalid_capture_manifest'}
    providers = {n for n, _, _ in snapshot.providers}
    if (expected_profile == FREERTOS_PROFILE or profile.get('root_profile') == FREERTOS_PROFILE
            or providers.intersection(FREERTOS_PROVIDERS)):
        reason = _freertos_evidence(snapshot, profile)
        if reason:
            return {**result, 'reason': reason}
    if snapshot.manifest:
        required = profile.get('required_providers')
        if (not isinstance(required, list) or not required
                or any(not isinstance(item, str) or item not in providers for item in required)):
            return {**result, 'reason': 'required_root_provider_missing'}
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
                if page % 4096 == 0 and time.monotonic() > deadline:
                    return {**result, 'reason': 'page_index_deadline'}
                pages.setdefault(page, []).append(obj)
    lower = min(bases, default=0)
    upper = max(ends, default=0)
    word = struct.Struct(('<' if snapshot.byteorder == 'little' else '>') + ('I' if snapshot.width == 4 else 'Q'))
    reachable, pending = set(), deque()
    scanned = 0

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
    parser.add_argument('--sha256', help='check snapshot bytes against the finding report')
    args = parser.parse_args()
    with args.snapshot.open('rb') as stream:
        raw = stream.read((64 << 20) + 1)
    try:
        if args.sha256 and hashlib.sha256(raw).hexdigest() != args.sha256.lower():
            raise ValueError('snapshot_digest_mismatch')
        result = analyze(decode(raw), expected_profile=FREERTOS_PROFILE)
    except ValueError as error:
        result = {'status': 'analysis_incomplete', 'reason': str(error), 'candidates': []}
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result['status'] == 'completed' else 1)
