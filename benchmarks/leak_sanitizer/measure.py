"""Counterbalanced A–E measurements with one fixed vCPU core and a disclosed worker core."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import re
import resource
import subprocess
import time


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=lambda value: Path(value).resolve())
    parser.add_argument('--blocks', type=int, default=10)
    parser.add_argument('--vcpu-core', type=int, default=3)
    parser.add_argument('--worker-core', type=int, default=4)
    parser.add_argument('--placement', choices=['left', 'right'], default='left')
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    root = Path.cwd()
    modes = ['A', 'B', 'C', 'D', 'E']
    configs = {}
    for mode in modes:
        source = Path('configs/heap_sanitizer/baseline.toml') if mode == 'A' else Path(f'configs/heap_sanitizer/{args.placement}.toml')
        config = source.read_text().replace('backend = "ram"', 'backend = "ram"\nshare = false')
        if mode in ('C', 'D', 'E'):
            config += ('\n[CPU.cpu0.plugins.leak_sanitizer]\nenabled = true\n'
                       f'analysis_mode = "{dict(C="capture_only", D="sync", E="async")[mode]}"\n'
                       'root_profile = "freertos_queue_v1"\nsnapshot_bytes = 1048576\n'
                       f'scan_bytes = 4194304\nworker_cpu = {args.worker_core}\n')
        configs[mode] = config
    metadata = dict(schema='fastdyn.leak-performance/1', blocks=args.blocks, seed=174,
        placement=args.placement, vcpu_core=args.vcpu_core, worker_core=args.worker_core,
        host=platform.platform(), cpu=next(line.split(':', 1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines() if line.startswith('model name')),
        fastdyn_revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        qemu_revision=subprocess.check_output(['git', '-C', 'third_party/common/qemu', 'rev-parse', 'HEAD'], text=True).strip(),
        firmware_sha256=digest('tests/binaries/heap_sanitizer/queue_workload.elf'),
        qemu_sha256=digest('third_party/common/qemu/build/qemu-system-arm'),
        plugin_sha256=digest('build/libfastdyn.so'),
        source_sha256={str(p): digest(p) for p in [*Path('virtuals/leak_sanitizer').rglob('*.py'),
            *Path('virtuals/leak_sanitizer').rglob('*.c'), Path('virtuals/heap_sanitizer/runtime/heap_sanitizer.c'),
            Path('third_party/common/qemu/plugins/api-system.c'),
            Path('virtuals/heap_sanitizer/host/preprocessor.py'),
            Path('src/fastdyn/targets/qemu_target.py'), Path('src/fastdyn/virtual_preprocessing.py'),
            Path(__file__)]},
        compiler=subprocess.check_output(['arm-none-eabi-gcc', '--version'], text=True).splitlines()[0],
        worker_resources='C/D/E: one persistent Python worker, two slots; final drain included',
        cold='new cache per run', warm='same mode-specific cache reused after its first run',
        interpretation='64 queue operations and 2 boundaries per process; A uses original allocator; B-E have identical guarded layout')
    rng = random.Random(metadata['seed'])
    with (args.output / 'samples.jsonl').open('x') as stream:
        print(json.dumps(metadata), file=stream, flush=True)
        for phase in ('cold', 'warm'):
            for block in range(args.blocks):
                order = modes[:]
                rng.shuffle(order)
                for mode in order:
                    work = args.output / f'{phase}-{block}-{mode}'
                    cache = args.output / f'{phase}-{block if phase == "cold" else "shared"}-{mode}.sc'
                    config = configs[mode].replace('[Machine]', f'[Machine]\nsupercache = "{cache}"\nsupercache_flat = true')
                    cfg = args.output / f'{mode}.toml'
                    cfg.write_text(config)
                    before, start = child_cpu(), time.perf_counter_ns()
                    proc = subprocess.run(['taskset', '-c', str(args.vcpu_core), 'fastdyn', '-q', 'run',
                        '-c', str(cfg), '-o', str(work)], cwd=root, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, timeout=40)
                    wall, cpu = time.perf_counter_ns() - start, child_cpu() - before
                    (args.output / f'{work.name}.log').write_text(proc.stdout)
                    proc.check_returncode()
                    if mode == 'A':
                        match = re.search(r'\[BENCH\]\[queue_workload\] elapsed_ns=(\d+).*work_units=2', proc.stdout)
                        if not match:
                            raise RuntimeError(proc.stdout)
                        heap = dict(guest_interval_ns=int(match[1]), allocator='original',
                                    allocations_expected=70, frees_expected=64)
                    else:
                        heap = json.loads((work / 'run-artifacts/heap_sanitizer/result.json').read_text())
                        if (heap['status'], heap['allocations'], heap['frees']) != ('completed', 70, 64):
                            raise RuntimeError(heap)
                    leak = {}
                    pauses = []
                    if mode in ('C', 'D', 'E'):
                        path = work / 'run-artifacts/leak_sanitizer'
                        leak = json.loads((path / 'manifest.json').read_text())
                        if leak['worker']['captured'] != 2 or leak['capture']['failed']:
                            raise RuntimeError(leak)
                        if mode != 'C' and (leak['status'] != 'completed' or leak['worker']['unique_candidate_objects']):
                            raise RuntimeError(leak)
                        pauses = [int(line.split()[1]) for line in (path / 'pauses.txt').read_text().splitlines()]
                        results = [json.loads(line) for line in (path / 'results.jsonl').read_text().splitlines()]
                        leak = dict(capture=leak['capture'], worker=leak['worker'],
                                    status=leak['status'], final_join_ns=leak['final_join_ns'],
                                    allocation_history=[{k: r.get(k) for k in ('checkpoint', 'live_objects', 'requested_live_bytes')} for r in results])
                    timing = [json.loads(line) for line in (work / 'fastdyn_timing.jsonl').read_text().splitlines()]
                    qemu_wall = next(t['duration_s'] for t in timing if t.get('event') == 'phase_end' and t.get('phase') == 'machine0.qemu_execution')
                    sample = dict(phase=phase, block=block, mode=mode, placement=args.placement,
                                  configuration_sha256=digest(cfg),
                                  warm_cache=phase == 'warm' and block > 0, wall_ns=wall,
                                  child_cpu_seconds=cpu, operations=64, checkpoints=2,
                                  operations_per_second=64e9/wall, qemu_process_wall_seconds=qemu_wall,
                                  cache_bytes=cache.stat().st_size, heap=heap, leak=leak, pause_ns=pauses)
                    print(json.dumps(sample), file=stream, flush=True)
                    print(phase, block, mode, round(wall/1e6, 2), 'ms', flush=True)


if __name__ == '__main__':
    main()
