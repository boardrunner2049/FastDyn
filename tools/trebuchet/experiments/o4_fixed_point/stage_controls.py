"""Controlled diagnostics for engine, board and timed stock marker observer differences."""
import argparse
import csv
import json
import os
from pathlib import Path
import random
import sys
import tempfile

from stages import dump, fastdyn, prepare, read, stable_hash, WORKLOADS
from freertos_stock import verify_hardware
from freertos_board import INPUT_ADDRESS
from result_schema import schema, stats_mismatches
from stock import run
import stock_window


def generic(launch, elf, inp):
    src = launch['argv']
    return [src[0], '-M', src[src.index('-M')+1], '-cpu', 'cortex-m3', '-m', '8M',
            '-kernel', str(elf), '-global', 'armv7m.init-nsvtor=0',
            '-object', 'memory-backend-ram,id=ram0,size=8M',
            '-global', 'cortexm-soc.ram_baseaddr0=0x20000000',
            '-object', 'memory-backend-ram,id=input,size=1M', '-global', 'cortexm-soc.ram_backend1=input',
            '-global', f'cortexm-soc.ram_baseaddr1={INPUT_ADDRESS:#x}', '-display', 'none', '-serial', 'none',
            '-monitor', 'none', '-device', f'loader,file={inp},addr={INPUT_ADDRESS:#x},force-raw=on']


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--launch-root', type=Path, required=True)
    p.add_argument('--corpus', type=Path, required=True)
    p.add_argument('--oracle', type=Path, required=True)
    p.add_argument('--stock-observer', type=Path, required=True)
    p.add_argument('--fork-observer', type=Path, required=True)
    p.add_argument('--fastdyn-reference', type=Path,
                   help='use this FastDyn QEMU executable for all three fork-dependent arms')
    p.add_argument('--workloads', nargs='+', choices=WORKLOADS, default=list(WORKLOADS))
    p.add_argument('--cpu', type=int, required=True)
    p.add_argument('--blocks', type=int, default=4)
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args()
    os.sched_setaffinity(0, {args.cpu})
    oracle = read(args.oracle)['workloads']
    specs = {n: prepare(args.launch_root,n,[],False,oracle[n],'',reference_qemu=args.fastdyn_reference)
             for n in args.workloads}
    stock = '/usr/bin/qemu-system-arm'
    env = {k:v for k,v in os.environ.items() if not k.startswith(('QEMU_SC','QEMU_TCG_','QEMU_TB_'))}
    first = args.workloads[0]
    spec = specs[first]
    inp = args.corpus/f'inputs/final/{first}/final-1.bin'
    fork = spec['launch']['argv'][0]
    boards = {'stock': stock_window.args(stock,spec['elf'],inp),
              'fork_mps2': stock_window.args(fork,spec['elf'],inp),
              'fork_generic': generic(spec['launch'],spec['elf'],inp)}
    manifest = dict(cpu=args.cpu, blocks=args.blocks, input=1, seed=3912, stock_qemu_sha256=stable_hash(stock),
                    fastdyn_qemu_sha256=stable_hash(fork), fastdyn_plugin_sha256=spec['plugin_sha256'],
                    stock_observer_sha256=stable_hash(args.stock_observer), fork_observer_sha256=stable_hash(args.fork_observer),
                    fastdyn_qemu=fork, oracle_sha256=stable_hash(args.oracle),
                    firmware_sha256={n:stable_hash(s['elf']) for n,s in specs.items()},
                    input_sha256={n:stable_hash(args.corpus/f'inputs/final/{n}/final-1.bin') for n in specs},
                    hardware={k:verify_hardware(v,env) for k,v in boards.items()})
    dump(args.out.with_suffix('.manifest.json'),manifest)
    rng = random.Random(3912)
    with tempfile.TemporaryDirectory() as tmp, args.out.open('x') as csvfile:
        writer = csv.DictWriter(csvfile,fieldnames=['block','workload','input','arm','guest_ns','half_poll_interval_ns','polls'])
        writer.writeheader()
        scratch=Path(tmp)
        times={}
        for b in range(args.blocks):
            work = list(args.workloads)
            rng.shuffle(work)
            for n in work:
                s = specs[n]; case=1
                inp = args.corpus / f'inputs/final/{n}/final-{case}.bin'
                expected = oracle[n]['inputs'][str(case)]['words']
                fork = s['launch']['argv'][0]
                arms = ['stock','fork_mps2','fork_generic','fastdyn','stock_poll']
                rng.shuffle(arms)
                # The existing no-plugin GDB polling control takes one initial
                # breakpoint, then stops occasionally. Seed the poll schedule
                # with a marker measurement. Never include calibration as a sample.
                if n not in times:
                    times[n] = stock_window.measure(stock,args.stock_observer,s['elf'],inp,s['markers'],expected,n,scratch,env)
                for arm in arms:
                    uncertainty = polls = 0
                    if arm == 'stock_poll':
                        sym,layout,_ = schema(n)
                        sample=run(str(s['elf']),str(inp),qemu=stock,expect_ns=times[n],result=(sym,len(layout)))
                        errors=stats_mismatches(sample['stats'],expected,n)
                        if errors:
                            raise ValueError(errors)
                        ns,uncertainty,polls=sample['ns'],sample['uncertainty_ns'],sample['polls']
                    elif arm == 'fastdyn':
                        ns,_,_ = fastdyn(s,'fastdyn',n,inp,expected,scratch,env,False)
                    else:
                        qemu, observer = (stock,args.stock_observer) if arm=='stock' else (fork,args.fork_observer)
                        machine_args = generic(s['launch'],s['elf'],inp) if arm=='fork_generic' else None
                        ns=stock_window.measure(qemu,observer,s['elf'],inp,s['markers'],expected,n,scratch,env,machine_args=machine_args)
                        if arm=='stock':
                            times[n]=ns
                    writer.writerow(dict(block=b,workload=n,input=case,arm=arm,guest_ns=ns,half_poll_interval_ns=uncertainty,polls=polls))
                    csvfile.flush()
            print(f'finished control block {b+1}',flush=True)


if __name__=='__main__':
    main()
