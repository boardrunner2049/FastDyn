"""Post-lock Libbench experiment separating cache recording, restoration and capture input."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import csv
import itertools
import os
from pathlib import Path
import random
import tempfile

from scopt.formats.sc_records import read_sc, sha256_sparse
from stages import cache_header, dump, fastdyn, host_sample, prepare, read, stable_hash
from stage_tables import percentiles, spreadsheet
from warm_verify_control import check_rom

ARMS = ('fastdyn', 'record', 'self_warm', 'warm')


def indexed_layout(path, rom):
    cache = read_sc(path, strict=True)
    shape = defaultdict(list)
    for r in cache.records:
        pc = r.page_addr0 - rom['ramblock_offset'] + rom['rom_start']
        shape[pc, r.guest_size, r.icount].append(r.tc_offset)
    return shape


def profile_coverage(raw, layouts):
    counts = Counter()
    for line in raw.read_text().splitlines():
        v = line.split()
        if v[0] == 'TB':
            start = int(v[1],16)
            size = int(v[5],16) + int(v[6]) - start
            counts[start,size,int(v[2])] += int(v[3])
    if not counts:
        raise ValueError('empty dynamic guest profile')
    total = counts.total()
    coverage = {}
    for arm, indexed in layouts.items():
        present = sum(c for s,c in counts.items() if s in indexed)
        coverage[arm] = dict(tbs_present=sum(s in indexed for s in counts),
                             executions_present=present, execution_fraction=present/total)
    hot = []
    for s, c in counts.most_common(10):
        hot.append(dict(pc=hex(s[0]), guest_size=s[1], instructions=s[2], executions=c,
                        offsets={arm: sorted(layout.get(s, [])) for arm,layout in layouts.items()}))
    shared_offsets = sum(c for s,c in counts.items()
                         if s in layouts['warm'] and sorted(layouts['warm'][s]) == sorted(layouts['self_warm'].get(s,[])))
    return dict(distinct_profile_shapes=len(counts), guest_tb_executions=total, arms=coverage,
                same_host_offsets_weighted=shared_offsets, hottest=hot)


def summarize(rows, blocks):
    result = []
    for case in ('all', 1, 2, 3):
        totals = Counter()
        for r in rows:
            if case == 'all' or r['input'] == case:
                totals[r['block'],r['arm']] += r['guest_ns']
        for a,b in itertools.combinations(ARMS, 2):
            change, lo, hi = percentiles([(totals[k,a],totals[k,b]) for k in range(blocks)])
            result.append(dict(input=case,baseline=a,candidate=b,blocks=blocks,
                               throughput_change_pct=change,ci95_lo_pct=lo,ci95_hi_pct=hi))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('root', 'warm-root', 'pinned-qemu', 'oracle', 'profiler', 'out'):
        parser.add_argument('--' + key, type=Path, required=True)
    parser.add_argument('--cpu', type=int, required=True)
    parser.add_argument('--blocks', type=int, default=8)
    args = parser.parse_args()
    if args.blocks < 8 or args.blocks % 8:
        parser.error('require a multiple of eight blocks for position and direction balance')
    args.out.mkdir(parents=True, exist_ok=False)
    os.sched_setaffinity(0, {args.cpu})
    env = {k:v for k,v in os.environ.items() if not k.startswith(('QEMU_SC','QEMU_TCG_','QEMU_TB_'))}
    reference = read(args.oracle)['workloads']['libbench']
    spec = prepare(args.root,'libbench',['warm'],False,reference,'',args.warm_root,args.pinned_qemu)
    if any(k.startswith('QEMU_SC') for k in spec['launch']['env_set']):
        raise ValueError('launch overrides ordinary cache policy')
    inputs, seeds, evidence, coverage = {}, {}, {}, {}
    for i in (1,2,3):
        inp = args.root/f'inputs/final/libbench/final-{i}.bin'
        ref = reference['inputs'][str(i)]
        if stable_hash(inp) != ref['sha256']:
            raise ValueError('input/guest oracle mismatch')
        inputs[i] = inp,ref['words']
    rom = check_rom(spec, inputs[1][0])
    training_layout = indexed_layout(spec['files']['warm'], rom)
    rng = random.Random(90021)
    orders = {i:rng.sample(ARMS, len(ARMS)) for i in inputs}
    meta = dict(cpu=args.cpu,blocks=args.blocks,seed=90021,arms=ARMS,diagnostic_only=True,
                qemu_sha256=spec['qemu_sha256'],elf_sha256=stable_hash(spec['elf']),plugin_sha256=spec['plugin_sha256'],
                profiler_sha256=stable_hash(args.profiler),oracle_sha256=stable_hash(args.oracle),markers=spec['markers'],
                training_cache_sha256=spec['sha256']['warm'],rom=rom,guest_hash_policy='default',direct_bl=False,
                trusted=False,sealed=False,helper_specialization=False,timing_counters=False,inputs={})
    rows = []
    with tempfile.TemporaryDirectory(prefix='libbench-cache-') as tmp:
        scratch = Path(tmp)
        for i,v in inputs.items():
            seeds[i] = scratch/f'seed-{i}.sc'
            fastdyn(spec,'record','libbench',*v,scratch,env,False,prime=seeds[i])
            meta['inputs'][i] = dict(input_sha256=stable_hash(v[0]),expected_words=v[1],
                self_cache_sha256=sha256_sparse(seeds[i]),self_records=cache_header(seeds[i]).record_count)
            prof = deepcopy(spec)
            raw = scratch/f'final-{i}.tbprof'
            prof['launch']['argv'] += ['-plugin',f"{args.profiler.resolve()},out={raw},start={spec['markers']['start']},stop=0"]
            fastdyn(prof,'fastdyn','libbench',*v,scratch,env,False)
            layouts = dict(warm=training_layout,self_warm=indexed_layout(seeds[i],rom))
            coverage[i] = profile_coverage(raw,layouts)
            coverage[i]['profile_sha256'] = stable_hash(raw)
            dump(args.out/'coverage.json',coverage)
        dump(args.out/'manifest.json',meta)
        def measure(i, arm, qual):
            spec['files']['self_warm'] = seeds[i]
            extra = dict(env)
            prime = None
            if arm == 'record':
                prime = scratch/'fresh-recording.sc'
                prime.unlink(missing_ok=True)
            ds = scratch/'dispatch.json'
            restore = scratch/'restore.json'
            if qual:
                ds.unlink(missing_ok=True)
                extra.update(QEMU_SC_V7_STATS=str(ds), QEMU_SC_RESTORE_STATS=str(restore))
            ns, wall, _ = fastdyn(spec,arm,'libbench',*inputs[i],scratch,extra,qual,prime=prime)
            if qual:
                if arm == 'fastdyn':
                    if ds.exists() or restore.exists():
                        raise ValueError('uncached JIT unexpectedly reported a cache')
                    evidence[f'{i}/{arm}'] = {'cache_enabled':False}
                else:
                    rs, dispatch = read(restore), read(ds)
                    if (rs['immutable_firmware'] or dispatch['loaded'] or rs['records_validated'] <= 0
                        or (arm == 'record') != (rs['guest_hash_checks']==0)
                        or (arm == 'record') != (rs['all']['attempted']==0)
                        or (arm == 'record') != (rs['benchmark']['attempted']==0)):
                        raise ValueError(f'unexpected cache state: {i}/{arm}')
                    evidence[f'{i}/{arm}'] = dict(restore=rs,
                        dispatch={k:dispatch[k] for k in ('loop_returns_nonnull','benchmark_loop_returns_nonnull',
                                                          'file_version','public_record_checksum_checks')})
            return ns,wall
        for i in inputs:
            for arm in ARMS:
                measure(i,arm,True)
            print(f'qualified input {i}',flush=True)
        dump(args.out/'qualification.json',evidence)
        with (args.out/'samples.csv').open('x') as stream:
            writer=csv.DictWriter(stream,fieldnames=('block','input','position','arm','guest_ns','process_wall_ns'))
            writer.writeheader()
            host=[host_sample(args.cpu)]
            for block in range(args.blocks):
                cases=list(inputs)
                rng.shuffle(cases)
                for i in cases:
                    order = orders[i] if block//4%2 == 0 else orders[i][::-1]
                    offset = block % 4
                    for pos,arm in enumerate(order[offset:]+order[:offset]):
                        ns,wall=measure(i,arm,False)
                        row=dict(block=block,input=i,position=pos,arm=arm,guest_ns=ns,process_wall_ns=wall)
                        writer.writerow(row)
                        rows.append(row)
                    stream.flush()
                host.append(host_sample(args.cpu))
                dump(args.out/'host-samples.json',host)
                print(f'finished block {block+1}',flush=True)
        if any(sha256_sparse(v) != meta['inputs'][i]['self_cache_sha256'] for i,v in seeds.items()):
            raise ValueError('a same-input cache was changed')
    if sha256_sparse(spec['files']['warm']) != meta['training_cache_sha256']:
        raise ValueError('training cache changed')
    spreadsheet(args.out/'contrasts.csv',summarize(rows,args.blocks))


if __name__ == '__main__':
    main()
