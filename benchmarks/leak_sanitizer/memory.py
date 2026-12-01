"""Separate sampled process-tree memory diagnostics; never mix these timings with performance."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import time

import psutil


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('configs', type=Path, help='directory produced by measure.py')
    parser.add_argument('output', type=lambda p: Path(p).resolve())
    parser.add_argument('--repetitions', type=int, default=3)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    with (args.output / 'memory.jsonl').open('x') as out:
        for repeat in range(args.repetitions):
            for mode in 'ABCDE':
                work = args.output / f'{repeat}-{mode}'
                with (args.output / f'{repeat}-{mode}.log').open('w') as log:
                    process = subprocess.Popen(['taskset', '-c', '3', 'fastdyn', '-q', 'run', '-c',
                                                str(args.configs / f'{mode}.toml'), '-o', str(work)],
                                               stdout=log, stderr=log)
                    parent = psutil.Process(process.pid)
                    roles, aggregate = {}, dict(rss=0, pss=0, uss=0, vms=0)
                    while process.poll() is None:
                        totals = dict.fromkeys(aggregate, 0)
                        try:
                            members = [parent, *parent.children(recursive=True)]
                        except psutil.Error:
                            members = []
                        for member in members:
                            try:
                                cmd = member.cmdline()
                                role = ('qemu' if 'qemu-system-' in cmd[0] else
                                        'worker' if any(s.endswith('/worker.py') for s in cmd) else 'frontend')
                                memory = member.memory_full_info()
                                values = {k: getattr(memory, k) for k in totals}
                                status = Path(f'/proc/{member.pid}/status').read_text()
                                values['kernel_peak_rss'] = int(next(s.split()[1] for s in status.splitlines() if s.startswith('VmHWM:'))) * 1024
                                values['kernel_peak_vms'] = int(next(s.split()[1] for s in status.splitlines() if s.startswith('VmPeak:'))) * 1024
                                row = roles.setdefault(role, dict(samples=0, **dict.fromkeys(values, 0)))
                                row['samples'] += 1
                                for key, value in values.items():
                                    row[key] = max(row[key], value)
                                for key in totals:
                                    totals[key] += values[key]
                            except (psutil.Error, OSError, IndexError, StopIteration):
                                continue
                        for key, value in totals.items():
                            aggregate[key] = max(aggregate[key], value)
                        time.sleep(.0005)
                    if process.wait():
                        raise RuntimeError(f'{mode} failed')
                if 'qemu' not in roles or mode in 'CDE' and 'worker' not in roles:
                    raise RuntimeError('short process missed by sampler; repeat the diagnostic')
                print(json.dumps(dict(repeat=repeat, mode=mode, diagnostic=True, roles=roles,
                                      simultaneous_sampled_peak=aggregate,
                                      caveat='sampled lower bounds; kernel high water marks read before process exit')),
                      file=out, flush=True)
                print(repeat, mode, flush=True)


if __name__ == '__main__':
    main()
