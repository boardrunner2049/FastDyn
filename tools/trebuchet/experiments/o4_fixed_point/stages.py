#!/usr/bin/env python3
"""Interleave independent stock QEMU and FastDyn stages on the same final FreeRTOS inputs."""
import argparse
import csv
import json
import os
from pathlib import Path
import random
import re
import resource
import subprocess
import sys
import tempfile
import time

from compare import cache_header, cpu_description, digest, equal_weight_speedup, fixed_work_summary, read
from functools import cache
from datetime import datetime, timezone
from scopt.formats.sc_records import sha256_sparse
from scopt.helper_spec import HELPER_SPEC_ENV
from scopt.manager import load_pipeline
from scopt.o4 import matches_o4_receipt
from freertos_stock import qemu_args, verify_hardware
from result_schema import WORKLOADS, schema
from stock import symbols
import stock_window

ARMS = ('stock', 'fastdyn', 'full', 'firmbolt', 'warm', 'scopt')
CONTRASTS = (('stock', 'fastdyn'), ('fastdyn', 'full'), ('stock', 'full'), ('fastdyn', 'firmbolt'),
             ('fastdyn', 'warm'), ('fastdyn', 'scopt'))


@cache
def stable_hash(path):
    return digest(Path(path))


def dump(where, data):
    where.write_text(json.dumps(data, indent=2) + '\n')


def host_sample(cpu):
    root = Path('/sys/devices/system/cpu') / f'cpu{cpu}'
    fields = {'utc': datetime.now(timezone.utc).isoformat(), 'load_average': os.getloadavg()}
    counts = Path('/proc/stat').read_text().splitlines()
    siblings = (root/'topology/thread_siblings_list').read_text().strip().split(',')
    fields['cpu_jiffies'] = {line.split()[0]: [int(v) for v in line.split()[1:]]
        for line in counts if line.split()[0] in {'cpu' + i for i in siblings}}
    for label in Path('/sys/class/hwmon').glob('hwmon*/temp*_label'):
        if label.read_text().strip().startswith('Package id'):
            fields['package_millicelsius'] = int(label.with_name(label.name.replace('label','input')).read_text())
            break
    freq = root/'cpufreq/scaling_cur_freq'
    if freq.is_file():
        fields['scaling_cur_khz'] = int(freq.read_text())
    return fields


