"""Time the stock QEMU firmware markers, then validate the stopped guest through QMP."""
import json
import os
from pathlib import Path
import re
import selectors
import signal
import struct
import subprocess
import time

from freertos_board import CPU, INPUT_ADDRESS, MACHINE
from result_schema import schema, stats_mismatches


def args(qemu, elf, inp):
    return [str(qemu), '-M', MACHINE, '-cpu', CPU, '-kernel', str(elf), '-display', 'none',
            '-monitor', 'none', '-serial', 'none', '-device',
            f'loader,file={inp},addr={INPUT_ADDRESS:#x},force-raw=on']


def qmp(proc, name, **arguments):
    proc.stdin.write((json.dumps({'execute': name, 'arguments': arguments}) + '\n').encode())
    proc.stdin.flush()
    for line in proc.stdout:
        # Some generic machine builds print the realized RAM map on stdout.
        if not line.lstrip().startswith(b'{'):
            continue
        msg = json.loads(line)
        if 'return' in msg:
            return msg['return']
        if 'error' in msg:
            raise RuntimeError(msg)
    raise RuntimeError(f'QMP connection closed during {name}')


def measure(qemu, observer, elf, inp, markers, expected, name, scratch, env, *, machine_args=None):
    argv = [*(args(qemu, elf, inp) if machine_args is None else machine_args), '-qmp', 'stdio', '-plugin',
            f'{observer},start={markers["start"]},end={markers["end"]}']
    command = ['timeout', '--kill-after=1s', '120s', 'setarch', os.uname().machine, '-R', *argv]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, start_new_session=True) as proc:
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(proc.stderr, selectors.EVENT_READ)
                deadline = time.monotonic() + 120
                log = []
                while True:
                    if not ready.select(max(0, deadline - time.monotonic())):
                        raise TimeoutError('stock QEMU did not complete its guest workload')
                    line = proc.stderr.readline()
                    if not line:
                        raise ValueError(f'stock QEMU ended before the marker: {log[-5:]}')
                    log.append(line)
                    m = re.fullmatch(rb'TREBUCHET_WINDOW_NS=(\d+)\n', line)
                    if m:
                        elapsed = int(m[1])
                        break
            qmp(proc, 'qmp_capabilities')
            done = markers['done']
            for _ in range(64):
                qmp(proc, 'stop')
                registers = qmp(proc, 'human-monitor-command', **{'command-line': 'info registers'})
                regs = {int(i): int(v, 16) for i, v in re.findall(r'\bR(\d+)=(\w+)', registers)}
                if done <= regs[15] < done + 8:
                    break
                qmp(proc, 'cont')
                time.sleep(0.001)
            else:
                raise ValueError('stock guest did not reach the completion loop')
            _, fields, _ = schema(name)
            dump = Path(scratch) / 'stock-result.bin'
            qmp(proc, 'pmemsave', val=markers['result'], size=4 * len(fields), filename=str(dump))
            data = struct.unpack('<' + 'I' * len(fields), dump.read_bytes())
            errors = stats_mismatches(data, expected, name)
            # Report4 returns immediately before vComputeDone, preserving its r3.
            if name == 'compute' and regs[3] != expected[-1]:
                errors.append('final Compute KV checksum differs')
            if errors:
                raise ValueError(f'stock {name}: {errors}')
            qmp(proc, 'quit')
            if proc.wait(timeout=5):
                raise ValueError('stock QEMU did not exit cleanly')
            return elapsed
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
