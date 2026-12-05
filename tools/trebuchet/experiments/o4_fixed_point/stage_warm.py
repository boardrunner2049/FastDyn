"""Warm the original release launch on training inputs, with stock FastDyn settings."""
import argparse
import os
from pathlib import Path
import tempfile

from stages import cache_header, dump, fastdyn, prepare, read, sha256_sparse, stable_hash, WORKLOADS
from stock_oracle import report_words


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--launch-root', required=True, type=Path)
    p.add_argument('--corpus', required=True, type=Path)
    p.add_argument('--oracle', required=True, type=Path)
    p.add_argument('--out', required=True, type=Path)
    p.add_argument('--fastdyn-reference', type=Path, help='unmodified fork executable for the raw warm capture')
    p.add_argument('--workloads', nargs='+', choices=WORKLOADS, default=list(WORKLOADS))
    args = p.parse_args()
    ref = read(args.oracle)['workloads']
    args.out.mkdir(exist_ok=True, parents=True)
    env = {k:v for k,v in os.environ.items() if not k.startswith(('QEMU_SC','QEMU_TCG_','QEMU_TB_'))}
    with tempfile.TemporaryDirectory(prefix='warm-seed-') as tmp:
        for name in args.workloads:
            s = prepare(args.launch_root,name,[],False,ref[name],'',reference_qemu=args.fastdyn_reference)
            destination = args.out / name
            destination.mkdir()
            cache = destination/'cache.sc'
            training = {}
            count = []
            for num in (1,2,3):
                inp = args.corpus/f'inputs/train/{name}/train-{num}.bin'
                words = report_words('/usr/bin/qemu-system-arm',s['elf'],inp,name)
                if isinstance(words, dict):
                    words = words['words']
                fastdyn(s,'warm',name,inp,words,Path(tmp),env,False,prime=cache)
                training[inp.name] = stable_hash(inp)
                count.append(cache_header(cache).record_count)
            if min(count) <= 0:
                raise ValueError(f'{name}: zero records generated')
            dump(destination/'capture.json',dict(qemu_sha256=s['qemu_sha256'],plugin_sha256=s['plugin_sha256'],
                elf_sha256=stable_hash(s['elf']),training_inputs=training, cache_sha256=sha256_sparse(cache),
                cache_record_counts=count,direct_bl=False,immutable=False,helper_specialization=False,sealed=False))
            print(f'{name}: {count} records',flush=True)


if __name__ == '__main__':
    main()
