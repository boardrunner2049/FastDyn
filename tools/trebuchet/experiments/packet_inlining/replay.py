#!/usr/bin/env python3
"""Paired full-O4 replay of the semihosting FreeRTOS Packet fixture on Linux."""
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import random
import re
import statistics
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'lib'))
from freertos_board import CPU, INPUT_ADDRESS, MACHINE


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n')


def sibling_ticks(names):
    totals = [0, 0]
    for line in Path('/proc/stat').read_text().splitlines():
        fields = line.split()
        if fields[0] in names:
            ticks = list(map(int, fields[1:9]))
            total = sum(ticks)
            totals[0] += total
            totals[1] += total - ticks[3] - ticks[4]
    return totals


def orders(arms, blocks, rng):
    """Randomly relabeled Williams rows balance both order and position."""
    n = len(arms)
    base = [0] + [(i + 1) // 2 if i % 2 else n - i // 2 for i in range(1, n)]
    remaining = []
    for _ in range(blocks):
        if not remaining:
            labels = list(arms)
            rng.shuffle(labels)
            remaining = [tuple(labels[(i + j) % n] for i in base) for j in range(n)]
            if n % 2:
                remaining += [tuple(reversed(row)) for row in remaining]
            rng.shuffle(remaining)
        yield remaining.pop()


def run(argv, cwd, env, expected=None):
    cmd = ['timeout', '--kill-after=2s', '90s', 'setarch', 'x86_64', '-R', *argv]
    markers, words, log = {}, [], []
    with subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as proc:
        for raw in proc.stdout:
            now = time.monotonic_ns()
            line = raw.decode(errors='replace').strip()
            log.append(line)
            if line in ('START', 'DONE'):
                if line in markers:
                    raise ValueError(f'duplicate {line}')
                markers[line] = now
            if re.fullmatch('[0-9a-f]{128}', line):
                words.append(line)
        rc = proc.wait()
    if rc or list(markers) != ['START', 'DONE'] or len(words) != 1:
        raise ValueError(f'incomplete Packet replay (exit {rc})\n' + '\n'.join(log[-10:]))
    if expected and words[0] != expected:
        raise ValueError(f'Packet output differs from stock: {words[0]} != {expected}')
    return markers['DONE'] - markers['START'], words[0]


def summary(rows, baseline):
    blocks = sorted({r['block'] for r in rows})
    inputs = sorted({r['input'] for r in rows})
    arms = sorted({r['arm'] for r in rows})
    times = {(r['block'], r['input'], r['arm']): r['guest_ns'] for r in rows}
    rng = random.Random(86493)
    samples = [rng.choices(blocks, k=len(blocks)) for _ in range(20000)]
    result = []
    for group in [inputs] + ([[name] for name in inputs] if len(inputs) > 1 else []):
        totals = {(b, a): sum(times[b, name, a] for name in group) for b in blocks for a in arms}
        for arm in arms:
            ratios = [totals[b, baseline] / totals[b, arm] for b in blocks]
            boot = [statistics.median(ratios[b] for b in sample) for sample in samples]
            cuts = statistics.quantiles(boot, n=40, method='inclusive')
            result.append(dict(inputs=group, arm=arm, baseline=baseline,
                               median_ms=statistics.median(totals[b, arm] for b in blocks) / 1e6,
                               paired_ratio=statistics.median(ratios), bootstrap95=[cuts[0], cuts[-1]]))
    return result


@dataclass
class PacketLaunch:
    path: Path
    cwd: Path
    argv: list
    loader: int
    firmware: Path
    env: dict

    def machine_args(self):
        args = self.argv.copy()
        args[args.index('-kernel') + 1] = '<firmware>'
        args[self.loader] = '<input>'
        return args[1:]


def read_launch(path, active):
    launch = json.loads(path.read_bytes())
    if launch.get('schema') != 'fastdyn.compiled-launch/1' or not launch.get('disable_aslr'):
        raise ValueError('a fixed-address compiled launch is required')
    cwd = Path(launch['cwd'])
    argv = list(launch['argv'])
    firmware = (cwd / argv[argv.index('-kernel') + 1]).resolve(strict=True)
    accel = argv.index('-accel') + 1
    loaders = [i + 1 for i, flag in enumerate(argv[:-1]) if flag == '-device'
               and argv[i + 1].startswith('loader,file=') and f'addr={INPUT_ADDRESS:#x}' in argv[i + 1]]
    if len(loaders) != 1 or ',supercache=' not in argv[accel] or '-semihosting' not in argv:
        raise ValueError('expected the semihosting Packet launch with one input loader and a SuperCache')
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('QEMU_SC') and k != 'QEMU_TCG_HELPER_SPECIALIZE_STATS'}
    env.update(launch.get('env_set', {}))
    if 'QEMU_TCG_HELPER_SPECIALIZE_STATS' in env or any(
            k.startswith('QEMU_SC') and ('STATS' in k or 'PROFILE' in k) for k in env):
        raise ValueError('remove profiling and diagnostic counters from the timed launch')
    argv[accel] = re.sub(r'(?<=,supercache=)[^,]+', lambda _: str(active), argv[accel])
    return PacketLaunch(path, cwd, argv, loaders[0], firmware, dict(env, QEMU_SC_SEALED='1', QEMU_SC_TRUSTED='1'))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--launch', required=True, type=Path, help='compiled launch for the Packet capture')
    p.add_argument('--arm-launch', action='append', default=[], metavar='NAME=LAUNCH',
                   help='override the default launch for an arm bound to another executable')
    p.add_argument('--stock-qemu', required=True, type=Path, help='stock qemu-system-arm executable')
    p.add_argument('--input', action='append', type=Path, required=True)
    p.add_argument('--arm', action='append', required=True, metavar='NAME=CACHE', help='first arm is the baseline')
    p.add_argument('--ordinary-warm', metavar='NAME',
                   help='replay this separately trained ordinary cache with default FastDyn settings')
    p.add_argument('--cpu', required=True, type=int)
    p.add_argument('--blocks', type=int, default=12)
    p.add_argument('--seed', type=int, default=20261212)
    p.add_argument('--out', required=True, type=Path)
    args = p.parse_args()
    arms = {}
    for spec in args.arm:
        name, sep, path = spec.partition('=')
        if not sep or not re.fullmatch(r'[A-Za-z0-9_.-]+', name) or name in arms:
            p.error(f'invalid or repeated arm name in {spec!r}')
        arms[name] = Path(path).resolve(strict=True)
    inputs = [path.resolve(strict=True) for path in args.input]
    if args.ordinary_warm is not None and args.ordinary_warm not in arms:
        p.error('--ordinary-warm must name a supplied arm')
    if len(set(inputs)) != len(inputs) or len(arms) < 2 or args.blocks < 2:
        p.error('supply distinct inputs, at least two arms and at least two paired blocks')
    os.sched_setaffinity(0, {args.cpu})
    mask_path = Path(f'/sys/devices/system/cpu/cpu{args.cpu}/topology/thread_siblings')
    mask = int(mask_path.read_text().strip().replace(',', ''), 16) & ~(1 << args.cpu)
    siblings = {f'cpu{i}' for i in range(mask.bit_length()) if mask & (1 << i)}
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    active = out / 'active.sc'
    default = read_launch(args.launch, active)
    launches = {arm: default for arm in arms}
    overrides = set()
    for spec in args.arm_launch:
        name, sep, value = spec.partition('=')
        if not sep or name not in arms or name in overrides:
            p.error(f'unknown or repeated arm in launch override {spec!r}')
        overrides.add(name)
        launch = read_launch(Path(value), active)
        if (launch.machine_args() != default.machine_args() or launch.env != default.env
                or digest(launch.firmware) != digest(default.firmware)):
            p.error(f'{name} launch differs in firmware bytes, machine settings or environment')
        launches[name] = launch
    if args.ordinary_warm is not None:
        # A cache comparison isolates the optimizer on a single emulator build.
        runtimes = {digest((launch.cwd / launch.argv[0]).resolve()) for launch in launches.values()}
        if len(runtimes) != 1:
            p.error('--ordinary-warm requires the same QEMU executable on all arms')
    def identity(launch):
        return dict(launch_sha256=digest(launch.path), runtime_sha256=digest((launch.cwd / launch.argv[0]).resolve()))
    design = dict(cpu=args.cpu, sibling_cpus=sorted(siblings), seed=args.seed, blocks=args.blocks,
                  **identity(default), firmware_sha256=digest(default.firmware), stock_sha256=digest(args.stock_qemu),
                  inputs={str(i): digest(i) for i in inputs},
                  arms={arm: dict(cache=str(cache), sha256=digest(cache), launch=str(launches[arm].path),
                                  **identity(launches[arm])) for arm, cache in arms.items()})
    design['ordinary_warm'] = args.ordinary_warm
    save(out / 'design.json', design)
    refs = {}
    for path in inputs:
        loader = f'loader,file={path},addr={INPUT_ADDRESS:#x},force-raw=on'
        stock = [str(args.stock_qemu.resolve()), '-M', MACHINE, '-cpu', CPU, '-kernel', str(default.firmware),
                 '-nographic', '-monitor', 'none', '-serial', 'none', '-semihosting',
                 '-accel', 'tcg,thread=single,tb-size=32', '-device', loader]
        _, refs[path] = run(stock, default.cwd, {k: v for k, v in default.env.items() if not k.startswith('QEMU_SC')})
        words = [int(refs[path][i:i+8], 16) for i in range(0, 128, 8)]
        if not words[1] or words[1] != words[2] or words[3] != 0:
            raise ValueError(f'stock Packet work counters failed for {path}')
    save(out / 'oracle.json', {str(k): v for k, v in refs.items()})

    def trial(arm, path, stats=None):
        subprocess.run(['cp', '--reflink=auto', '--sparse=always', arms[arm], active], check=True)
        active.chmod(0o600)
        launch = launches[arm]
        argv = launch.argv.copy()
        argv[launch.loader] = f'loader,file={path},addr={INPUT_ADDRESS:#x},force-raw=on'
        ordinary = arm == args.ordinary_warm
        run_env = launch.env.copy()
        if ordinary:
            for key in ('QEMU_SC_SEALED', 'QEMU_SC_TRUSTED', 'QEMU_SC_IMMUTABLE_FIRMWARE'):
                run_env.pop(key, None)
            run_env['QEMU_TCG_HELPER_SPECIALIZE'] = 'off'
        elif args.ordinary_warm is not None:
            run_env['QEMU_SC_IMMUTABLE_FIRMWARE'] = '1'
        if stats is not None:
            run_env['QEMU_SC_RESTORE_STATS' if ordinary else 'QEMU_SC_V7_STATS'] = str(stats)
        start = time.monotonic_ns()
        ticks0, busy0 = sibling_ticks(siblings)
        elapsed, _ = run(argv, launch.cwd, run_env, refs[path])
        ticks1, busy1 = sibling_ticks(siblings)
        if stats is not None:
            counters = json.loads(stats.read_bytes())
            if ordinary:
                if counters['records_validated'] <= 0:
                    raise ValueError(f'ordinary warm cache failed to restore: {stats}')
            elif not (counters['loaded'] and counters['sc6_composed'] and counters['user_trusted_input']
                      and counters['regions_loaded'] > 0 and counters['region_entries'] > 0):
                raise ValueError(f'full-O4 activation failed: {stats}')
        return dict(guest_ns=elapsed, process_start_monotonic_ns=start,
                    process_end_monotonic_ns=time.monotonic_ns(),
                    process_sibling_busy_fraction=(busy1-busy0)/(ticks1-ticks0) if ticks1 > ticks0 else None)

    for arm in arms:
        for i, path in enumerate(inputs):
            kind = 'restore' if arm == args.ordinary_warm else 'v7'
            trial(arm, path, out / f'{arm}-{i}.{kind}.json')
    rng = random.Random(args.seed)
    rows = []
    for block, arm_order in enumerate(orders(arms, args.blocks, rng)):
        cases = inputs.copy()
        rng.shuffle(cases)
        for path in cases:
            for arm in arm_order:
                rows.append(dict(block=block, input=str(path), arm=arm, **trial(arm, path)))
        save(out / 'samples.json', rows)
    report = summary(rows, next(iter(arms)))
    save(out / 'summary.json', report)
    for row in report:
        print(row)


if __name__ == '__main__':
    main()
