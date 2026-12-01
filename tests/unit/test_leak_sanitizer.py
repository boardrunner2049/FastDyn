"""Conservative traversal, immutable wire format, and bounded-worker regressions."""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
HOST = ROOT_DIR / 'virtuals/leak_sanitizer/host'
spec = importlib.util.spec_from_file_location('leak_scanner_test', HOST / 'scanner.py')
scanner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = scanner
spec.loader.exec_module(scanner)


def wire(objects, roots=(), registers=(), *, width=4, endian='little', generation=1,
         checkpoint=1, status=0, provider_status=0, manifest=None):
    records = []
    for ident, base, payload in objects:
        data = scanner.OBJECT.pack(ident, base, len(payload), 0x8001001, 0x8002000, 0, base, len(payload)) + payload
        records.append(scanner.RECORD.pack(1, len(data)) + data)
    for addr, owner, data in roots:
        item = scanner.ROOT.pack(0, 0 if addr else 1, addr, owner, len(data)) + data
        records.append(scanner.RECORD.pack(2, len(item)) + item)
    for name, data in registers:
        item = scanner.REGISTER.pack(name.encode(), len(data), 0) + data
        records.append(scanner.RECORD.pack(3, len(item)) + item)
    item = scanner.PROVIDER.pack(b'test-roots', provider_status, provider_status)
    records.append(scanner.RECORD.pack(4, len(item)) + item)
    if manifest is not None:
        item = json.dumps(manifest).encode()
        records.append(scanner.RECORD.pack(5, len(item)) + item)
    body = b''.join(records)
    return scanner.HEADER.pack(scanner.MAGIC, 1, width, int(endian == 'big'), status,
                               generation, checkpoint, b'x'*16, len(objects), len(roots),
                               len(registers), 1, 4096, scanner.HEADER.size + len(body)) + body


def ids(raw, **kwargs):
    result = scanner.analyze(scanner.decode(raw), **kwargs)
    assert result['status'] == 'completed'
    return {o['allocation_id'] for o in result['candidates']}


@pytest.mark.parametrize('width,endian', [(4, 'little'), (4, 'big'), (8, 'little'), (8, 'big')])
def test_chain_cycles_and_unaligned_roots(width, endian):
    p = lambda value: value.to_bytes(width, endian)
    base = 0x100000000 if width == 8 else 0x60000000
    objects = [(1, base, b'X' + p(base+0x100)), (2, base+0x100, p(base)),
               (3, base+0x200, p(base+0x300)), (4, base+0x300, p(base+0x200))]
    assert ids(wire(objects, [(0x2000, 0, b'?' + p(base+1))], width=width, endian=endian)) == {3, 4}
    assert ids(wire(objects, width=width, endian=endian)) == {1, 2, 3, 4}


def test_end_at_next_base_and_zero_token():
    raw = wire([(1, 0x1000, b'abcd'), (2, 0x1004, b'efgh'), (3, 0x2000, b'')],
               [(0, 0, struct.pack('<II', 0x1004, 0x2000))])
    assert ids(raw) == set()


def test_stack_owner_and_full_payload_retention():
    # An explicit stack owner retains its full requested payload, including stale words.
    raw = wire([(1, 0x1000, struct.pack('<I', 0x2000)), (2, 0x2000, b'abcd')],
               [(0, 0x1000, b'')])
    assert not ids(raw)


@pytest.mark.parametrize('source', ['register', 'task', 'isr', 'device'])
def test_provider_roots(source):
    objects = [(1, 0x1000, b'abcd')]
    pointer = struct.pack('<I', 0x1000)
    raw = wire(objects, registers=[('r0', pointer)]) if source == 'register' else wire(objects, [(0x2000, 0, pointer)])
    assert not ids(raw)


def test_metadata_is_not_a_root_and_freed_objects_are_absent():
    # Captured allocation record itself holds 0x1000, but cannot seed traversal.
    assert ids(wire([(1, 0x1000, b'abcd')])) == {1}
    # An old pointer to an absent retired allocation does not scan its old bytes.
    assert ids(wire([(1, 0x1000, b'abcd')], [(0, 0, struct.pack('<I', 0x3000))])) == {1}


