"""Reconcile producer acknowledgements and worker evidence at campaign shutdown."""
from __future__ import annotations

import hashlib
import json
import os
import signal
import stat
from pathlib import Path


def read_object(path: Path) -> dict:
    obj = json.loads(path.read_text())
    if not isinstance(obj, dict):
        raise ValueError(f'invalid report in {path.name}')
    return obj


def verify_retained_snapshot(path: Path, expected_size: int, expected_digest: str) -> None:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected_size:
            raise ValueError('invalid retained snapshot file or length')
        digest = hashlib.sha256()
        remaining = expected_size
        while remaining:
            chunk = stream.read(min(remaining, 128 * 1024))
            if not chunk:
                raise ValueError('truncated retained snapshot')
            digest.update(chunk)
            remaining -= len(chunk)
        if stream.read(1) or digest.hexdigest() != expected_digest:
            raise ValueError('retained snapshot content differs from recorded evidence')


def reconcile(manifest: dict, directory: Path, exit_code: int, interrupted: bool,
              *, terminated_by_harness: bool = False) -> dict:
    required = manifest['expected_checkpoints']
    mode = manifest['settings']['analysis_mode']
    candidate_identities = set()
    counts = {'completed': 0, 'analysis_incomplete': 0, 'checkpoint_skipped': 0}
    errors = []
    worker = {}
    capture = {}
    total_bytes = 0
    received = 0
    instance = None
    try:
        with (directory / 'results.jsonl').open() as results:
            for row in results:
                result = json.loads(row)
                if received >= required or result['checkpoint'] != received + 1:
                    raise ValueError('result checkpoint is out of order')
                if any(result[key] != manifest[key] for key in (
                    'input_id', 'firmware_sha256', 'configuration_sha256', 'placement', 'root_profile'
                )):
                    raise ValueError('result belongs to a different run')
                status = result['status']
                if status not in counts or not isinstance(result['candidates'], list):
                    raise ValueError('invalid checkpoint result')
                if status != 'completed' and result['candidates']:
                    raise ValueError('incomplete traversal reported candidates')
                if status == 'completed':
                    identity = result['instance']
                    if (len(identity) != 32 or int(identity, 16) == 0 or result['generation'] != 1
                            or instance is not None and instance != identity):
                        raise ValueError('invalid completed execution identity')
                    instance = identity
                size = result['snapshot_bytes']
                if type(size) is not int or not 0 < size <= manifest['settings']['snapshot_bytes']:
                    raise ValueError('invalid snapshot length')
                if result['candidates'] or manifest['settings']['save_all_snapshots']:
                    filename = f'{result["instance"]}-{result["generation"]}-{received + 1}.fdleak'
                    if result['snapshot'] != filename or Path(filename).name != filename:
                        raise ValueError('invalid retained snapshot name')
                    verify_retained_snapshot(directory / filename, size, result['snapshot_sha256'])
                for candidate in result['candidates']:
                    allocation_id = candidate['allocation_id']
                    if type(allocation_id) is not int or not 1 <= allocation_id < (1 << 64):
                        raise ValueError('invalid candidate allocation identity')
                    candidate_identities.add((result['instance'], result['generation'], allocation_id))
                counts[status] += 1
                total_bytes += size
                received += 1
    except (OSError, ValueError, TypeError, KeyError) as exc:
        errors.append(f'results: {exc}')
    if received != required:
        errors.append(f'{required - received} checkpoint results missing')

    try:
        worker = read_object(directory / 'worker.json')
        expected = {'captured': received, 'analyzed': counts['completed'],
                    'failed': counts['analysis_incomplete'], 'diagnostic': counts['checkpoint_skipped'],
                    'unique_candidate_objects': len(candidate_identities)}
        if worker.get('drained') is not True or any(
            type(worker.get(key)) is not int or worker[key] != value for key, value in expected.items()
        ):
            errors.append('worker drain, checkpoint totals or candidate count disagree with results')
    except (OSError, ValueError) as exc:
        errors.append(f'worker: {exc}')

    try:
        capture = read_object(directory / 'capture.json')
        expected = {'requested': required, 'pending': 0, 'failed': 0, 'snapshot_bytes': total_bytes}
        if any(type(capture.get(key)) is not int or capture[key] != value
               for key, value in expected.items()):
            errors.append('producer counts or acknowledgements disagree with results')
    except (OSError, ValueError) as exc:
        errors.append(f'capture: {exc}')

    status = 'analysis_incomplete'
    if interrupted:
        errors.append('guest or harness interrupted')
    error_path = directory / 'worker-error.json'
    worker_error = {}
    if error_path.exists():
        try:
            worker_error = read_object(error_path)
        except (OSError, ValueError) as exc:
            errors.append(f'worker error report: {exc}')
    if exit_code or error_path.exists():
        errors.append(f'worker failed (exit {exit_code})')
        producer_disconnected = interrupted and worker_error.get('type') == 'EOFError'
        terminal_interrupt = interrupted and exit_code == -signal.SIGINT
        if not (terminated_by_harness or producer_disconnected or terminal_interrupt):
            status = 'worker_error'
    diagnostic_complete = mode == 'capture_only' and counts['checkpoint_skipped'] == required
    if not errors and counts['completed'] == required and mode != 'capture_only':
        status = 'completed'
    elif not errors and not diagnostic_complete:
        errors.append('required traversal did not complete')

    return dict(status=status, worker=worker, capture=capture, worker_exit=exit_code,
                requested=required, missing_checkpoints=required - received, evidence_errors=errors,
                checkpoint_counts=counts, worker_error=worker_error, diagnostic_complete=diagnostic_complete and not errors)
