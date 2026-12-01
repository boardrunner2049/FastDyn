"""Check replay of a real snapshot with self-consistent lengths but missing evidence."""
from __future__ import annotations

import json
import subprocess
import sys


def _records(scanner, data):
    offset = scanner.HEADER.size
    records = []
    while offset < len(data):
        kind, size = scanner.RECORD.unpack_from(data, offset)
        offset += scanner.RECORD.size
        records.append((kind, data[offset:offset + size]))
        offset += size
    return records


def _repack(scanner, original, records, version=2):
    fields = list(scanner.HEADER.unpack_from(original))
    body = b''.join(scanner.RECORD.pack(kind, len(item)) + item for kind, item in records)
    fields[1] = version
    fields[8:12] = [sum(k == kind for k, _ in records) for kind in (1, 2, 3, 4)]
    fields[-1] = scanner.HEADER.size + len(body)
    return scanner.HEADER.pack(*fields) + body


def verify(scanner, snapshot_path, reported_sha256):
    raw = snapshot_path.read_bytes()
    records = _records(scanner, raw)
    expected = 'incomplete_cpu_registers'
    cases = [
        (expected, [(k, p) for k, p in records if k != 3]),
        (expected, [(k, p) for k, p in records if k != 3 or not p.startswith(b'd15\0')]),
        ('missing_global_root_bytes', [(k, p) for k, p in records
                                       if k != 2 or scanner.ROOT.unpack_from(p)[0] != 1]),
        ('missing_exception_stack', [(k, p) for k, p in records
                                     if k != 2 or scanner.ROOT.unpack_from(p)[0] != 3]),
        ('incomplete_task_roots', [(k, p) for k, p in records
                                  if k != 2 or scanner.ROOT.unpack_from(p)[0] != 2]),
        ('missing_ledger_totals', [(k, p) for k, p in records if k != 6]),
        ('inconsistent_snapshot_identity_or_model', [(k, p) for k, p in records if k != 5]),
    ]
    # Removing an entire leaked object must fail even if its header record count was fixed.
    index = next(i for i, (kind, _) in enumerate(records) if kind == 1)
    cases.append(('inconsistent_ledger_inventory', records[:index] + records[index+1:]))
    # A descriptor assigned to the wrong provider must not supply CPU roots.
    index = next(i for i, (k, _) in enumerate(records) if k == 3)
    name, width, _ = scanner.REGISTER.unpack_from(records[index][1])
    data = records[index][1][scanner.REGISTER.size:]
    for replacement in [(3, scanner.REGISTER.pack(name, width, 1) + data),
                        (3, scanner.REGISTER.pack(name, width-1, 0) + data[:-1]),
                        next((k, p) for k, p in records if k == 3 and p.startswith(b'pc\0'))]:
        cases.append((expected, records[:index] + [replacement] + records[index+1:]))
    for reason, modified in cases:
        s = scanner.decode(_repack(scanner, raw, modified))
        result = scanner.analyze(s, expected_profile=scanner.FREERTOS_PROFILE)
        assert (result['status'], result['reason'], result['candidates']) == (
            'analysis_incomplete', reason, []), result

    legacy = _repack(scanner, raw, [(k, p) for k, p in records if k != 6], version=1)
    result = scanner.analyze(scanner.decode(legacy))
    assert result['status'] == 'analysis_incomplete' and result['reason'] == 'legacy_missing_ledger_totals'
    for digest, expected_status in [(reported_sha256, 'completed'), ('0' * 64, 'analysis_incomplete')]:
        replay = subprocess.run([sys.executable, scanner.__file__, str(snapshot_path),
                                 '--sha256', digest], capture_output=True, text=True, timeout=10)
        assert (replay.returncode == 0) == (expected_status == 'completed')
        assert json.loads(replay.stdout)['status'] == expected_status