def test_root_segment_boundary_and_gap():
    pointer = struct.pack('<I', 0x1000)
    obj = [(1, 0x1000, b'abcd')]
    assert not ids(wire(obj, [(0x2000, 0, pointer[:2]), (0x2002, 0, pointer[2:])]))
    assert ids(wire(obj, [(0x2000, 0, pointer[:2]), (0x2003, 0, pointer[2:])])) == {1}


def test_integer_false_retention_and_padding_limit():
    assert not ids(wire([(1, 0x1000, b'abcd')], [(0, 0, struct.pack('<I', 0x1000))]))
    assert ids(wire([(1, 0x1000, b'abcd')], [(0, 0, struct.pack('<I', 0x1005))])) == {1}


def test_failed_capture_or_budget_never_labels_unvisited_leaks():
    for raw in (wire([(1, 0x1000, b'abcd')], status=1),
                wire([(1, 0x1000, b'abcd')], provider_status=1)):
        result = scanner.analyze(scanner.decode(raw))
        assert result['status'] == 'analysis_incomplete' and result['candidates'] == []
    result = scanner.analyze(scanner.decode(wire([(1, 0x1000, b'abcd')], [(0, 0x1000, b'')])), max_scan_bytes=1)
    assert result['status'] == 'analysis_incomplete' and not result['candidates']


def test_snapshot_ownership_and_reset_identity():
    live = bytearray(struct.pack('<I', 0x1000))
    raw = wire([(1, 0x1000, b'abcd')], [(0, 0, bytes(live))])
    live[:] = b'\0'*4
    assert not ids(raw)
    next_epoch = scanner.decode(wire([(1, 0x1000, b'abcd')], generation=2))
    assert scanner.analyze(next_epoch)['generation'] == 2
    assert ids(wire([(1, 0x1000, b'abcd')], generation=2)) == {1}


def test_bad_wire_and_address_wrap():
    raw = wire([(1, 0x1000, b'abcd')])
    for bad in (raw[:-1], raw + b'\0', b'bad'):
        with pytest.raises(ValueError):
            scanner.decode(bad)
    with pytest.raises(ValueError):
        scanner.decode(wire([(1, 0xffffffff, b'abcd')]))
    with pytest.raises(ValueError):
        scanner.decode(wire([(1, 0x1000, b'abcd'), (2, 0x1001, b'abcd')]))


