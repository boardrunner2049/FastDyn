"""Check the complete six-arm run and generate percentage and cache evidence tables."""
import argparse
from collections import Counter, defaultdict
import csv
from pathlib import Path
import random
import re
import shlex
import shutil
import statistics

from stages import ARMS, CONTRASTS, WORKLOADS, dump, read


def spreadsheet(path, records):
    with path.open('x') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(records)


def percentiles(pairs):
    """Resample whole matched blocks, retaining all inputs in each chosen block."""
    indices = range(len(pairs))
    def ratio(sample):
        return 100 * (sum(pairs[i][0] for i in sample) / sum(pairs[i][1] for i in sample) - 1)
    rng = random.Random(20261205)
    reps = sorted(ratio(rng.choices(indices, k=len(pairs))) for _ in range(10_000))
    return (ratio(indices), reps[249], reps[9749])


def percentage_rows(trials, nblocks, name, case):
    selected = [row for row in trials if (not name or row['workload']==name) and
                (not case or int(row['input']) == case)]
    totals = defaultdict(Counter)
    for row in selected:
        totals[int(row['block'])][row['arm']] += int(row['guest_ns'])
    result = []
    for base, candidate in CONTRASTS:
        pairs = [(totals[b][base],totals[b][candidate]) for b in range(nblocks)]
        change, lo, hi = percentiles(pairs)
        per_block = [100 * (a/b - 1) for a,b in pairs]
        total_a, total_b = (sum(x[i] for x in pairs) for i in range(2))
        leave_one_out = [100*((total_a - a)/(total_b - b)-1) for a,b in pairs]
        result.append(dict(workload=name or 'all',input=case or 'all',baseline=base,candidate=candidate,
            matched_runs=len(selected)//len(ARMS),blocks=nblocks,baseline_ms_per_block=statistics.mean(x[0] for x in pairs)/1e6,
            candidate_ms_per_block=statistics.mean(x[1] for x in pairs)/1e6,throughput_change_pct=change,
            ci95_lo_pct=lo,ci95_hi_pct=hi,
            block_throughput_change_sd_pp=statistics.stdev(per_block),median_block_change_pct=statistics.median(per_block),
            min_leave_one_block_out_pct=min(leave_one_out),max_leave_one_block_out_pct=max(leave_one_out)))
    return result


def build_facts(meta):
    src = next(iter(meta['sources'].values()))['launch_argv']
    qemu = Path(src[0])
    plugin = Path(src[src.index('--plugin')+1].split(',')[0])
    result = {}
    builds = [('qemu',qemu),('plugin',plugin)]
    if meta.get('reference_qemu'):
        builds.append(('reference_qemu',Path(meta['reference_qemu'])))
    for name,path in builds:
        config = path.parent/'meson-info/intro-buildoptions.json'
        if config.is_file():
            options = {r['name']:r['value'] for r in read(config)}
            result[name] = {k: options[k] for k in ('buildtype','optimization','b_lto','release') if k in options}
    commands = plugin.parent/'compile_commands.json'
    if commands.is_file():
        virtuals = next(v for v in read(commands) if v['file'].endswith('virtuals.c'))
        argv = virtuals['arguments'] if 'arguments' in virtuals else shlex.split(virtuals['command'])
        result.setdefault('plugin',{})['virtuals_c_optimization_flags'] = [v for v in argv if v.startswith('-O')]
    config_h = plugin.parent/'config.h'
    if config_h.is_file():
        flag = re.search(r'(?m)^#define\s+DEV_LOGGER\s+(\d+)',config_h.read_text())
        if flag:
            result.setdefault('plugin',{})['DEV_LOGGER'] = int(flag[1])
    cpuinfo = Path('/proc/cpuinfo')
    if cpuinfo.is_file():
        fields=dict(line.split(':',1) for line in cpuinfo.read_text().split('\n\n',1)[0].splitlines() if ':' in line)
        result['cpu'] = {key.strip():value.strip() for key,value in fields.items()
                         if key.strip() in ('model name','microcode','cpu family','model','stepping')}
    return result


