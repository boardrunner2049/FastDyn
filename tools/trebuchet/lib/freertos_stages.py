"""Compare the six Trebuchet configurations on matched FreeRTOS inputs."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import random
import resource
import statistics
import subprocess
import tempfile
import time
import tomllib

from freertos_stock import (BenchmarkCache, EXTERNAL_IRQS, SYSCLK_HZ, digest, qualification, qemu_args,
                            read, require, sealed_admission, sealed_stats_files, trial, verify_hardware)

ARMS = ('stock', 'fastdyn', 'firmbolt', 'warm', 'scopt', 'full')
COMPARISONS = (('fastdyn', 'stock'), ('full', 'fastdyn'), ('full', 'stock'),
               ('firmbolt', 'fastdyn'), ('warm', 'fastdyn'), ('scopt', 'fastdyn'))
BLOCKS = 12


def load_manifest(path):
    data = read(path)
    for k in ('stock_qemu', 'fastdyn_qemu', 'fastdyn_plugin'):
        data[k] = (path.parent / data[k]).resolve(strict=True)
    for spec in data['workloads'].values():
        for k in ('original_elf', 'optimized_elf', 'optimization', 'capture_config', 'warm_cache', 'warm_receipt'):
            if k in spec:
                spec[k] = (path.parent / spec[k]).resolve(strict=True)
        for case in spec['inputs']:
            case['path'] = (path.parent / case['path']).resolve(strict=True)
    return data


def checked_plugin(path):
    contract = read(path)
    fields = contract['argument'].split(',')
    opts = dict(part.split('=', 1) for part in fields[1:])
    require(len(opts) == len(fields) - 1 and fields[0] == contract['path'] and
            digest(fields[0]) == contract['sha256'], 'plugin argument or executable hash mismatch')
    for key in ('dev', 'virtual', 'modifier'):
        item = contract['content'][key]
        require(opts[key] == item['path'] and digest(item['path']) == item['sha256'],
                f'plugin {key} path or content hash mismatch')
    return contract


def design(cases):
    # Across six blocks each arm occurs once per position and follows every
    # other arm once per input. Independently relabel each input and cycle.
    sequence = (0, 1, 5, 2, 4, 3)
    blocks = []
    rng = random.Random(42814)
    for _ in range(BLOCKS // len(ARMS)):
        labels = {c: rng.sample(ARMS, len(ARMS)) for c in cases}
        for offset in range(len(ARMS)):
            blocks.append([(c, [labels[c][(i + offset) % len(ARMS)] for i in sequence])
                           for c in rng.sample(cases, len(cases))])
    return blocks


def summarize(samples):
    results = {}
    for candidate, reference in COMPARISONS:
        ratios = {}
        for (block, workload, _), ns in samples.items():
            ratios.setdefault(workload, {}).setdefault(block, []).append(math.log(ns[reference] / ns[candidate]))
        logs = {workload: [statistics.mean(blocks[b]) for b in range(1, BLOCKS + 1)]
                for workload, blocks in ratios.items()}
        logs['suite'] = [statistics.mean(b) for b in zip(*logs.values(), strict=True)]
        rows = {}
        for name, values in logs.items():
            mean = statistics.mean(values)
            half = 2.20098516 * statistics.stdev(values) / math.sqrt(BLOCKS)
            rows[name] = {'change_pct': 100 * math.expm1(mean),
                          'ci95_pct': [100 * math.expm1(v) for v in (mean - half, mean + half)],
                          'block_log_ratios': values}
        results[f'{candidate}-vs-{reference}'] = rows
    return results


def qualify(o4, original, hashes, plugin):
    inputs = o4['inputs']
    require(original['original_elf'] == original['optimized_elf'] == o4['original_elf'] and
            digest(o4['optimized_elf']) != digest(o4['original_elf']), 'stage firmware mismatch')
    require(inputs == original['inputs'] and len(inputs) == 3 and len({c['id'] for c in inputs}) == 3 and
            len({digest(c['path']) for c in inputs}) == 3, 'supply three matching, distinct final inputs')
    artifacts = {}
    for arm, spec in (('full', o4), ('scopt', original)):
        artifacts[arm] = qualification(spec, hashes['fastdyn'])
        runtime = read(artifacts[arm].path.parent / 'runtime_identity.json')
        config = tomllib.loads(spec['capture_config'].read_text())
        prep = spec['capture_config'].parent
        launch = prep / 'launch.json'
        argv = read(launch if launch.is_file() else prep / 'oracle/qemu_argv.json')['argv']
        require('--plugin' in argv and argv[argv.index('--plugin') + 1] == plugin['argument'],
                'helper profile used different FastDyn plugin options')
        require(runtime['plugin_sha256'] == plugin['sha256'] and
                config['CPU']['cpu0'][0]['plugin_library'] == plugin['path'],
                'scopt cache was built with a different FastDyn plugin')
        passes = {p['pass']: p for p in read(spec['optimization'])['passes']}
        require(passes['host-inline']['params']['mode'] == 'maximal', 'expected maximal helper inlining')
    warm = read(original['warm_receipt'])
    for key, identity in [('qemu', hashes['fastdyn']), ('elf', digest(original['original_elf'])),
                          ('cache', digest(original['warm_cache'])), ('plugin', plugin['sha256'])]:
        require(warm[f'{key}_sha256'].removeprefix('sha256:') == identity.removeprefix('sha256:'),
                'warm capture ' + key + ' identity mismatch')
    require(warm['plugin_argument'] == plugin['argument'] and
            warm['helper_spec'] is False and warm['sealed'] is False and
            (warm['sysclk_hz'], warm['external_irqs']) == (SYSCLK_HZ, EXTERNAL_IRQS), 'incorrect warm capture')
    training = {c['input_sha256'].removeprefix('sha256:') for c in warm['train']}
    require(training and all(digest(c['path']).removeprefix('sha256:') not in training for c in inputs),
            'final input was used to warm the cache')
    artifacts['warm'] = BenchmarkCache(original['warm_cache'], None, False)
    return artifacts


def capture(name, arm, case, *, spec, qemu, plugin, env, artifacts, scratch, preflight, receipts):
    fastdyn = arm != 'stock'
    settings = env.copy()
    if fastdyn:
        settings['QEMU_TCG_HELPER_SPECIALIZE'] = 'off'
        settings['FASTDYN_WORK_DIR'] = str(scratch)
    scopt = arm in ('scopt', 'full')
    if scopt:
        settings.update(artifacts[arm].sealed_environment())
    cache = None
    stats = scratch / 'stats.json'
    if arm in artifacts:
        cache = scratch / 'active.sc'
        source = artifacts[arm].path
        subprocess.run(['cp', '--reflink=auto', '--sparse=always', source, cache], check=True)
        if preflight:
            if scopt:
                settings.update(sealed_stats_files(scratch))
            else:
                stats.unlink(missing_ok=True)
                settings['QEMU_SC_RESTORE_STATS'] = str(stats)
    elf = spec['optimized_elf' if arm in ('firmbolt', 'full') else 'original_elf']
    control = 'full' if arm in ('full', 'firmbolt') else 'scopt'
    size = artifacts[arm if arm in artifacts else control].buffer_mib
    argv = qemu_args(qemu['fastdyn' if fastdyn else 'stock'], elf, case['path'], optimized=fastdyn,
                     cache=cache, tb_size_mib=size)
    if fastdyn:
        argv.extend(['--plugin', plugin['argument']])
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic_ns()
    ns = trial(argv, settings, case['expected'])
    whole_ns = time.monotonic_ns() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu_ns = round(1e9 * ((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)))
    diagnostics = (whole_ns, cpu_ns, after.ru_nivcsw - before.ru_nivcsw, after.ru_majflt - before.ru_majflt)
    if preflight and cache:
        if scopt:
            st = sealed_admission(artifacts[arm], settings)
        else:
            st = read(stats)
            require(st['records_validated'] > 0 and st['guest_hash_checks'] > 0 and not st['immutable_firmware'] and
                    st['all']['attempted'] > 0, 'ordinary warm restore failed')
        receipts.append(dict(workload=name, arm=arm, final_input=case['id'], stats=st))
    return ns, diagnostics


def run(full_manifest, original_manifest, output, core):
    full, original = map(load_manifest, (full_manifest, original_manifest))
    require(full['workloads'].keys() == original['workloads'].keys(), 'workload mismatch')
    qemu = {k: full[f'{k}_qemu'] for k in ('stock', 'fastdyn')}
    require(all(original[f'{k}_qemu'] == q for k, q in qemu.items()), 'QEMU runtime mismatch')
    hashes = {k: digest(q) for k, q in qemu.items()}
    env = {k: v for k, v in os.environ.items() if not k.startswith(('QEMU_SC', 'QEMU_TCG_', 'QEMU_TB_'))}
    plugin = checked_plugin(full['fastdyn_plugin'])
    require(plugin == checked_plugin(original['fastdyn_plugin']), 'different FastDyn plugin contracts')
    workloads = full['workloads']
    artifacts = {n: qualify(s, original['workloads'][n], hashes, plugin) for n, s in workloads.items()}
    cases = {(n, c['id']): c for n, s in workloads.items() for c in s['inputs']}
    first = next(iter(workloads.values()))
    os.sched_setaffinity(0, {core})
    hardware = {k: verify_hardware(qemu_args(q, first['original_elf'], first['inputs'][0]['path'],
                                            optimized=k == 'fastdyn'), env) for k, q in qemu.items()}
    receipts = []
    samples = {}
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='freertos-stages-') as tmp, (output / 'samples.csv').open('x') as stream:
        def sample(n, arm, case, preflight=False):
            return capture(n, arm, case, spec=workloads[n], qemu=qemu, plugin=plugin, env=env, artifacts=artifacts[n],
                           scratch=Path(tmp), preflight=preflight, receipts=receipts)
        for (n, _), case in cases.items():
            for arm in ARMS:
                sample(n, arm, case, preflight=True)
        meta = {'cpu': core, 'qemu_sha256': hashes, 'hardware': hardware, 'plugin': plugin, 'restore': receipts,
                'artifacts': {n: {a: digest(v.path) for a, v in arms.items()} for n, arms in artifacts.items()},
                'images': {n: {k: digest(s[k]) for k in ('original_elf', 'optimized_elf')} for n, s in workloads.items()}}
        (output / 'qualification.json').write_text(json.dumps(meta, indent=2) + '\n')
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(('block', 'workload', 'input', 'position', 'arm', 'active_ns', 'process_wall_ns',
                         'process_cpu_ns', 'involuntary_context_switches', 'major_page_faults'))
        for b, order in enumerate(design(list(cases)), 1):
            for (n, inp), arms in order:
                ns = samples[b, n, inp] = {}
                for pos, arm in enumerate(arms, 1):
                    ns[arm], diagnostics = sample(n, arm, cases[n, inp])
                    writer.writerow((b, n, inp, pos, arm, ns[arm], *diagnostics))
            stream.flush()
            print(f'Finished timing block {b}/{BLOCKS}', flush=True)
    (output / 'summary.json').write_text(json.dumps(summarize(samples), indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('full_manifest', type=Path)
    parser.add_argument('original_manifest', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cpu', type=int, required=True)
    args = parser.parse_args()
    run(args.full_manifest, args.original_manifest, args.output, args.cpu)
