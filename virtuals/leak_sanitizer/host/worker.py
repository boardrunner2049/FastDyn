"""Persistent FIFO leak worker; receives owned binary snapshots, never emulator pointers."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import socket
import struct
import time
from pathlib import Path

from scanner import analyze, decode

ACK = struct.Struct('<QIIQQ')


def receive(sock, size):
    data = bytearray(size)
    view = memoryview(data)
    while view:
        n = sock.recv_into(view)
        if not n:
            raise EOFError('snapshot transport closed')
        view = view[n:]
    return bytes(data)


def run(listener, manifest_path):
    manifest = json.loads(manifest_path.read_text())
    settings = manifest['settings']
    artifacts = manifest_path.parent
    started = time.monotonic_ns()
    cpu_start = time.process_time_ns()
    counts = dict(captured=0, analyzed=0, failed=0, diagnostic=0)
    identities = set()
    sites = {}
    with listener, listener.accept()[0] as connection, (artifacts / 'results.jsonl').open('w') as out:
        connection.settimeout(settings['worker_timeout_seconds'])
        while True:
            length, = struct.unpack('<Q', receive(connection, 8))
            if not length:
                break
            if length > settings['snapshot_bytes']:
                raise ValueError('snapshot transport budget')
            raw = receive(connection, length)
            t, cpu = time.monotonic_ns(), time.process_time_ns()
            snapshot = decode(raw, settings['snapshot_bytes'])
            counts['captured'] += 1
            if settings['analysis_mode'] == 'capture_only':
                result = dict(instance=snapshot.instance, generation=snapshot.generation,
                              checkpoint=snapshot.checkpoint, status='checkpoint_skipped',
                              reason='diagnostic_capture_only', candidates=[])
                counts['diagnostic'] += 1
                status = 3
            else:
                result = analyze(snapshot, settings['scan_bytes'], settings['worker_timeout_seconds'])
                status = 0 if result['status'] == 'completed' else 1
                counts['analyzed' if status == 0 else 'failed'] += 1
            result.update(firmware_sha256=manifest['firmware_sha256'],
                          configuration_sha256=manifest['configuration_sha256'],
                          revisions=manifest['revisions'], input_id=manifest['input_id'],
                          placement=manifest['placement'], root_profile=manifest['root_profile'],
                          pointer_model=manifest['pointer_model'])
            if result['candidates'] or settings['save_all_snapshots']:
                name = f'{snapshot.instance}-{snapshot.generation}-{snapshot.checkpoint}.fdleak'
                (artifacts / name).write_bytes(raw)
                result['snapshot'] = name
                result['snapshot_sha256'] = hashlib.sha256(raw).hexdigest()
            for obj in result['candidates']:
                identity = (snapshot.instance, snapshot.generation, obj['allocation_id'])
                identities.add(identity)
                sites.setdefault(obj['allocation_pc'], {})[identity] = obj['requested_bytes']
            elapsed, cpu = time.monotonic_ns() - t, time.process_time_ns() - cpu
            result.update(worker_cpu_ns=cpu, worker_latency_ns=elapsed, snapshot_bytes=length)
            out.write(json.dumps(result) + '\n')
            out.flush()
            connection.sendall(ACK.pack(snapshot.checkpoint, status, len(result['candidates']), cpu, elapsed))
    (artifacts / 'worker.json').write_text(json.dumps(dict(
        **counts, unique_candidate_objects=len(identities), drained=True,
        worker_cpu_ns=time.process_time_ns() - cpu_start,
        worker_lifetime_ns=time.monotonic_ns() - started,
        allocation_sites=[dict(pc=pc, unique_objects=len(objects), requested_bytes=sum(objects.values()))
                          for pc, objects in sorted(sites.items())],
        peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        affinity=sorted(os.sched_getaffinity(0))), indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--listen-fd', type=int, required=True)
    parser.add_argument('--ready-fd', type=int, required=True)
    args = parser.parse_args()
    try:
        os.write(args.ready_fd, b'R')
        os.close(args.ready_fd)
        run(socket.socket(fileno=args.listen_fd), args.manifest)
    except Exception as exc:
        (args.manifest.parent / 'worker-error.json').write_text(json.dumps({
            'status': 'worker_error', 'reason': str(exc), 'type': type(exc).__name__}) + '\n')
        raise