def start_worker(tmp_path, *, timeout=3):
    settings = dict(analysis_mode='async', snapshot_bytes=1048576, scan_bytes=1048576,
                    worker_timeout_seconds=timeout, save_all_snapshots=True)
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps(dict(settings=settings, firmware_sha256='test',
        configuration_sha256='test', revisions={}, input_id='input-A', placement='left',
        root_profile='test', pointer_model='direct')))
    listener = socket.socket(socket.AF_UNIX)
    address = str(tmp_path / 'socket')
    listener.bind(address)
    listener.listen(1)
    read, write = os.pipe()
    worker = subprocess.Popen([sys.executable, str(HOST / 'worker.py'), str(manifest),
        '--listen-fd', str(listener.fileno()), '--ready-fd', str(write)],
        pass_fds=(listener.fileno(), write), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(write)
    assert os.read(read, 1) == b'R'
    os.close(read)
    connection = socket.socket(socket.AF_UNIX)
    connection.connect(address)
    connection.settimeout(5)
    listener.close()
    return worker, connection


def receive(sock, size):
    result = b''
    while len(result) < size:
        part = sock.recv(size - len(result))
        if not part:
            raise EOFError
        result += part
    return result


def test_persistent_worker_matches_sync_and_keeps_epoch_identity(tmp_path):
    worker, sock = start_worker(tmp_path)
    raws = [wire([(1, 0x1000, b'abcd')], generation=g, checkpoint=g) for g in (1, 2)]
    with sock:
        for raw in raws:
            sock.sendall(struct.pack('<Q', len(raw)) + raw)
        for g in (1, 2):
            seq, status, count, cpu, latency = struct.unpack('<QIIQQ', receive(sock, 32))
            assert (seq, status, count) == (g, 0, 1)
        sock.sendall(bytes(8))
    assert worker.wait(timeout=5) == 0
    results = [json.loads(line) for line in (tmp_path / 'results.jsonl').read_text().splitlines()]
    for raw, result in zip(raws, results):
        sync = scanner.analyze(scanner.decode(raw))
        for key in ('instance', 'generation', 'checkpoint', 'status', 'candidates'):
            assert result[key] == sync[key]
        assert result['input_id'] == 'input-A'
    assert json.loads((tmp_path / 'worker.json').read_text())['unique_candidate_objects'] == 2


def test_idle_worker_accepts_checkpoint_after_deadline(tmp_path):
    worker, sock = start_worker(tmp_path, timeout=1)
    raw = wire([], checkpoint=1)
    with sock:
        time.sleep(1.2)
        sock.sendall(struct.pack('<Q', len(raw)) + raw)
        sequence, status, *_ = struct.unpack('<QIIQQ', receive(sock, 32))
        assert (sequence, status) == (1, 0)
        sock.sendall(bytes(8))
    assert worker.wait(timeout=5) == 0
    assert next(tmp_path.glob('*.fdleak')).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('partial', [bytes([7]), struct.pack('<Q', 2) + b'a'])
def test_incomplete_frame_has_deadline(tmp_path, partial):
    worker, sock = start_worker(tmp_path, timeout=1)
    with sock:
        sock.sendall(partial)
        assert worker.wait(timeout=5) != 0
    error = json.loads((tmp_path / 'worker-error.json').read_text())
    assert error['status'] == 'worker_error' and error['type'] == 'TimeoutError'


def test_worker_exits_if_launcher_dies_before_emulator_connects(tmp_path):
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps(dict(settings={'worker_timeout_seconds': 1})))
    # Use an isolated subreaper so the test can collect both launcher and orphan.
    script = """
import ctypes, os, socket, subprocess, sys
from pathlib import Path
assert ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
if os.fork() == 0:
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(Path(sys.argv[2]).with_name('listener')))
    listener.listen(1)
    read_fd, write_fd = os.pipe()
    proc = subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2],
        '--listen-fd', str(listener.fileno()), '--ready-fd', str(write_fd),
        '--owner-pid', str(os.getpid())], pass_fds=(listener.fileno(), write_fd))
    os.close(write_fd)
    if os.read(read_fd, 1) != b'R':
        os._exit(2)
    os._exit(0)
codes = sorted(os.waitstatus_to_exitcode(os.wait()[1]) for _ in range(2))
assert codes == [0, 1], codes
"""
    subprocess.run([sys.executable, '-c', script, str(HOST / 'worker.py'), str(manifest)],
                   check=True, capture_output=True, timeout=10)
    error = json.loads((tmp_path / 'worker-error.json').read_text())
    assert error['reason'] == 'worker launcher terminated'


def test_peer_disconnect_before_drain_is_failure(tmp_path):
    worker, sock = start_worker(tmp_path)
    sock.close()
    assert worker.wait(timeout=5) != 0
    error = json.loads((tmp_path / 'worker-error.json').read_text())
    assert error['status'] == 'worker_error' and error['type'] == 'EOFError'


def test_malformed_worker_input_is_explicit_failure(tmp_path):
    worker, sock = start_worker(tmp_path)
    with sock:
        sock.sendall(struct.pack('<Q', 3) + b'bad')
    assert worker.wait(timeout=5) != 0
    assert json.loads((tmp_path / 'worker-error.json').read_text())['status'] == 'worker_error'


def test_declared_providers_are_target_independent_and_required():
    obj = [(1, 0x1000, b'abcd')]
    raw = wire(obj, manifest={'root_profile': 'another-target', 'required_providers': ['test-roots']})
    assert ids(raw) == {1}
    raw = wire(obj, manifest={'required_providers': ['missing-device-provider']})
    result = scanner.analyze(scanner.decode(raw))
    assert result['status'] == 'analysis_incomplete' and not result['candidates']


def test_page_index_covers_later_pages_and_shared_zero_token():
    assert not ids(wire([(1, 0x1000, bytes(8193))], [(0, 0, struct.pack('<I', 0x3000))]))
    assert not ids(wire([(1, 0x1000, b'abcd'), (2, 0x1000, b'')],
                        [(0, 0, struct.pack('<I', 0x1000))]))
