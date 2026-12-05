"""Isolate first-use guest-code verification on original, ROM-backed FreeRTOS translations."""
import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path
import random
import re
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from scopt.canon import fnv1a64
from scopt.formats.sc_records import read_sc, sha256_sparse
from stages import dump, fastdyn, host_sample, prepare, read, stable_hash
from freertos_stock import qemu_args
from stage_tables import percentiles, spreadsheet

WORKLOADS = ('compute', 'fwbench', 'libbench')
ARMS = ('fastdyn', 'warm', 'warm_immutable')
CONTRASTS = (('fastdyn', 'warm'), ('warm', 'warm_immutable'), ('fastdyn', 'warm_immutable'))


def check_rom(spec, inp):
    """Verify every record's guest bytes against this ELF in the realized flash ROM."""
    argv = qemu_args(spec['launch']['argv'][0], spec['elf'], inp, optimized=True)
    cmds = [{'execute': 'qmp_capabilities'}]
    cmds.extend({'execute': 'human-monitor-command', 'arguments': {'command-line': 'info ' + table}}
                for table in ('ramblock', 'mtree'))
    cmds.append({'execute': 'quit'})
    result = subprocess.run([*argv, '-S', '-qmp', 'stdio'],
                            input=''.join(json.dumps(c) + '\n' for c in cmds),
                            capture_output=True, text=True, timeout=20, check=True)
    tables = [json.loads(line).get('return') for line in result.stdout.splitlines() if line.startswith('{')]
    ram, mtree = [t for t in tables if isinstance(t, str)]
    block = re.search(r'(?m)^\s*generic_flash\s+\d+\s+KiB\s+(0x[\da-f]+)\s+.*?\s+ro\s*$', ram)
    mapping = re.search(r'([0-9a-f]+)-([0-9a-f]+) \(prio 0, rom\): generic_flash', mtree)
    if not (block and mapping):
        raise ValueError('Could not identify the read-only generic_flash RAMBlock and physical mapping')
    offset = int(block[1], 16)
    rom_start, rom_end = [int(v, 16) for v in mapping.groups()]
    with spec['elf'].open('rb') as stream:
        section = ELFFile(stream).get_section_by_name('.text')
        start, data = section['sh_addr'], section.data()
        if section['sh_flags'] & 7 != 6 or not rom_start <= start < start + len(data) <= rom_end + 1:
            raise ValueError('Executable ELF section is outside read-only guest flash')
    cache = read_sc(spec['files']['warm'], strict=True)
    page_size = 1 << cache.header.target_page_bits
    for record in cache.records:
        pc = record.page_addr0 - offset + rom_start
        end = pc + record.guest_size
        if not start <= pc < end <= start + len(data):
            raise ValueError(f'cached translation outside executable guest text at {pc:#x}')
        if record.page_addr1 != 2**64 - 1 and record.page_addr1 != (record.page_addr0 // page_size + 1) * page_size:
            raise ValueError('noncontiguous cross-page translation')
        if fnv1a64(data[pc-start:end-start]) != record.guest_hash:
            raise ValueError(f'cached guest bytes differ from the original ELF at {pc:#x}')
    return dict(rom_start=rom_start, rom_end_inclusive=rom_end, ramblock_offset=offset,
                text_start=start, text_end=start+len(data), records=len(cache.records),
                guest_bytes_across_records=sum(r.guest_size for r in cache.records))


def summarize(rows, blocks):
    table = []
    for workload in ('all', *WORKLOADS):
        cases = ('all',) if workload == 'all' else ('all', 1, 2, 3)
        for case in cases:
            selection = [r for r in rows if (workload == 'all' or r['workload'] == workload)
                         and (case == 'all' or r['input'] == case)]
            sums = Counter()
            for r in selection:
                sums[r['block'], r['arm']] += r['guest_ns']
            for baseline, candidate in CONTRASTS:
                pairs = [(sums[b, baseline], sums[b, candidate]) for b in range(blocks)]
                change, lo, hi = percentiles(pairs)
                table.append(dict(workload=workload, input=case, baseline=baseline, candidate=candidate,
                                  blocks=blocks, matched_windows=len(selection)//3,
                                  throughput_change_pct=change, ci95_lo_pct=lo, ci95_hi_pct=hi))
    return table


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('root', 'warm-root', 'pinned-qemu', 'oracle', 'out'):
        parser.add_argument('--'+key, required=True, type=Path)
    parser.add_argument('--cpu', type=int, required=True)
    parser.add_argument('--blocks', type=int, default=6)
    args = parser.parse_args()
    if args.blocks < 6 or args.blocks % 6:
        parser.error('use a positive multiple of six blocks for position and direction balance')
    args.out.mkdir(parents=True, exist_ok=False)
    os.sched_setaffinity(0, {args.cpu})
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(('QEMU_SC', 'QEMU_TCG_', 'QEMU_TB_'))}
    oracle = read(args.oracle)['workloads']
    seed = 3211
    manifest = dict(blocks=args.blocks, cpu=args.cpu, seed=seed, arms=ARMS,
                    pin_qemu_sha256=stable_hash(args.pinned_qemu), oracle_sha256=stable_hash(args.oracle),
                    direct_bl=False, trusted=False, sealed=False, timing_counters=False,
                    bypass_environment={'QEMU_SC_IMMUTABLE_FIRMWARE':'1'}, workloads={})
    specs, inputs, qual = {}, {}, {}
    for n in WORKLOADS:
        s = prepare(args.root, n, ['warm'], False, oracle[n], '', args.warm_root, args.pinned_qemu)
        if any(k.startswith('QEMU_SC') for k in s['launch']['env_set']):
            raise ValueError(f'{n}: launch overrides guest verification policy')
        s['files']['warm_immutable'] = s['files']['warm']
        specs[n] = s
        hashes = {}
        for case in (1, 2, 3):
            inp = args.root/f'inputs/final/{n}/final-{case}.bin'
            ref = oracle[n]['inputs'][str(case)]
            hashes[str(case)] = stable_hash(inp)
            if hashes[str(case)] != ref['sha256']:
                raise ValueError(f'unrecognized input {inp}')
            inputs[n,case] = inp, ref['words']
        manifest['workloads'][n] = dict(elf_sha256=stable_hash(s['elf']), plugin_sha256=s['plugin_sha256'],
            markers=s['markers'], cache_sha256=s['sha256']['warm'], input_sha256=hashes,
            flash_check=check_rom(s, inputs[n,1][0]))
    dump(args.out/'manifest.json', manifest)
    rng = random.Random(seed)
    order = {key:rng.sample(ARMS, len(ARMS)) for key in inputs}
    rows = []
    with tempfile.TemporaryDirectory(prefix='treb-warm-verify-') as tmp, (args.out/'samples.csv').open('x') as stream:
        def run(key, arm, qualification):
            n, _ = key
            env = dict(base_env)
            if arm == 'warm_immutable':
                env['QEMU_SC_IMMUTABLE_FIRMWARE'] = '1'
            return fastdyn(specs[n], arm, n, *inputs[key], Path(tmp), env, qualification)
        for key in inputs:
            for arm in ARMS:
                _, _, evidence = run(key, arm, True)
                if arm != 'fastdyn':
                    st = evidence['restore']
                    immutable = arm == 'warm_immutable'
                    if (st['immutable_firmware'] != immutable or (st['guest_hash_checks'] == 0) != immutable
                        or st['benchmark']['attempted'] <= 0):
                        raise ValueError(f'{key}/{arm}: incorrect hash or restoration counters')
                    qual[f'{key[0]}/{key[1]}/{arm}'] = st
            print(f'qualified {key}', flush=True)
        dump(args.out/'qualification.json', qual)
        writer = csv.DictWriter(stream, fieldnames=('block','workload','input','position','arm','guest_ns','process_wall_ns'))
        writer.writeheader()
        host = [host_sample(args.cpu)]
        for b in range(args.blocks):
            cases = list(inputs)
            rng.shuffle(cases)
            for key in cases:
                arms = order[key] if b//3 % 2 == 0 else order[key][::-1]
                arms = arms[b%3:] + arms[:b%3]
                for pos,arm in enumerate(arms):
                    ns,wall,_ = run(key, arm, False)
                    row = dict(block=b, workload=key[0], input=key[1], position=pos, arm=arm,
                               guest_ns=ns, process_wall_ns=wall)
                    writer.writerow(row)
                    rows.append(row)
                stream.flush()
            host.append(host_sample(args.cpu))
            dump(args.out/'host-samples.json', host)
            print(f'finished block {b+1}', flush=True)
    if any(sha256_sparse(specs[n]['files']['warm']) != specs[n]['sha256']['warm'] for n in WORKLOADS):
        raise ValueError('original cache changed during the diagnostic')
    spreadsheet(args.out/'contrasts.csv', summarize(rows, args.blocks))


if __name__ == '__main__':
    main()
