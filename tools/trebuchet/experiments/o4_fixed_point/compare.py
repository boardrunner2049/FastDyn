#!/usr/bin/env python3
"""Paired FreeRTOS pipeline replay using bound compiled launches and fixed work.

Setup and cache copies are outside the guest window; process wall time is also
reported. Every input first runs on the original warm capture as an output
oracle. Qualification counters are disabled for all timing repetitions.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import resource
import statistics
import struct
import sys
import subprocess
import time

from scopt.formats.sc_records import ScHeader, sha256_sparse

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'lib'))
from result_schema import WORKLOADS, schema


def read(path: Path) -> dict:
    return json.loads(path.read_text())


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def estimate(values: list[float]) -> dict:
    """Deterministic paired-block bootstrap; exploratory, not a promotion test."""
    rng = random.Random(20261204)
    boot = sorted(statistics.mean(rng.choices(values, k=len(values))) for _ in range(10000))
    return {'throughput_change_pct': 100 * math.expm1(statistics.mean(values)),
            'paired_bootstrap_95_pct': [100 * math.expm1(boot[i]) for i in (249, 9749)],
            'block_log_ratios': values}


def cache_header(path):
    with path.open('rb') as stream:
        return ScHeader.from_bytes(stream.read(ScHeader.SIZE))


def fixed_work_summary(rows, baseline, candidate, blocks):
    """Speedup for the sum of all selected work within each paired block."""
    pairs = []
    for block in range(blocks):
        block_rows = [row for row in rows if row['block'] == block]
        pair = [sum(row['guest_ns'] for row in block_rows if row['arm'] == arm)
                for arm in (baseline, candidate)]
        pairs.append(pair)

    def speedup(sample):
        return sum(base for base, _ in sample) / sum(opt for _, opt in sample)

    rng = random.Random(20261205)
    boot = sorted(speedup(rng.choices(pairs, k=blocks)) for _ in range(10000))
    return {'speedup': speedup(pairs), 'paired_block_bootstrap_95': [boot[249], boot[9749]],
            'blocks': blocks, 'block_totals_ns': pairs, 'baseline': baseline, 'candidate': candidate}


def check_output(workload, path, lines):
    layout = schema(workload)[2]
    pairs = [line.partition(':') for line in lines]
    if [r for r, _, _ in pairs] != [f'Reg {i % 4}' for i in range(len(layout))]:
        raise ValueError('incorrect number or order of reported guest registers')
    words = [int(word, 16) for _, _, word in pairs]
    if workload == 'compute':
        predicted = read(path.parent / 'MANIFEST.json')['inputs'][path.stem]
        if digest(path) != predicted['sha256']:
            raise ValueError('Compute input disagrees with its manifest')
        for i, fields in enumerate(layout):
            if fields and len(fields) == 1 and fields[0] in predicted['model_rx']:
                if words[i] != predicted['model_rx'][fields[0]]:
                    raise ValueError(f'{fields[0]} differs from the input generator model')
        if words[2] != words[1] or words[3] != 0:
            raise ValueError('Compute did not process the expected frames successfully')
    else:
        magic, _, frames = struct.unpack('<III', path.read_bytes())
        scale = {'fwbench': 1, 'kernbench': 3, 'libbench': 30, 'algobench': 12}[workload]
        if magic != 0x52504254 or words[1:] != [frames * scale, 0, 0]:
            raise ValueError(f'{workload} did not complete its configured fixed work')


def equal_weight_speedup(summaries):
    """Equal-workload geometric mean. Bootstrap whole suite blocks together."""
    pairs = [s['block_totals_ns'] for s in summaries.values()]
    def statistic(indices):
        ratios = [sum(p[i][0] for i in indices) / sum(p[i][1] for i in indices)
                  for p in pairs]
        return statistics.geometric_mean(ratios)
    ids = list(range(len(pairs[0])))
    rng = random.Random(20261205)
    boots = sorted(statistic(rng.choices(ids, k=len(ids))) for _ in range(10000))
    return {'speedup': statistic(ids), 'paired_block_bootstrap_95': [boots[249], boots[9749]]}


def cpu_description(cpu):
    sysfs = Path(f'/sys/devices/system/cpu/cpu{cpu}')
    fields = {'smt_siblings': 'topology/thread_siblings_list',
              'scaling_driver': 'cpufreq/scaling_driver',
              'scaling_governor': 'cpufreq/scaling_governor'}
    return {key: (sysfs / rel).read_text().strip() for key, rel in fields.items()
            if (sysfs / rel).is_file()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--workload', action='append', choices=tuple(WORKLOADS), required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cpu', type=int, required=True)
    parser.add_argument('--blocks', type=int, default=12)
    parser.add_argument('--baseline', default='baseline', help='baseline receipt name or capture')
    parser.add_argument('--input-split', choices=('train', 'heldout', 'final'), default='final')
    parser.add_argument('--candidate', default='candidate', help='candidate receipt name')
    parser.add_argument('--candidate-map', type=Path, help='locked JSON object mapping each workload to an optimized arm')
    parser.add_argument('--runtime-mode', choices=('sealed', 'ordinary'), default='sealed')
    parser.add_argument('--qualification-only', action='store_true',
                        help='check outputs and cache activation without timed repetitions')
    args = parser.parse_args()
    if args.baseline == args.candidate or args.candidate == 'capture':
        parser.error('choose a distinct optimized candidate; capture may be used as the baseline')
    if len(set(args.workload)) != len(args.workload):
        parser.error('workloads must be unique')

    selection = read(args.candidate_map) if args.candidate_map else {n: args.candidate for n in args.workload}
    if (not isinstance(selection, dict) or set(selection) != set(args.workload)
            or any(not isinstance(arm, str) or not arm or Path(arm).name != arm
                   or arm in ('.', '..', 'capture', args.baseline) for arm in selection.values())):
        parser.error('the candidate selection must name a distinct optimized arm for every workload')

    def input_file(name, case):
        return args.root / 'inputs' / args.input_split / name / f'{args.input_split}-{case}.bin'
    if args.blocks < 4 or args.blocks % 2:
        parser.error('use an even number of at least four paired blocks')
    args.out.mkdir(parents=True, exist_ok=False)
    os.sched_setaffinity(0, {args.cpu})
    scratch = args.out / 'scratch'; scratch.mkdir()
    env_base = {k: v for k, v in os.environ.items()
                if not k.startswith(('QEMU_SC', 'QEMU_TCG_', 'QEMU_TB_'))}
    qualified, manifests, specs, expected = [], {}, {}, {}
    for name in args.workload:
        w = args.root / name
        inputs = [input_file(name, case) for case in range(1, 4)]
        if set(inputs[0].parent.glob('*.bin')) != set(inputs):
            raise ValueError(f'{name}: expected the complete three-input {args.input_split} split')
        launch = read(w / 'launch/launch.json')
        if launch.get('schema') != 'fastdyn.compiled-launch/1' or not launch['disable_aslr']:
            raise ValueError('expected fixed-address compiled launch')
        snapshot_id = read(w / 'profile/merged.profile.json')['snapshot_id'].removeprefix('sha256:')
        snapshot = w / 'store/snapshots' / snapshot_id
        artifacts = {'capture': snapshot / 'cache.sc'}
        receipts = {}
        for arm in (args.baseline, args.candidate):
            if arm == 'capture':
                continue
            actual_arm = selection[name] if arm == args.candidate else arm
            receipt = read(w / (actual_arm + '.json'))
            if receipt.get('status') != 'published':
                raise ValueError(f'{name}/{arm} was not published')
            artifacts[arm] = Path(receipt['artifact_dir']) / 'cache.sc'
            receipts[arm] = receipt
        has_regions = {k: read(v.parent / 'compile-receipt.json')['firmware_regions'] > 0
                       for k, v in artifacts.items() if k != 'capture'}
        specs[name] = (launch, artifacts, has_regions)
        firmware = Path(launch['argv'][launch['argv'].index('-kernel') + 1])
        manifests[name] = {'candidate_arm': selection[name], 'firmware_sha256': digest(firmware),
                           'qemu_sha256': digest(Path(launch['argv'][0])),
                           'launch_sha256': digest(w / 'launch/launch.json'),
                           'snapshot': snapshot.name,
                           'artifacts': {k: str(v) for k, v in artifacts.items()},
                           'cache_sha256': {k: sha256_sparse(v) for k, v in artifacts.items()},
                           'artifact_ids': {k: v['artifact_id'] for k, v in receipts.items()},
                           'memory_contracts': {k: read(v.parent / 'memory-specialization.json')
                                for k, v in artifacts.items()
                                if (v.parent / 'memory-specialization.json').is_file()},
                           'inputs': {str(i): digest(input_file(name, i))
                                      for i in range(1, 4)}}

    def trial(name: str, case: int, arm: str, tag: str, diagnostic: bool = False) -> dict:
        launch, artifacts, has_regions = specs[name]
        cache = scratch / 'active.sc'
        subprocess.run(['cp', '--reflink=auto', '--sparse=always', str(artifacts[arm]), str(cache)], check=True)
        argv = list(launch['argv'])
        for i, flag in enumerate(argv[:-1]):
            if flag == '-accel':
                argv[i+1] = re.sub(r'supercache=[^,]+', f'supercache={cache}', argv[i+1])
            elif flag == '-qmp':
                argv[i+1] = f'unix:{scratch}/qmp.sock,server,nowait'
            elif flag == '-object' and 'memory-backend-file' in argv[i+1]:
                bank = 'input' if 'id=input,' in argv[i+1] else 'ram0'
                target = scratch / f'{bank}.ram'
                with target.open('wb') as stream:
                    if bank == 'input':
                        stream.write(input_file(name, case).read_bytes())
                    stream.truncate((1 if bank == 'input' else 8) << 20)
                argv[i+1] = re.sub(r'mem-path=[^,]+', f'mem-path={target}', argv[i+1])
        (scratch / 'qmp.sock').unlink(missing_ok=True)
        stats = scratch / 'stats.json'; stats.unlink(missing_ok=True)
        restore = scratch / 'restore.json'; restore.unlink(missing_ok=True)
        env = dict(env_base, **launch['env_set'])
        env.update(FASTDYN_WORK_DIR=str(scratch), FASTDYN_TIMING_FILE=str(scratch / 'timing.jsonl'),
                   QEMU_SC_SEALED='1', QEMU_SC_TRUSTED='1', QEMU_SC_IMMUTABLE_FIRMWARE='1',
                   QEMU_TCG_HELPER_SPECIALIZE='off')
        if args.runtime_mode == 'ordinary':
            env.pop('QEMU_SC_SEALED', None)
        if diagnostic:
            env['QEMU_SC_RESTORE_STATS'] = str(restore)
        if diagnostic:
            header = cache_header(artifacts[arm])
            if arm != 'capture':
                if header.version not in (6, 7):
                    raise ValueError(f'{tag}: unexpected optimized cache version {header.version}')
                # A v7 container can carry only a v6 chaining extension when
                # the producer needs to attest the memory contract.
                env['QEMU_SC_V7_STATS' if has_regions[arm] else 'QEMU_SC_V6_STATS'] = str(stats)
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        start = time.monotonic_ns()
        proc = subprocess.run(['setarch', 'x86_64', '-R', *argv], env=env, cwd=launch['cwd'],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        wall = time.monotonic_ns() - start
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        (args.out / f'{tag}.log').write_text(proc.stdout)
        words = re.findall(r'^Reg \d+:0x[0-9a-fA-F]+$', proc.stdout, re.M)
        times = re.findall(rf'^\[BENCH\]\[{re.escape(name)}\] elapsed_ns=(\d+)', proc.stdout, re.M)
        if proc.returncode or len(times) != 1 or 'FAILURE-' in proc.stdout:
            raise ValueError(f'{tag}: failed execution/output/window check; see log')
        key = (name, case)
        if arm == 'capture' and diagnostic:
            check_output(name, input_file(name, case), words)
            expected[key] = words
        elif words != expected[key]: raise ValueError(f'{tag}: result differs from original firmware replay')
        if diagnostic:
            restore_stats = read(restore)
            loaded_records = header.record_count
            restore_stats['initial_record_count'] = loaded_records
            restore_stats['appended_records'] = cache_header(cache).record_count - loaded_records
            if loaded_records <= 0 or restore_stats.get('records_validated', 0) < loaded_records:
                raise ValueError(f'{tag}: incomplete warm SuperCache restore')
            if arm == 'capture':
                qualified.append({'workload': name, 'input': case, 'arm': arm, 'restore_stats': restore_stats})
        if diagnostic and arm != 'capture':
            st = read(stats)
            if not has_regions[arm]:
                active = (st.get('loaded') and st.get('activations', 0) > 0 and st.get('n_slots', 0) > 0
                          and (st['n_links'] == 0 or st['links_armed'] > 0)
                          and not st.get('forbidden') and not st.get('invariant_violations'))
                if not active:
                    raise ValueError(f'{tag}: B3 specialization links did not activate')
            elif (not st.get('loaded') or st.get('mode') != 'trusted'
                    or st.get('sealed_runtime') != ('legacy' if args.runtime_mode == 'sealed' else 'off') or not st.get('immutable_firmware')
                    or st.get('trusted_region_activations', 0) <= 0):
                raise ValueError(f'{tag}: optimized artifact did not activate')
            qualified.append({'workload': name, 'input': case, 'arm': arm, 'stats': st,
                              'restore_stats': restore_stats})
        return {'guest_ns': int(times[0]), 'process_wall_ns': wall,
                'cpu_ns': round(1e9 * (after.ru_utime + after.ru_stime - usage.ru_utime - usage.ru_stime)),
                'major_faults': after.ru_majflt - usage.ru_majflt,
                'involuntary_switches': after.ru_nivcsw - usage.ru_nivcsw}

    for name in args.workload:
        for case in range(1, 4):
            for arm in dict.fromkeys(('capture', args.baseline, args.candidate)):
                trial(name, case, arm, f'qualify-{name}-{case}-{arm}', True)
    (args.out / 'outputs.json').write_text(json.dumps({
        name: {str(case): expected[(name, case)] for case in range(1, 4)}
        for name in args.workload}, indent=2) + '\n')
    (args.out / 'qualification.json').write_text(json.dumps(qualified, indent=2) + '\n')
    (args.out / 'manifest.json').write_text(json.dumps({'workloads': manifests, 'cpu': args.cpu,
        'baseline': args.baseline, 'candidate': args.candidate, 'candidate_arms': selection, 'runtime_mode': args.runtime_mode, 'blocks': args.blocks, 'seed': 20261204, 'host': os.uname()._asdict() if hasattr(os.uname(), '_asdict') else list(os.uname()),
        'cpu_configuration': cpu_description(args.cpu), 'input_split': args.input_split,
        'metric': 'fixed-work guest window; no per-task timing attribution'}, indent=2) + '\n')
    if args.qualification_only:
        print('qualification passed; no timed repetitions requested', flush=True)
        return
    rows, rng = [], random.Random(20261204)
    with (args.out / 'samples.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=['block', 'workload', 'input', 'position', 'arm', 'artifact_arm',
                  'guest_ns', 'process_wall_ns', 'cpu_ns', 'major_faults', 'involuntary_switches'])
        writer.writeheader()
        order = {(name, case): rng.randrange(2) for name in args.workload for case in range(1, 4)}
        for block in range(args.blocks):
            cases = list(order); rng.shuffle(cases)
            for name, case in cases:
                arms = [args.baseline, args.candidate]
                if (block + order[(name, case)]) % 2: arms.reverse()
                for pos, arm in enumerate(arms):
                    row = dict(block=block, workload=name, input=case, position=pos, arm=arm,
                        artifact_arm=selection[name] if arm == args.candidate else arm,
                        **trial(name, case, arm, f'b{block}-{name}-{case}-{arm}'))
                    rows.append(row); writer.writerow(row); stream.flush()
            print(f'completed block {block + 1}/{args.blocks}', flush=True)
    summaries = {}
    for name in args.workload:
        logs = []
        for block in range(args.blocks):
            ratios = []
            for case in range(1, 4):
                pair = {r['arm']: r for r in rows if (r['workload'], r['block'], r['input']) == (name, block, case)}
                ratios.append(math.log(pair[args.baseline]['guest_ns'] / pair[args.candidate]['guest_ns']))
            logs.append(statistics.mean(ratios))
        summaries[name] = estimate(logs)
        summaries[name]['median_guest_ms'] = {arm: statistics.median(r['guest_ns']/1e6 for r in rows
            if r['workload'] == name and r['arm'] == arm) for arm in (args.baseline, args.candidate)}
    combined = fixed_work_summary(rows, args.baseline, args.candidate, args.blocks)
    per_workload = {name: fixed_work_summary([r for r in rows if r['workload'] == name],
                    args.baseline, args.candidate, args.blocks) for name in args.workload}
    per_input = {name: {str(case): fixed_work_summary(
        [r for r in rows if r['workload'] == name and r['input'] == case],
        args.baseline, args.candidate, args.blocks) for case in range(1, 4)}
        for name in args.workload}
    combined['equal_weight_geometric_mean'] = equal_weight_speedup(per_workload)
    with (args.out / 'workloads.csv').open('w') as stream:
        report = csv.writer(stream)
        report.writerow(['workload', 'baseline_arm', 'candidate_arm', 'paired_intervals', 'baseline_seconds',
                         'candidate_seconds', 'speedup', 'lower_95', 'upper_95', 'elapsed_change_pct'])
        for name, summary in [*per_workload.items(), ('all', combined)]:
            pairs = summary['block_totals_ns']
            original = sum(x for x, _ in pairs)
            optimized = sum(y for _, y in pairs)
            count = len(rows) // 2 if name == 'all' else 3 * args.blocks
            report.writerow([name, args.baseline, selection.get(name, args.candidate), count,
                             original / 1e9, optimized / 1e9, summary['speedup'],
                             *summary['paired_block_bootstrap_95'], 100 * (optimized / original - 1)])
    (args.out / 'workload-fixed-work.json').write_text(json.dumps(per_workload, indent=2) + '\n')
    (args.out / 'input-fixed-work.json').write_text(json.dumps(per_input, indent=2) + '\n')
    (args.out / 'fixed-work.json').write_text(json.dumps(combined, indent=2) + '\n')
    (args.out / 'summary.json').write_text(json.dumps(summaries, indent=2) + '\n')
    print(json.dumps(summaries, indent=2))


if __name__ == '__main__':
    main()