def archive(run, warm, controls, out):
    meta = read(run/'manifest.json')
    rows = list(csv.DictReader((run/'samples.csv').open()))
    nblocks = meta['blocks']
    if meta['arms'] != list(ARMS) or nblocks % len(ARMS) or nblocks < len(ARMS):
        raise ValueError('expected a complete balanced six-arm campaign')
    observed = [(int(r['block']), r['workload'], int(r['input']), r['arm']) for r in rows]
    required = {(b,n,i,a) for b in range(nblocks) for n in WORKLOADS for i in (1,2,3) for a in ARMS}
    if set(observed)!=required or len(observed)!=len(required):
        raise ValueError('missing or repeated trial')
    positions = Counter((r['workload'],r['input'],r['arm'],r['position']) for r in rows)
    if len(positions) != len(WORKLOADS)*3*len(ARMS)**2 or set(positions.values())!={nblocks//len(ARMS)}:
        raise ValueError('arm positions are unbalanced')
    if any(int(row['guest_ns'])<=0 for row in rows):
        raise ValueError('non-positive guest duration')
    qual=read(run/'qualification.json')
    if set(qual)!={f'{n}/{i}/{a}' for n in WORKLOADS for i in (1,2,3) for a in ARMS}:
        raise ValueError('incomplete qualification')
    restores=[]
    for key,q in qual.items():
        n,num,arm=key.split('/')
        if arm not in ('warm','scopt','full'):
            continue
        st=q['restore']; activation=q.get('activation',{})
        if st['all']['attempted']<=0 or (arm=='warm' and (st['guest_hash_checks']<=0 or st['immutable_firmware'])):
            raise ValueError(f'{key}: no restoration evidence')
        restores.append(dict(workload=n,input=num,arm=arm,records_validated=st['records_validated'],
            restored_all=st['all']['attempted'],restored_in_window=st['benchmark']['attempted'],
            guest_hash_checks=st['guest_hash_checks'],trusted_region_activations=activation.get('trusted_region_activations',''),
            v6_link_activations=activation.get('activations','')))
    out.mkdir(parents=True, exist_ok=False)
    for filename in ('samples.csv','qualification.json','host-samples.json','summary.json','manifest.json'):
        shutil.copyfile(run/filename,out/filename)
    shutil.copyfile(controls,out/'controls.csv')
    dump(out/'warm-captures.json',{n:read(warm/n/'capture.json') for n in WORKLOADS})
    spreadsheet(out/'restores.csv',restores)
    dump(out/'build.json',build_facts(meta))
    compiler=[]
    for arm,version in [('scopt','original'),('full','rewritten')]:
        for n in WORKLOADS:
            source=meta['sources'][f'{n}/{version}']
            # The explicit O4 receipt in the validated launch's workload directory
            # links its artifact to the runtime identity and firmware in the manifest.
            root=Path(source['launch_env']['FASTDYN_CONFIG']).parent.parent
            receipt=read(root/'O4-memory.json')
            if receipt['artifact_id'] != source['receipt']:
                raise ValueError(f'{n}/{arm}: compiler receipt changed since measurement')
            passes=receipt['passes']
            native=[p for p in passes if p['pass']=='host-inline']
            whopr=[p for p in passes if p['pass']=='firmware-inline']
            emitted=read(Path(receipt['artifact_dir'])/'compile-receipt.json')
            calls=receipt['chain_memory_bl']['stats']
            compiler.append(dict(workload=n,arm=arm,artifact_id=receipt['artifact_id'],guest_sha256=source['elf_sha256'],
                native_helper_sites=sum(p['stats']['sites_applied'] for p in native),host_inline_rounds=len(native),
                whopr_partitions=max((p['stats']['whopr_partitions'] for p in whopr), default=0),whopr_pass_rounds=len(whopr),
                firmware_regions=emitted['firmware_regions'],public_memory_bl_sites=calls.get('public_sites',0),
                relocated_memory_bl_sites=calls.get('relocated_public_sites',0),
                runtime_helper_catalog=receipt['o4']['helper_spec']['enabled'],
                runtime_helper_catalog_reason=receipt['o4']['helper_spec']['reason']))
    spreadsheet(out/'compiler.csv',compiler)
    results=percentage_rows(rows,nblocks,None,None)
    for name in WORKLOADS:
        results.extend(percentage_rows(rows,nblocks,name,None))
        for case in (1,2,3):
            results.extend(percentage_rows(rows,nblocks,name,case))
    spreadsheet(out/'percentages.csv',results)
    control_data=defaultdict(dict)
    for row in csv.DictReader(controls.open()):
        key = row['workload'],int(row['block'])
        if row['arm'] in control_data[key]:
            raise ValueError('duplicate control observation')
        control_data[key][row['arm']]=int(row['guest_ns'])
    cpairs=(('stock','fork_mps2'),('fork_mps2','fork_generic'),('fork_generic','fastdyn'),('stock','stock_poll'),('stock','fastdyn'))
    evidence=[]
    for n in WORKLOADS:
        ids=sorted(b for name,b in control_data if name==n)
        for base, candidate in cpairs:
            pairs=[(control_data[n,b][base],control_data[n,b][candidate]) for b in ids]
            center,lo,hi=percentiles(pairs)
            evidence.append(dict(workload=n,input=1,blocks=len(ids),baseline=base,candidate=candidate,
                throughput_change_pct=center,ci95_lo_pct=lo,ci95_hi_pct=hi,
                block_throughput_change_sd_pp=statistics.stdev(100*(a/b-1) for a,b in pairs)))
    spreadsheet(out/'control-percentages.csv',evidence)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('run','warm','controls','out'):
        p.add_argument('--'+key,type=Path,required=True)
    args=p.parse_args()
    archive(args.run,args.warm,args.controls,args.out)
