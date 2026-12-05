"""Compare three QEMU builds on the same native FreeRTOS board and marker PCs."""
import argparse
from collections import Counter, defaultdict
import csv
import os
from pathlib import Path
import random
import resource
import statistics
import subprocess
import tempfile
import time

from stages import dump, host_sample, read, stable_hash, WORKLOADS
from stage_tables import percentiles, spreadsheet
from result_schema import schema
from stock import symbols
from freertos_stock import verify_hardware
import stock_window


ENGINES = ('ubuntu', 'upstream', 'fork')
CONTRASTS = (('ubuntu', 'upstream'), ('upstream', 'fork'), ('ubuntu', 'fork'))


def statistics_rows(observations, blocks):
    rows = []
    for workload in ('all', *WORKLOADS):
        for case in (('all',) if workload == 'all' else ('all', 1, 2, 3)):
            totals = defaultdict(Counter)
            for row in observations:
                if workload != 'all' and row['workload'] != workload:
                    continue
                if case != 'all' and row['input'] != case:
                    continue
                totals[row['block']][row['engine']] += row['guest_ns']
            for baseline, candidate in CONTRASTS:
                pairs = [(totals[b][baseline], totals[b][candidate]) for b in range(blocks)]
                center, lo, hi = percentiles(pairs)
                paired = [100 * (base / trial - 1) for base, trial in pairs]
                rows.append(dict(workload=workload, input=case, baseline=baseline,
                                 candidate=candidate, blocks=blocks, throughput_change_pct=center,
                                 ci95_lo_pct=lo, ci95_hi_pct=hi,
                                 median_block_change_pct=statistics.median(paired),
                                 block_change_sd_pp=statistics.stdev(paired),
                                 baseline_ms_per_block=statistics.mean(v[0] for v in pairs)/1e6,
                                 candidate_ms_per_block=statistics.mean(v[1] for v in pairs)/1e6))
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, required=True, help='original five-workload launch root with final inputs')
    p.add_argument('--oracle', required=True, type=Path)
    p.add_argument('--out', required=True, type=Path)
    for engine in ENGINES:
        p.add_argument('--' + engine, required=True, type=Path)
        p.add_argument('--' + engine + '-observer', required=True, type=Path)
    p.add_argument('--cpu', type=int, required=True)
    p.add_argument('--blocks', type=int, default=6)
    args = p.parse_args()
    if args.blocks < 6 or args.blocks % 6:
        p.error('use a positive multiple of six for two complete counterbalanced rotations')
    args.out.mkdir(parents=True, exist_ok=False)
    os.sched_setaffinity(0, {args.cpu})
    env = {k:v for k,v in os.environ.items() if not k.startswith(('FASTDYN_', 'QEMU_'))}
    binaries = {name:getattr(args, name).resolve(strict=True) for name in ENGINES}
    observers = {name:getattr(args, name + '_observer').resolve(strict=True) for name in ENGINES}
    oracle = read(args.oracle)
    if stable_hash(binaries['ubuntu']) != oracle['qemu_sha256'] or not oracle['matches_fastdyn']:
        raise ValueError('independent stock output oracle mismatch')
    guests, markers, cases = {}, {}, {}
    for name in WORKLOADS:
        launch = read(args.root/name/'launch/launch.json')['argv']
        elf = Path(launch[launch.index('-kernel')+1]).resolve(strict=True)
        guest_ref = oracle['workloads'][name]
        if stable_hash(elf) != guest_ref['firmware_sha256']:
            raise ValueError(f'{name}: guest ELF differs from independent stock oracle')
        guests[name] = elf
        syms = symbols(elf)
        done = syms['vComputeDone']
        markers[name] = dict(start=syms['vComputeWindowStart'], end=done+2,
                             done=done, result=syms[schema(name)[0]])
        for case in (1, 2, 3):
            inp = args.root/f'inputs/final/{name}/final-{case}.bin'
            ref = guest_ref['inputs'][str(case)]
            if stable_hash(inp) != ref['sha256']:
                raise ValueError(f'{name}/{case}: final input hash mismatch')
            cases[name, case] = inp, ref['words']
    hardware = {}
    engines = {}
    for name, qemu in binaries.items():
        argv = stock_window.args(qemu, guests['compute'], cases['compute',1][0])
        hardware[name] = verify_hardware(argv, env)
        version = subprocess.check_output([qemu,'--version'], text=True).splitlines()[0]
        engines[name] = dict(qemu=str(qemu), sha256=stable_hash(qemu), version=version,
                             observer=str(observers[name]), observer_sha256=stable_hash(observers[name]))
    meta = dict(cpu=args.cpu, blocks=args.blocks, seed=74625, board='mps2-an385', cpu_model='cortex-m3',
                guest_debug=False, instruction_counting=False, supercache=False, fastdyn_plugin=False,
                marker='vComputeWindowStart to vComputeDone+2, host CLOCK_MONOTONIC, QMP validation after end',
                engines=engines, hardware=hardware, host=list(os.uname()), oracle_sha256=stable_hash(args.oracle),
                workloads={n: {'elf':str(e), 'elf_sha256':stable_hash(e), 'markers':markers[n]} for n,e in guests.items()},
                inputs={f'{name}/{case}':stable_hash(v[0]) for (name,case),v in cases.items()})
    dump(args.out/'manifest.json', meta)
    rng = random.Random(meta['seed'])
    rotations = {k:rng.sample(ENGINES,len(ENGINES)) for k in cases}
    samples = []
    host = [host_sample(args.cpu)]
    with tempfile.TemporaryDirectory(prefix='mps2-control-') as tmp, (args.out/'samples.csv').open('x') as stream:
        fields = ['block','workload','input','position','engine','guest_ns','process_wall_ns',
                  'child_cpu_ns','nivcsw','major_page_faults']
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator='\n')
        writer.writeheader()
        for block in range(args.blocks):
            keys = list(cases)
            rng.shuffle(keys)
            for name, case in keys:
                perm = rotations[name, case]
                if (block // len(ENGINES)) % 2:
                    perm = perm[::-1]
                index = block % len(ENGINES)
                inp, expected = cases[name, case]
                for pos, engine in enumerate(perm[index:]+perm[:index]):
                    before = resource.getrusage(resource.RUSAGE_CHILDREN)
                    start = time.monotonic_ns()
                    ns = stock_window.measure(binaries[engine],observers[engine],guests[name],inp,
                                              markers[name],expected,name,Path(tmp),env)
                    wall = time.monotonic_ns()-start
                    after = resource.getrusage(resource.RUSAGE_CHILDREN)
                    child_cpu = after.ru_utime-before.ru_utime+after.ru_stime-before.ru_stime
                    row = dict(block=block, workload=name, input=case, position=pos, engine=engine,
                               guest_ns=ns, process_wall_ns=wall, child_cpu_ns=round(1e9*child_cpu),
                               nivcsw=after.ru_nivcsw-before.ru_nivcsw,
                               major_page_faults=after.ru_majflt-before.ru_majflt)
                    writer.writerow(row)
                    samples.append(row)
                stream.flush()
            host.append(host_sample(args.cpu))
            dump(args.out/'host-samples.json', host)
            print(f'finished matched block {block+1}/{args.blocks}', flush=True)
    expected_samples = {(b,n,i,a) for b in range(args.blocks) for n,i in cases for a in ENGINES}
    identities = {(r['block'],r['workload'],r['input'],r['engine']) for r in samples}
    positions = Counter((r['workload'],r['input'],r['engine'],r['position']) for r in samples)
    if (identities != expected_samples or len(samples) != len(expected_samples)
            or set(positions.values()) != {args.blocks//len(ENGINES)}):
        raise ValueError('incomplete or unbalanced control measurements')
    spreadsheet(args.out/'percentages.csv', statistics_rows(samples,args.blocks))


if __name__ == '__main__':
    main()
