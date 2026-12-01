"""Persistent FIFO leak worker; receives owned binary snapshots, never emulator pointers."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import resource
import signal
import socket
import struct
import tempfile
import time
from pathlib import Path

from scanner import analyze, decode

ACK = struct.Struct('<QIIQQ')


def receive(sock, size, deadline):
    data = bytearray(size)
    view = memoryview(data)
    while view:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('snapshot frame deadline expired')
        sock.settimeout(remaining)
        n = sock.recv_into(view)
        if not n:
            raise EOFError('snapshot transport closed within frame')
        view = view[n:]
    return bytes(data)


def next_frame(connection, timeout, budget):
    # Firmware can execute indefinitely between checkpoints. A single deadline
    # applies from the first header byte through the last payload byte.
    connection.settimeout(None)
    header = connection.recv(8)
    if not header:
        raise EOFError('producer disconnected before drain')
    deadline = time.monotonic() + timeout
    if len(header) < 8:
        header += receive(connection, 8 - len(header), deadline)
    length, = struct.unpack('<Q', header)
    if length > budget:
        raise ValueError('snapshot transport budget')
    return receive(connection, length, deadline)


def accept_producer(listener):
    while True:
        connection, _ = listener.accept()
        try:
            credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            _, uid, _ = struct.unpack('3i', credentials)
        except BaseException:
            connection.close()
            raise
        if uid == os.geteuid():
            return connection
        connection.close()


def publish_snapshot(path, raw):
    # mkstemp restricts guest RAM to the host account from the first byte.
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as file:
            file.write(raw)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def bind_worker_lifetime(parent_pid):
    # A killed launcher cannot execute its cleanup callbacks. Arrange a kernel
    # notification so the idle listener still exits. Check for the startup race.
    def interrupted(signum, frame):
        raise RuntimeError('worker launcher terminated')

    signal.signal(signal.SIGTERM, interrupted)
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    if prctl(1, signal.SIGTERM, 0, 0, 0) != 0:  # Linux PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), 'cannot bind worker lifetime to launcher')
    if os.getppid() != parent_pid:
        raise RuntimeError('worker launcher exited before startup')


def run(listener, manifest_path, ready_fd):
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    artifacts = manifest_path.parent
    started = time.monotonic_ns()
    cpu_start = time.process_time_ns()
    counts = dict(captured=0, analyzed=0, failed=0, diagnostic=0)
    identities = set()
    sites = {}
    with listener, (artifacts / 'results.jsonl').open('w') as out:
        os.write(ready_fd, b'R')
        os.close(ready_fd)
        connection = accept_producer(listener)
        with connection:
            process_frames(connection, out, manifest, manifest_bytes, artifacts, counts,
                           identities, sites)
    (artifacts / 'worker.json').write_text(json.dumps(dict(
        **counts, unique_candidate_objects=len(identities), drained=True,
        worker_cpu_ns=time.process_time_ns() - cpu_start,
        worker_lifetime_ns=time.monotonic_ns() - started,
        allocation_sites=[dict(pc=pc, unique_objects=len(objects), requested_bytes=sum(objects.values()))
                          for pc, objects in sorted(sites.items())],
        peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        affinity=sorted(os.sched_getaffinity(0))), indent=2) + '\n')


def process_frames(connection, out, manifest, manifest_bytes, artifacts, counts, identities, sites):
    settings = manifest['settings']
    instance = None
    timeout = settings['worker_timeout_seconds']
    while True:
        raw = next_frame(connection, timeout, settings['snapshot_bytes'])
        if not raw:
            return
        t, cpu = time.monotonic_ns(), time.process_time_ns()
        snapshot = decode(raw, settings['snapshot_bytes'])
        sequence = counts['captured'] + 1
        if snapshot.checkpoint != sequence or sequence > manifest.get('expected_checkpoints', sequence):
            raise ValueError('unexpected checkpoint sequence')
        if not snapshot.status and manifest['root_profile'] == 'freertos_queue_v1':
            if snapshot.manifest != manifest_bytes or snapshot.generation != 1:
                raise ValueError('snapshot identity differs from launched run')
            if instance is None:
                instance = snapshot.instance
            if snapshot.instance != instance or int(instance, 16) == 0:
                raise ValueError('unexpected snapshot execution instance')
        counts['captured'] += 1
        if settings['analysis_mode'] == 'capture_only' and not snapshot.status:
            result = dict(instance=snapshot.instance, generation=snapshot.generation,
                          checkpoint=snapshot.checkpoint, status='checkpoint_skipped',
                          reason='diagnostic_capture_only', candidates=[])
            counts['diagnostic'] += 1
            status = 3
        else:
            result = analyze(snapshot, settings['scan_bytes'], timeout,
                             expected_profile=manifest['root_profile'])
            status = 0 if result['status'] == 'completed' else 1
            counts['analyzed' if status == 0 else 'failed'] += 1
        result.update(firmware_sha256=manifest['firmware_sha256'],
                      configuration_sha256=manifest['configuration_sha256'],
                      revisions=manifest['revisions'], input_id=manifest['input_id'],
                      placement=manifest['placement'], root_profile=manifest['root_profile'],
                      pointer_model=manifest['pointer_model'])
        if result['candidates'] or settings['save_all_snapshots']:
            name = f'{snapshot.instance}-{snapshot.generation}-{snapshot.checkpoint}.fdleak'
            publish_snapshot(artifacts / name, raw)
            result['snapshot'] = name
            result['snapshot_sha256'] = hashlib.sha256(raw).hexdigest()
        for obj in result['candidates']:
            identity = (snapshot.instance, snapshot.generation, obj['allocation_id'])
            identities.add(identity)
            sites.setdefault(obj['allocation_pc'], {})[identity] = obj['requested_bytes']
        elapsed, cpu = time.monotonic_ns() - t, time.process_time_ns() - cpu
        result.update(worker_cpu_ns=cpu, worker_latency_ns=elapsed, snapshot_bytes=len(raw))
        out.write(json.dumps(result) + '\n')
        out.flush()
        ack = ACK.pack(snapshot.checkpoint, status, len(result['candidates']), cpu, elapsed)
        del raw, snapshot, result
        connection.settimeout(timeout)
        connection.sendall(ack)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--listen-fd', type=int, required=True)
    parser.add_argument('--ready-fd', type=int, required=True)
    parser.add_argument('--owner-pid', type=int)
    args = parser.parse_args()
    try:
        if args.owner_pid is not None:
            bind_worker_lifetime(args.owner_pid)
        run(socket.socket(fileno=args.listen_fd), args.manifest, args.ready_fd)
    except Exception as exc:
        (args.manifest.parent / 'worker-error.json').write_text(json.dumps({
            'status': 'worker_error', 'reason': str(exc), 'type': type(exc).__name__}) + '\n')
        raise
