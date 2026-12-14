"""Setup-only ownership of a FastDyn guest for the optional Tempo adapter.

Execution uses run_config and the native budget client. This module never polls
simulation time or handles simulator messages in Python.
"""
from __future__ import annotations
import copy
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time


def _toml(value):
    if isinstance(value, bool): return str(value).lower()
    if isinstance(value, str): return json.dumps(value)
    if isinstance(value, int): return str(value)
    if isinstance(value, float) and math.isfinite(value): return repr(value)
    if isinstance(value, list): return '[' + ', '.join(_toml(v) for v in value) + ']'
    if isinstance(value, dict): return '{' + ', '.join(json.dumps(k)+' = '+_toml(v) for k,v in value.items()) + '}'
    raise ValueError('machine configuration contains a non-TOML value')


class ManagedGuest:
    """Own one isolated launch session; close is bounded and idempotent."""
    def __init__(self, machine, base, timeout_ms=20000, log_directory=None, work_root=None):
        self.temporary = tempfile.TemporaryDirectory(prefix='fastdyn-tempo-', dir=work_root)
        self.work = Path(self.temporary.name)
        self.socket = self.work / 'qmp.sock'
        self.process = None
        self.log_directory = log_directory
        self.closed = False
        try:
            data = copy.deepcopy(machine)
            settings = data.setdefault('Machine', {})
            for key in ('stop_on_start', 'exact_budget_stop'):
                if settings.get(key, True) is not True:
                    raise ValueError('managed guest requires Machine.'+key+'=true')
                settings[key] = True
            # A managed instance owns its endpoints and writable memory. In
            # particular monitor port 0 disables global port-based cleanup.
            settings.update(qmp_socket=str(self.socket), monitor_port=0, reset_memory_files=True)
            settings['exit_timeout_ms'] = min(timeout_ms, 5000)
            for index, bank in enumerate(data.get('Memory', {}).values()):
                if isinstance(bank, dict) and bank.get('backend', 'file') == 'file':
                    bank['memory_file'] = str(self.work / f'ram-{index}.bin')
            config = self.work / 'guest.toml'
            config.write_text('\n'.join(json.dumps(k)+' = '+_toml(v) for k,v in data.items())+'\n')
            env = dict(os.environ)
            # An inherited single-guest override must not merge fleet endpoints.
            env.pop('FASTDYN_QMP_SOCKET', None)
            env['FASTDYN_QEMU_MEMORY_DIR'] = str(self.work)
            with (self.work/'launch.log').open('wb') as log:
                self.process = subprocess.Popen(
                    [sys.executable, '-m', 'fastdyn.tempo_guest', str(config), str(self.work)],
                    cwd=base, env=env, stdin=subprocess.PIPE, stdout=log, stderr=log,
                    start_new_session=True)
            deadline = time.monotonic() + timeout_ms / 1000
            while not self.socket.exists():
                code = self.process.poll()
                if code is not None:
                    raise RuntimeError(f'guest exited during startup ({code}): '+self.diagnostic())
                if time.monotonic() >= deadline:
                    raise RuntimeError('guest startup timed out: '+self.diagnostic())
                time.sleep(.01)
        except BaseException:
            self.close()
            raise

    def diagnostic(self):
        path = self.work/'launch.log'
        if not path.exists(): return ''
        with path.open('rb') as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell()-4096))
            return stream.read().decode(errors='replace')

    def close(self):
        if self.closed: return
        self.closed = True
        try:
            if self.process is not None:
                # EOF also stops the guest if the owning controller dies.
                try:
                    self.process.stdin.write(b"stop\n")
                    self.process.stdin.flush()
                except (BrokenPipeError, OSError): pass
                try: self.process.stdin.close()
                except (BrokenPipeError, OSError): pass
                try: self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    try: os.killpg(self.process.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
                    self.process.wait(timeout=5)
                # Remove any helpers surviving an abnormal launcher exit.
                try: os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError: pass
            if self.log_directory:
                self.log_directory.mkdir(parents=True, exist_ok=True)
                for name in ('launch.log', 'guest.toml', 'fastdyn_timing.jsonl'):
                    if (self.work/name).exists():
                        shutil.copyfile(self.work/name, self.log_directory/(self.work.name+'-'+name))
        finally:
            self.temporary.cleanup()


def main():
    from fastdyn import run_config
    # Keep the controller lifetime pipe out of QEMU's stdin and descendants.
    # Firmware serial input must never consume a supervisor shutdown command.
    control_fd = os.dup(0)
    os.set_inheritable(control_fd, False)
    with open(os.devnull, "rb") as null: os.dup2(null.fileno(), 0)
    parent_gone = threading.Event()
    def parent_lifetime():
        with os.fdopen(control_fd, "rb") as control:
            command = control.read()
        if command != b"stop\n": parent_gone.set()
        # Interrupt the entire private group so run_config reaps QEMU normally.
        os.killpg(os.getpgrp(), signal.SIGINT)
    threading.Thread(target=parent_lifetime, daemon=True).start()
    try:
        run_config(sys.argv[1], work_dir=sys.argv[2], persist_work_dir=True, build_fmu=False)
    except KeyboardInterrupt:
        pass
    finally:
        if parent_gone.is_set():
            shutil.rmtree(sys.argv[2], ignore_errors=True)


if __name__ == '__main__': main()
