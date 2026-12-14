"""Exercise the native Tempo adapter against a deterministic fragmented QMP peer."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import threading

import pytest

from fastdyn.paths import repo_root


@pytest.fixture(scope="module")
def native_probe(tmp_path_factory):
    root = repo_root()
    flags = subprocess.run(
        ["pkg-config", "--cflags", "--libs", "tempo", "json-c"],
        capture_output=True, text=True, check=False,
    )
    if root is None or flags.returncode:
        pytest.skip("native Tempo tests require installed tempo/json-c SDKs")
    libdir = subprocess.check_output(
        ["pkg-config", "--variable=libdir", "tempo"], text=True
    ).strip()
    binary = tmp_path_factory.mktemp("native-tempo") / "probe"
    command = [os.environ.get("CC", "cc"), "-std=c11", "-Wall", "-Wextra", "-Werror"]
    command += shlex.split(os.environ.get("FASTDYN_NATIVE_TEST_CFLAGS", ""))
    command += ["-I", str(root / "include")]
    command += [str(root / "adapters/tempo" / name) for name in
                ("budget_client.c", "tempo.c", "probe.c")]
    command += shlex.split(flags.stdout) + [f"-Wl,-rpath,{libdir}", "-o", str(binary)]
    subprocess.run(command, check=True)
    return binary


class Peer:
    """Test transport only; all participant and grant logic stays native."""

    def __init__(self, path: Path, case: str):
        self.path = str(path)
        self.case = case
        self.current = self.deadline = self.grants = 0
        self.running = False
        self.commands = []
        self.frames_sent = self.bytes_sent = self.bytes_received = 0
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(self.path)
        self.listener.listen(1)
        self.connection = None
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def send(self, value):
        frame = (json.dumps(value) + "\n").encode()
        self.frames_sent += 1
        self.bytes_sent += len(frame)
        # The receiver must retain incomplete fields/frames across reads.
        for start in range(0, len(frame), 7):
            self.connection.sendall(frame[start:start + 7])

    def budget(self):
        return {"currenttime": self.current, "totalbudget": self.deadline,
                "exact": self.case != "inexact"}

    def serve(self):
        try:
            self.connection, _ = self.listener.accept()
            self.send({"QMP": {"version": {"qemu": {"major": 10}}}})
            stream = self.connection.makefile("rb")
            for line in stream:
                self.bytes_received += len(line)
                request = json.loads(line)
                name = request["execute"]
                self.commands.append((name, request.get("arguments", {})))
                reply = {}
                stop_after = False
                if name == "query-commands":
                    reply = [] if self.case == "old" else [{"name": "run-until"}]
                elif name == "query-status":
                    reply = {"running": self.running,
                             "status": "running" if self.running else "paused"}
                elif name == "query-budget":
                    if self.running:
                        self.current += 100000
                    reply = self.budget()
                    if self.case == "clock_type":
                        reply["currenttime"] = "0"
                elif name == "run-until":
                    assert not self.running
                    self.grants += 1
                    previous = self.current
                    self.deadline = request["arguments"]["deadline"]
                    self.send({"event": "RESUME"})
                    if self.case == "retarget" and self.grants == 1:
                        self.running = True
                    else:
                        self.current = (300000 if self.case == "early" and self.grants == 1
                                        else self.deadline + (32 if self.case == "overshoot" else 0))
                        stop_after = True
                    reply = self.budget() | {"currenttime": previous}
                    if self.case == "stop_first":
                        self.send({"event": "STOP"})
                        stop_after = False
                    if self.case == "oversize":
                        self.connection.sendall(b"{" * 65536)
                        continue
                    if self.case == "dead":
                        return
                    if self.case == "shutdown":
                        self.send({"event": "SHUTDOWN"})
                        return
                elif name == "stop":
                    self.running = False
                    self.current = 300000
                    self.send({"event": "STOP"})
                ident = request["id"] + (1 if self.case == "stale" else 0)
                self.send({"return": reply, "id": ident})
                if stop_after:
                    self.send({"event": "STOP"})
        except (OSError, ValueError):
            pass  # Fault cases deliberately make the native peer close first.
        finally:
            if self.connection:
                self.connection.close()

    def close(self):
        if self.connection:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.listener.close()
        self.thread.join(3)
        assert not self.thread.is_alive()


@pytest.mark.parametrize("case", ["normal", "stop_first", "early", "retarget", "budget"])
def test_native_progress(native_probe, tmp_path, case):
    peer = Peer(tmp_path / "qmp.sock", case)
    try:
        mode = case if case in ("early", "retarget", "budget") else "runtime"
        result = subprocess.run([str(native_probe), mode, peer.path],
                                text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr
        assert all(name != "run-for" for name, _ in peer.commands)
        if case != "retarget":
            counts = {name: int(value) for name, value in re.findall(r"(qmp_\w+)=(\d+)", result.stdout)}
            assert counts["qmp_total_requests"] == len(peer.commands)
            assert counts["qmp_total_frames_received"] == peer.frames_sent
            assert counts["qmp_total_bytes_sent"] == peer.bytes_received
            assert counts["qmp_total_bytes_received"] == peer.bytes_sent
            assert 0 < counts["qmp_requests"] < counts["qmp_total_requests"]
            assert counts["qmp_frames_received"] > counts["qmp_requests"]
        if case == "retarget":
            grants = [args["deadline"] for name, args in peer.commands if name == "run-until"]
            assert grants == [60000000000, 800000]
            assert "early_ns=300000" in result.stdout
        elif case == "early":
            assert "reached_ns=300000" in result.stdout
        elif case == "budget":
            assert result.stdout.count("reached_ns=") == 12
            assert "reached_ns=6000000" in result.stdout
            assert "run_wall_seconds=" in result.stdout
        else:
            assert "grants=12" in result.stdout
    finally:
        peer.close()


@pytest.mark.parametrize("case,diagnostic", [
    ("old", "absolute run-until"), ("inexact", "exact budget"),
    ("stale", "mismatched"), ("clock_type", "malformed QMP budget"),
    ("overshoot", "outside grant"), ("oversize", "exceeds 65536"),
    ("dead", "disconnected"), ("shutdown", "shutdown"),
])
def test_native_protocol_failures(native_probe, tmp_path, case, diagnostic):
    peer = Peer(tmp_path / "qmp.sock", case)
    try:
        result = subprocess.run([str(native_probe), "runtime", peer.path],
                                text=True, capture_output=True, timeout=15)
        assert result.returncode != 0
        assert diagnostic in result.stderr
    finally:
        peer.close()


@pytest.fixture(scope="module")
def native_library(native_probe, tmp_path_factory):
    pytest.importorskip("tempo.native", reason="optional Tempo Python control plane unavailable")
    root = repo_root()
    flags = shlex.split(subprocess.check_output(["pkg-config", "--cflags", "--libs", "tempo", "json-c"], text=True))
    libdir = subprocess.check_output(["pkg-config", "--variable=libdir", "tempo"], text=True).strip()
    library = tmp_path_factory.mktemp("native-tempo-plugin") / "libfastdyn_tempo.so"
    command = [os.environ.get("CC", "cc"), "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC"]
    command += shlex.split(os.environ.get("FASTDYN_NATIVE_TEST_CFLAGS", ""))
    command += ["-I", str(root / "include"), str(root / "adapters/tempo/budget_client.c"),
                str(root / "adapters/tempo/tempo.c"), *flags, f"-Wl,-rpath,{libdir}", "-o", str(library)]
    subprocess.run(command, check=True)
    return library


@pytest.mark.parametrize("case", ["normal", "early", "old", "inexact", "overshoot"])
def test_native_configuration_plugin(native_library, tmp_path, monkeypatch, case):
    from tempo.config import from_dict, ConfigError
    from tempo.errors import TempoError
    monkeypatch.setenv("FASTDYN_TEMPO_LIB", str(native_library))
    peer = Peer(tmp_path / "plugin.sock", case)
    raw = {"runtime": {"end_time": "1ms", "plugins": ["fastdyn.tempo"]},
           "regions": [{"execution": "event"}], "coordination": {"mode": "conservative", "window": "0.5ms"},
           "trace": {"enabled": True},
           "participants": [{"name": "guest", "type": "fastdyn", "qmp_socket": Path(peer.path).name, "resolution_ns": "32ns"}]}
    try:
        with from_dict(raw, source=str(tmp_path / "runtime.toml")) as sim:
            if case in ("old", "inexact", "overshoot"):
                with pytest.raises((ConfigError, TempoError)):
                    sim.run()
            else:
                sim.run()
                assert sim.now == 1000000 and sim.finished
                reached = [record["tag"][0] for record in sim.trace.records if record["kind"] == 4]
                assert reached[0] == (300000 if case == "early" else 500000)
                assert reached[-1] == 1000000
                assert sim.stats["advances"] == (3 if case == "early" else 2)
                assert "RESTORE_COMPLETE" not in sim.describe()
    finally:
        peer.close()


def test_native_statistics_abi_and_observation(native_library, tmp_path):
    # This is the installed optional adapter's CFFI layout, not a second client.
    import fastdyn.tempo
    from tempo.native import ffi
    peer = Peer(tmp_path / "statistics.sock", "normal")
    library = ffi.dlopen(str(native_library))
    instance = ffi.new("FastdynTempo **")
    error = ffi.new("char[512]")
    socket_path = ffi.new("char[]", peer.path.encode())
    config = ffi.new("FastdynTempoConfig *", dict(abi_version=2,
        struct_size=ffi.sizeof("FastdynTempoConfig"), qmp_socket=socket_path,
        timeout_ms=1000, resolution_ns=32))
    try:
        assert library.fastdyn_tempo_open(config, instance, error, 512) == 0
        count = len(peer.commands)
        stats = ffi.new("FastdynBudgetStatistics *", dict(abi_version=1,
            struct_size=ffi.sizeof("FastdynBudgetStatistics")))
        assert library.fastdyn_tempo_statistics(instance[0], stats) == 0
        assert stats.requests == count
        assert stats.frames_received == peer.frames_sent
        assert stats.bytes_sent == peer.bytes_received
        assert stats.bytes_received == peer.bytes_sent
        original = bytes(ffi.buffer(stats))
        assert library.fastdyn_tempo_statistics(instance[0], stats) == 0
        assert bytes(ffi.buffer(stats)) == original
        assert len(peer.commands) == count  # inspection performs no QMP I/O
        stats.abi_version = 9
        invalid = bytes(ffi.buffer(stats))
        assert library.fastdyn_tempo_statistics(instance[0], stats) < 0
        assert bytes(ffi.buffer(stats)) == invalid
    finally:
        library.fastdyn_tempo_free(instance[0])
        peer.close()


@pytest.mark.parametrize('failure', [None, 'old', 'overshoot'])
def test_owned_guest_configuration_lifetime(native_library, tmp_path, monkeypatch, failure):
    from tempo.config import from_dict, ConfigError
    from tempo.errors import TempoError
    import fastdyn.tempo_guest
    peers = []
    class Guest:
        def __init__(self, machine, base, timeout, logs, work_root=None):
            case = machine['Machine'].get('test_case', 'normal')
            self.peer = Peer(tmp_path / f'owned-{len(peers)}.sock', case)
            self.socket = Path(self.peer.path)
            self.closed = False
            peers.append(self)
        def close(self):
            assert not self.closed
            self.closed = True
            self.peer.close()
    monkeypatch.setattr(fastdyn.tempo_guest, 'ManagedGuest', Guest)
    raw = {'runtime': {'end_time': '1ms', 'plugins': ['fastdyn.tempo']},
           'regions': [{'execution': 'event'}],
           'coordination': {'mode': 'conservative', 'window': '0.5ms'},
           'participants': [dict(name=f'guest{i}', type='fastdyn', library=str(native_library),
                                 launch={'machine': {'Machine': {'test_case': failure if i==1 and failure else 'normal'}}})
                            for i in range(3)]}
    with from_dict(raw) as sim:
        if failure:
            with pytest.raises((ConfigError, TempoError)): sim.run()
        else:
            sim.run()
            assert sim.finished and sim.now == 1000000
        assert peers and all(p.closed for p in peers)
    assert all(p.closed for p in peers)


def test_managed_guest_process_and_files(tmp_path, monkeypatch):
    import fastdyn.tempo_guest as module
    original = subprocess.Popen
    processes = []
    def start(command, **kwargs):
        # Real owned process and Unix endpoint, independent of QEMU availability.
        code = ('import socket,sys; s=socket.socket(socket.AF_UNIX); '
                's.bind(sys.argv[1]); s.listen(); sys.stdin.buffer.read(); s.close()')
        process = original([sys.executable, '-c', code, str(Path(command[-1])/'qmp.sock')], **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(module.subprocess, 'Popen', start)
    guest = module.ManagedGuest({'Machine': {}}, tmp_path, 2000)
    assert guest.socket.exists()
    guest.close()
    guest.close()
    assert processes[0].poll() is not None and not guest.work.exists()


def test_managed_startup_exit_is_reaped(tmp_path, monkeypatch):
    import fastdyn.tempo_guest as module
    original = subprocess.Popen
    processes, directories = [], []
    def start(command, **kwargs):
        directories.append(Path(command[-1]))
        process = original([sys.executable, '-c', 'raise SystemExit(17)'], **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(module.subprocess, 'Popen', start)
    with pytest.raises(RuntimeError, match='startup.*17'):
        module.ManagedGuest({'Machine': {}}, tmp_path, 2000)
    assert all(p.poll() is not None for p in processes)
    assert all(not p.exists() for p in directories)


def test_managed_startup_timeout_cleans_session(tmp_path, monkeypatch):
    import fastdyn.tempo_guest as module
    original = subprocess.Popen
    processes, directories = [], []
    def start(command, **kwargs):
        directories.append(Path(command[-1]))
        process = original([sys.executable, '-c', 'import sys; sys.stdin.buffer.read()'], **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(module.subprocess, 'Popen', start)
    with pytest.raises(RuntimeError, match='startup timed out'):
        module.ManagedGuest({'Machine': {}}, tmp_path, 50)
    assert all(p.poll() is not None for p in processes)
    assert all(not p.exists() for p in directories)