def prepare(root, name, arms, optimized, oracle, recname, warm_root=None, reference_qemu=None):
    w = root / name
    launch = read(w / 'launch/launch.json')
    argv = launch['argv']
    if reference_qemu is not None:
        argv[0] = str(reference_qemu.resolve(strict=True))
    if not launch['disable_aslr'] or '-icount' in argv or '-gdb' in argv or '-S' in argv:
        raise ValueError(f'{name}: unexpected launch contract')
    elf = Path(argv[argv.index('-kernel') + 1])
    if not optimized and digest(elf) != oracle['firmware_sha256']:
        raise ValueError(f'{name}: oracle image mismatch')
    sym = symbols(elf)
    markers = dict(start=sym['vComputeWindowStart'], end=sym['vComputeDone'] + 2,
                   done=sym['vComputeDone'], result=sym[schema(name)[0]])
    files, receipt = {}, None
    helper_spec = captured_helper_spec = direct_bl = False
    regions = 0
    plugin_arg = argv[argv.index('--plugin')+1]
    plugin_hash = stable_hash(plugin_arg.split(',')[0])
    qemu_hash = stable_hash(argv[0])
    if 'num-irq=32' not in argv[argv.index('-M')+1] or 'sysclk-hz=25000000' not in argv[argv.index('-M')+1]:
        raise ValueError(f'{name}: benchmark clock or external IRQ count changed')
    if 'warm' in arms:
        if not warm_root:
            raise ValueError('ordinary warm requires a stock-configuration capture (--warm-root)')
        meta = read(warm_root / name / 'capture.json')
        files['warm'] = warm_root / name / 'cache.sc'
        if (meta['direct_bl'] or meta['qemu_sha256'] != qemu_hash or meta['plugin_sha256'] != plugin_hash
                or meta['elf_sha256'] != stable_hash(elf) or meta['cache_sha256'] != sha256_sparse(files['warm'])
                or set(meta['training_inputs'].values()).intersection(v['sha256'] for v in oracle['inputs'].values())):
            raise ValueError(f'{name}: stock warm capture is incompatible or used a final input')
    arm = 'full' if optimized else 'scopt'
    if arm in arms:
        receipt = read(w / recname)
        passes = receipt['passes']
        o4 = receipt['o4']
        files[arm] = Path(receipt['artifact_dir']) / 'cache.sc'
        regions = read(files[arm].parent / 'compile-receipt.json')['firmware_regions']
        if o4.get('lowering') == 'public-tbs' or o4.get('disabled_passes'):
            public = [p.name for p in load_pipeline('O4').passes]
            expected = set(public)
            for key in ('specialize_helper_calls', 'chain_memory_bl'):
                if key not in receipt and key not in o4:
                    continue
                row = receipt.get(key)
                policy = o4.get(key, {})
                pass_name = key.replace('_', '-')
                if (not row or row.get('pass') != pass_name or row not in passes
                        or policy.get('enabled') is not True or row['n_edits'] != policy.get('public_sites')):
                    raise ValueError(f'{name}/{arm}: inconsistent {pass_name} receipt')
                expected.add(pass_name)
            lowering_valid = (o4.get('lowering') == 'public-tbs'
                              and o4.get('disabled_passes') in ([], ['firmware-inline'])
                              and o4.get('required_stages') == public and regions == 0
                              and {p['pass'] for p in passes} == expected)
        else:
            lowering_valid = any(p['pass'] == 'firmware-inline' and p['stats'].get('whopr_partitions') == 4
                                 for p in passes)
        if not (receipt.get('status') == 'published'
                and matches_o4_receipt(o4, 'ordinary') and lowering_valid
                and any(p['pass'] == 'host-inline' and p['params']['mode'] == 'maximal' for p in passes)):
            raise ValueError(f'{name}/{arm}: invalid published O4 lowering or helper configuration')
        sidecar = files[arm].with_name('cache.sc.scopt.json')
        metadata = read(sidecar) if sidecar.is_file() else {}
        decision = o4.get('helper_spec', {})
        helper_spec = decision.get('enabled', metadata.get('x_helper_spec', False))
        # Historical receipts used 'enabled' for the capture-time option.
        recorded_capture = decision.get('captured_enabled', helper_spec)
        legacy = 'captured_enabled' not in decision
        captured_helper_spec = metadata.get('x_helper_spec', recorded_capture if legacy else False)
        if (type(helper_spec) is not bool or type(captured_helper_spec) is not bool
                or recorded_capture is not captured_helper_spec):
            raise ValueError(f'{name}/{arm}: inconsistent helper specialization metadata')
        if 'x_specialize_helper_calls' in metadata:
            applied = metadata['x_specialize_helper_calls']['public_sites']
            if (legacy or captured_helper_spec or not helper_spec
                    or applied != o4.get('specialize_helper_calls', {}).get('public_sites')):
                raise ValueError(f'{name}/{arm}: offline helper sites differ from the artifact')
        if legacy:
            direct_bl = launch['env_set'].get('QEMU_TB_DIRECT_BL', 'on') == 'on'
    for cache_arm, path in files.items():
        if cache_arm == 'warm':
            continue
        bundle = read(path.parent / 'bundle.json')
        runtime = read(path.parent / 'runtime_identity.json')
        if (bundle['image_hash'].removeprefix('sha256:') != stable_hash(elf)
                or runtime['qemu_sha256'].removeprefix('sha256:') != qemu_hash
                or runtime['plugin_sha256'].removeprefix('sha256:') != plugin_hash):
            raise ValueError(f'{name}/{cache_arm}: artifact bound to a different guest image, plugin or engine')
    if arm in files:
        merged = read(w / 'profile/merged.profile.json')
        trained = set()
        for inp in merged['collection']['inputs']:
            if inp['split'] != 'train':
                raise ValueError(f'{name}: expected a training-only profile')
            trained.add(inp['sha256'].removeprefix('sha256:'))
        if trained.intersection(v['sha256'] for v in oracle['inputs'].values()):
            raise ValueError(f'{name}: optimization profile contains a final evaluation input')
    return dict(elf=elf, launch=launch, files=files, markers=markers, helper_spec=helper_spec,
                captured_helper_spec=captured_helper_spec, direct_bl=direct_bl, regions=bool(regions),
                receipt=receipt['artifact_id'] if receipt else None,
                sha256={k: sha256_sparse(f) for k, f in files.items()}, qemu_sha256=qemu_hash, plugin_sha256=plugin_hash)


