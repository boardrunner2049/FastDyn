"""Exercise the native Tempo adapter against a deterministic fragmented QMP peer."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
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
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(self.path)
        self.listener.listen(1)
        self.connection = None
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def send(self, value):
        frame = (json.dumps(value) + "\n").encode()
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


@pytest.mark.parametrize("case", ["normal", "stop_first", "early", "retarget"])
def test_native_progress(native_probe, tmp_path, case):
    peer = Peer(tmp_path / "qmp.sock", case)
    try:
        mode = case if case in ("early", "retarget") else "runtime"
        result = subprocess.run([str(native_probe), mode, peer.path],
                                text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr
        assert all(name != "run-for" for name, _ in peer.commands)
        if case == "retarget":
            grants = [args["deadline"] for name, args in peer.commands if name == "run-until"]
            assert grants == [60000000000, 800000]
            assert "early_ns=300000" in result.stdout
        elif case == "early":
            assert "reached_ns=300000" in result.stdout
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
