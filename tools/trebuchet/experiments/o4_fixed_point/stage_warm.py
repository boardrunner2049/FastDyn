"""Warm the original release launch on training inputs, with stock FastDyn settings."""
import argparse
import os
from pathlib import Path
import tempfile

from scopt.formats.bundle_v1 import identity_bundle, runtime_identity
from scopt.run.deploy import oracle
from scopt.run.launcher import FASTDYN_SRC, create_run_dir
from stages import cache_header, dump, fastdyn, prepare, read, sha256_sparse, stable_hash, WORKLOADS
from stock_oracle import report_words


def write_deploy_identity(spec, cache, scratch):
    """Bind the ordinary cache to the guest and runtime used to record it."""
    launch = spec['launch']
    config = Path(launch['env_set']['FASTDYN_CONFIG'])
    argv = launch['argv']
    qemu = Path(argv[0])
    plugin = Path(argv[argv.index('--plugin') + 1].split(',', 1)[0])
    rd = create_run_dir(config, scratch, qemu=str(qemu))
    actual = oracle(rd, extra_env={'QEMU_TCG_HELPER_SPECIALIZE': 'off', 'QEMU_TB_DIRECT_BL': 'off'})['argv']
    if (Path(actual[0]).resolve() != qemu.resolve()
            or Path(actual[actual.index('--plugin') + 1].split(',', 1)[0]).resolve() != plugin.resolve()
            or Path(actual[actual.index('-kernel') + 1]).resolve() != spec['elf'].resolve()):
        raise ValueError('ordinary warm deploy oracle differs from the recorded launch')
    bundle = identity_bundle(rd.toml, rd.manifest)
    runtime = runtime_identity(qemu=qemu, plugin=plugin, config_text=rd.toml.read_text(),
                               sc_header=cache_header(cache), fastdyn_src=FASTDYN_SRC)
    if (bundle['image_hash'] != 'sha256:' + stable_hash(spec['elf'])
            or runtime['qemu_sha256'] != 'sha256:' + spec['qemu_sha256']
            or runtime['plugin_sha256'] != 'sha256:' + spec['plugin_sha256']):
        raise ValueError('ordinary warm guest, QEMU or plugin changed during training')
    dump(cache.parent/'bundle.json', bundle)
    dump(cache.parent/'runtime_identity.json', runtime)
    return {'bundle_id': bundle['bundle_id'], 'runtime_identity_id': runtime['runtime_identity_id']}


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
    if os.environ.get('QEMU_SC_STABLE_PLUGIN_LAYOUT') == '1':
        env['QEMU_SC_STABLE_PLUGIN_LAYOUT'] = '1'
    with tempfile.TemporaryDirectory(prefix='warm-seed-') as tmp:
        for name in args.workloads:
            s = prepare(args.launch_root,name,[],False,ref[name],'',reference_qemu=args.fastdyn_reference)
            stable_layout = s['launch']['env_set'].get('QEMU_SC_STABLE_PLUGIN_LAYOUT',
                                                       env.get('QEMU_SC_STABLE_PLUGIN_LAYOUT')) == '1'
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
            identity = write_deploy_identity(s, cache, Path(tmp)/f'identity-{name}')
            dump(destination/'capture.json',dict(qemu_sha256=s['qemu_sha256'],plugin_sha256=s['plugin_sha256'],
                elf_sha256=stable_hash(s['elf']),training_inputs=training, cache_sha256=sha256_sparse(cache),
                cache_record_counts=count,direct_bl=False,immutable=False,helper_specialization=False,sealed=False,
                stable_plugin_layout=stable_layout,**identity))
            print(f'{name}: {count} records',flush=True)


if __name__ == '__main__':
    main()