def fastdyn(spec, arm, name, inp, expected, scratch, base_env, qual, *, prime=None):
    launch = spec['launch']
    argv = list(launch['argv'])
    cache = prime if prime is not None else scratch / 'active.sc'
    if arm in spec['files']:
        subprocess.run(['cp', '--reflink=auto', '--sparse=always', spec['files'][arm], cache], check=True)
    for i, flag in enumerate(argv[:-1]):
        if flag == '-accel':
            options = [x for x in argv[i+1].split(',') if not x.startswith('supercache=')]
            if prime is not None or arm in spec['files']:
                options.append(f'supercache={cache}')
            argv[i+1] = ','.join(options)
        elif flag == '-qmp':
            (scratch / 'qmp.sock').unlink(missing_ok=True)
            argv[i+1] = f'unix:{scratch}/qmp.sock,server,nowait'
        elif flag == '-object' and 'memory-backend-file' in argv[i+1]:
            input_bank = 'id=input,' in argv[i+1]
            bank = scratch / ('input.ram' if input_bank else 'ram0.ram')
            with bank.open('wb') as stream:
                if input_bank:
                    stream.write(inp.read_bytes())
                stream.truncate((1 if input_bank else 8) << 20)
            argv[i+1] = re.sub(r'mem-path=[^,]+', f'mem-path={bank}', argv[i+1])
    env = dict(base_env, **launch['env_set'])
    env.update(FASTDYN_WORK_DIR=str(scratch), FASTDYN_TIMING_FILE=str(scratch / 'timing.jsonl'))
    opt = arm in ('full', 'scopt')
    env[HELPER_SPEC_ENV] = 'on' if opt and spec['captured_helper_spec'] else 'off'
    env['QEMU_TB_DIRECT_BL'] = 'on' if opt and spec['direct_bl'] else 'off'
    if opt:
        env.update(QEMU_SC_TRUSTED='1', QEMU_SC_IMMUTABLE_FIRMWARE='1')
    stats, restore = scratch / 'stats.json', scratch / 'restore.json'
    for path in (stats, restore):
        path.unlink(missing_ok=True)
    if qual and arm in spec['files']:
        env['QEMU_SC_RESTORE_STATS'] = str(restore)
        if opt:
            env['QEMU_SC_V7_STATS' if spec['regions'] else 'QEMU_SC_V6_STATS'] = str(stats)
    before = time.monotonic_ns()
    proc = subprocess.run(['setarch', os.uname().machine, '-R', *argv], env=env, cwd=launch['cwd'],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
    wall = time.monotonic_ns() - before
    words = [int(x, 16) for x in re.findall(r'^Reg \d+:(0x[\da-fA-F]+)$', proc.stdout, re.M)]
    elapsed = re.findall(rf'^\[BENCH\]\[{name}\] elapsed_ns=(\d+)', proc.stdout, re.M)
    if proc.returncode or len(elapsed) != 1 or words != expected or 'FAILURE-' in proc.stdout:
        raise ValueError(f'{name}/{arm}: execution or result mismatch: {proc.stdout[-1400:]}')
    evidence = {}
    if qual and arm in spec['files']:
        st = read(restore)
        n = cache_header(spec['files'][arm]).record_count
        if (n <= 0 or st.get('records_validated', 0) < n
                or st['all']['attempted'] <= 0
                or (arm == 'warm' and (st['immutable_firmware'] or not st['guest_hash_checks']))):
            raise ValueError(f'{name}/{arm}: warm cache did not restore')
        evidence['restore'] = st
        if opt:
            st = read(stats)
            if spec['regions']:
                valid = (st.get('sealed_runtime') == 'off' and st.get('mode') == 'trusted'
                         and st.get('immutable_firmware') and st.get('trusted_region_activations', 0) > 0)
            else:
                valid = (st.get('activations', 0) > 0 and st.get('n_slots', 0) > 0
                         and (st['n_links'] == 0 or st['links_armed'] > 0)
                         and not st.get('forbidden') and not st.get('invariant_violations'))
            if not st.get('loaded') or not valid:
                raise ValueError(f'{name}/{arm}: optimizer activation failed: {st}')
            evidence['activation'] = st
    return int(elapsed[0]), wall, evidence


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', required=True, type=Path)
    p.add_argument('--rewritten', type=Path, help='root of the corresponding rewritten launch/artifact directories')
    p.add_argument('--warm-root', type=Path, help='ordinary warm caches captured using the default direct-BL-off engine')
    p.add_argument('--receipt', default='O4-memory.json')
    p.add_argument('--rewritten-receipt', default='O4-memory.json')
    p.add_argument('--oracle', type=Path, required=True)
    p.add_argument('--observer', type=Path, required=True)
    p.add_argument('--stock', type=Path, default=Path('/usr/bin/qemu-system-arm'))
    p.add_argument('--fastdyn-reference', type=Path, help='unmodified fork executable for uncached and ordinary warm arms')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--cpu', type=int, default=24)
    p.add_argument('--blocks', type=int, default=12)
    p.add_argument('--qualification-only', action='store_true')
    p.add_argument('--arms', nargs='+', choices=ARMS, default=ARMS)
    p.add_argument('--workloads', nargs='+', choices=WORKLOADS, default=list(WORKLOADS))
    args = p.parse_args()
    if len(set(args.arms)) != len(args.arms) or args.blocks < 1:
        p.error('arms must be unique and blocks positive')
    if not args.qualification_only and args.blocks % len(args.arms):
        p.error('use a multiple of the arm count so every arm occupies each position equally often')
    args.out.mkdir(parents=True, exist_ok=False)
    os.sched_setaffinity(0, {args.cpu})
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(('QEMU_SC', 'QEMU_TCG_', 'QEMU_TB_'))}
    oracle = read(args.oracle)
    if digest(args.stock) != oracle['qemu_sha256'] or not oracle['matches_fastdyn']:
        raise ValueError('independent oracle and stock QEMU differ')
    inputs, specs, reference_specs, receipts, rows, manifests = {}, {}, {}, {}, [], {}
    for name in args.workloads:
        ref = oracle['workloads'][name]
        original_arms = set(args.arms) - {'full'}
        specs[name, False] = prepare(args.root, name, original_arms - ({'warm'} if args.fastdyn_reference else set()),
                                     False, ref, args.receipt, args.warm_root)
        reference_specs[name, False] = (prepare(args.root, name, original_arms & {'warm'}, False, ref, '',
                                                args.warm_root, args.fastdyn_reference)
                                        if args.fastdyn_reference else specs[name, False])
        if {'firmbolt', 'full'}.intersection(args.arms):
            if not args.rewritten:
                p.error('rewritten arms require --rewritten')
            orig = specs[name, False]
            rw = specs[name, True] = prepare(args.rewritten, name, set(args.arms) - {'scopt', 'warm'}, True, ref, args.rewritten_receipt)
            reference_specs[name, True] = (prepare(args.rewritten, name, [], True, ref, '', reference_qemu=args.fastdyn_reference)
                                           if args.fastdyn_reference else rw)
            if digest(orig['elf']) == digest(rw['elf']):
                raise ValueError('rewritten firmware is identical to unmodified firmware')
        for num in (1, 2, 3):
            inp = args.root / f'inputs/final/{name}/final-{num}.bin'
            if digest(inp) != ref['inputs'][str(num)]['sha256']:
                raise ValueError(f'unrecognized input {inp}')
            inputs[name,num] = inp, ref['inputs'][str(num)]['words']
        for (n, rewritten), s in specs.items():
            if n == name:
                launch_args = s['launch']['argv']
                manifests[f'{n}/{"rewritten" if rewritten else "original"}'] = {
                    'elf': str(s['elf']), 'elf_sha256': digest(s['elf']), 'markers': s['markers'],
                    'launch_argv': launch_args, 'launch_env': s['launch']['env_set'], 'receipt': s['receipt'],
                    'optimized_helper_spec': s['helper_spec'], 'captured_helper_spec': s['captured_helper_spec'],
                    'optimized_direct_bl': s['direct_bl'],
                    'cache_hashes': s['sha256'], 'qemu_sha256': s['qemu_sha256'],
                    'plugin_sha256': s['plugin_sha256']}
    if len({(v['qemu_sha256'], v['plugin_sha256']) for v in specs.values()}) != 1:
        raise ValueError('inconsistent FastDyn plugin or QEMU binary across the measured arms')
    first = args.workloads[0]
    s = reference_specs[first,False]
    hardware = {arm: verify_hardware(qemu_args(q, s['elf'], inputs[first,1][0], optimized=(arm=='fastdyn')), base_env)
                for arm,q in [('stock',args.stock),('fastdyn',s['launch']['argv'][0])]}
    direct_modes = {s['direct_bl'] for s in specs.values() if s['receipt']}
    dump(args.out/'manifest.json',dict(cpu=args.cpu, cpu_configuration=cpu_description(args.cpu), blocks=args.blocks,
         seed=20261205, order_design='rotated per-input permutation, reversed on alternate complete cycles', host=list(os.uname()), arms=args.arms, oracle_sha256=digest(args.oracle),
         stock_observer_sha256=digest(args.observer), stock_qemu_sha256=digest(args.stock), hardware=hardware,
         raw_warm_direct_bl=False, optimized_direct_bl=next(iter(direct_modes)) if len(direct_modes) == 1 else None, sealed=False, icount=False, diagnostics_during_timing=False,
         reference_qemu=str(args.fastdyn_reference.resolve()) if args.fastdyn_reference else s['launch']['argv'][0],
         reference_qemu_sha256=s['qemu_sha256'],
         reference_cache_hashes={k: v['sha256'] for (k, rw),v in reference_specs.items() if not rw},
         sources=manifests, inputs={f'{n}/{i}': digest(data[0]) for (n,i),data in inputs.items()}))
    rng = random.Random(20261205)
    rotation = {case: rng.sample(args.arms, len(args.arms)) for case in inputs}
    with tempfile.TemporaryDirectory(prefix='treb-stages-') as tmp, (args.out/'samples.csv').open('x') as stream:
        scratch = Path(tmp)
        writer = csv.DictWriter(stream,fieldnames=['block','workload','input','position','arm','guest_ns','process_wall_ns','child_cpu_ns','nivcsw','majflt'])
        writer.writeheader()
        def measure(name, num, arm, qual):
            engines = specs if arm in ('full', 'scopt') else reference_specs
            spec = engines[name,arm in ('firmbolt','full')]
            inp, words = inputs[name,num]
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            if arm == 'stock':
                start = time.monotonic_ns()
                ns = stock_window.measure(args.stock,args.observer,spec['elf'],inp,spec['markers'],words,name,scratch,base_env)
                wall = time.monotonic_ns()-start
                evidence = {}
            else:
                ns, wall, evidence = fastdyn(spec,arm,name,inp,words,scratch,base_env,qual)
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            return dict(guest_ns=ns,process_wall_ns=wall,child_cpu_ns=round(1e9*(after.ru_utime-before.ru_utime+after.ru_stime-before.ru_stime)),
                        nivcsw=after.ru_nivcsw-before.ru_nivcsw,majflt=after.ru_majflt-before.ru_majflt),evidence
        for name,num in inputs:
            for arm in args.arms:
                _, evidence = measure(name,num,arm,True)
                receipts[f'{name}/{num}/{arm}'] = evidence
            print(f'qualified {name}/{num}',flush=True)
        dump(args.out/'qualification.json',receipts)
        if args.qualification_only:
            return
        host_history = [host_sample(args.cpu)]
        for block in range(args.blocks):
            cases = list(inputs)
            rng.shuffle(cases)
            for name,num in cases:
                order = rotation[name,num]
                if (block // len(order)) % 2:
                    order = order[::-1]
                offset = block % len(order)
                for pos,arm in enumerate(order[offset:]+order[:offset]):
                    obs,_ = measure(name,num,arm,False)
                    row = dict(block=block,workload=name,input=num,position=pos,arm=arm,**obs)
                    rows.append(row)
                    writer.writerow(row)
                stream.flush()
            host_history.append(host_sample(args.cpu))
            dump(args.out/'host-samples.json',host_history)
            print(f'finished block {block+1}/{args.blocks}',flush=True)
    results = {}
    for baseline,candidate in CONTRASTS:
        if not {baseline,candidate}.issubset(args.arms):
            continue
        subsets={name:fixed_work_summary([r for r in rows if r['workload']==name],baseline,candidate,args.blocks) for name in args.workloads}
        results[f'{candidate}_vs_{baseline}'] = dict(by_workload=subsets,
               suite=fixed_work_summary(rows,baseline,candidate,args.blocks),equal_weight=equal_weight_speedup(subsets))
    dump(args.out/'summary.json',results)


if __name__ == '__main__':
    main()
