#!/usr/bin/env python3
"""Capture and profile the standalone semihosting Packet ELF for full-O4 replay."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from scopt.formats.bundle_v1 import (admission_facts, extend_runtime_identity, identity_bundle,
                                    run_info_fields, runtime_identity)
from scopt.formats.envlayout_v1 import find_envlayout
from scopt.formats.sc_records import read_sc
from scopt.formats.scm_v1 import read_scm
from scopt.formats.sealed_firmware import executable_ranges, range_argument, verify
from scopt.helper_spec import HELPER_SPEC_ENV, captured_helper_spec
from scopt.importer.import_cache import import_snapshot
from scopt.run.helper_pgo import collect
from replay import CPU, INPUT_ADDRESS, digest, run, save


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--elf', type=Path, required=True)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--train', type=Path, nargs='+', required=True)
    parser.add_argument('--ordinary-warm', action='store_true',
                        help='also train ordinary.sc on the same firmware with default FastDyn settings')
    parser.add_argument('--out', type=Path, required=True, help='new output directory')
    args = parser.parse_args()
    qemu = args.qemu.resolve(strict=True)
    elf = args.elf.resolve(strict=True)
    inputs = [p.resolve(strict=True) for p in args.train]
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    prep = out / 'sealed'
    cache = prep / 'cache/fw.sc'
    cache.parent.mkdir(parents=True)
    trace, scm = prep / 'sealed.trace', prep / 'capture.scm'
    base_env = {k: v for k, v in os.environ.items() if not k.startswith('QEMU_SC')}
    argv = [str(qemu), '-M', 'cortexm,memory-backend=ram0', '-cpu', CPU, '-m', '8M',
            '-object', 'memory-backend-ram,id=ram0,size=8M', '-global', 'cortexm-soc.ram_baseaddr0=0x20000000',
            '-object', 'memory-backend-ram,id=input,size=1M', '-global', 'cortexm-soc.ram_backend1=input',
            '-global', f'cortexm-soc.ram_baseaddr1={INPUT_ADDRESS:#x}', '-kernel', str(elf), '-nographic',
            '-monitor', 'none', '-serial', 'none', '-semihosting', '-accel',
            f'tcg,thread=single,tb-size=32,supercache={cache}', '-device', '']

    def command(path, *, target=cache):
        cmd = [*argv[:-1], f'loader,file={path},addr={INPUT_ADDRESS:#x},force-raw=on']
        accel = cmd.index('-accel') + 1
        cmd[accel] = cmd[accel].split(',supercache=')[0] + f',supercache={target}'
        return cmd

    if args.ordinary_warm:
        ordinary = out / 'ordinary.sc'
        for path in inputs:
            run(command(path, target=ordinary), out, dict(base_env, QEMU_TCG_HELPER_SPECIALIZE='off'))

    run(command(inputs[0]), out, dict(base_env, QEMU_SC_CAPTURE=str(scm), QEMU_SCOPT_SEALED_TRACE=str(trace),
                                      QEMU_SCOPT_SEALED_RANGES=range_argument(executable_ranges(elf))))
    save(prep / 'sealed-firmware.json', verify(elf, trace, cache, qemu))
    config_path = prep / 'run.toml'
    config = f'''[Machine]
platform="generic-cortexm"
qemu_path={json.dumps(str(qemu))}
supercache="cache/fw.sc"
supercache_flat=false
[[CPU.cpu0]]
arch="arm"
machine="cortexm"
cpu="cortex-m3"
binary={json.dumps(str(elf))}
init_nsvtor="0x0"
[Memory.main]
id="ram0"
base_address="0x20000000"
memory_size="8M"
memory_type="SRAM"
backend="ram"
[[Memory.input]]
id="input"
index=1
base_address="0x21000000"
memory_size="1M"
memory_type="SRAM"
backend="ram"
'''
    config_path.write_text(config)
    globals_ = [argv[i+1] for i, arg in enumerate(argv) if arg == '-global']
    settings = dict(platform='generic-cortexm', cpus=[dict(arch='arm', machine='cortexm', cpu=CPU,
                    init_nsvtor='0x0')], icount='', log_options='none', globals=globals_,
                    plugin_options=[], supercache_flat=False)

    def stamp(path):
        st = path.stat()
        return dict(path=str(path), size=st.st_size, mtime_ns=st.st_mtime_ns)

    capture_inputs = dict(version=1, settings=settings, content_files={},
                          native_files=dict(firmware=stamp(elf), qemu=stamp(qemu), plugin=None))
    signed = json.dumps(capture_inputs, sort_keys=True, separators=(',', ':')).encode()
    manifest = dict(version=1, inputs=capture_inputs, fingerprint=hashlib.sha256(signed).hexdigest())
    manifest_path = cache.with_suffix('.sc.fastdyn.json')
    save(manifest_path, manifest)
    bundle = identity_bundle(config_path, manifest)
    bundle_path, runtime_path = out / 'bundle.json', out / 'runtime.json'
    save(bundle_path, bundle)
    run_info = read_scm(scm).run_info
    runtime = runtime_identity(qemu=qemu, plugin=None, config_text=config, sc_header=read_sc(cache).header,
                               run_info=run_info_fields(run_info))
    layout = find_envlayout(runtime['qemu_sha256'])
    if layout is None:
        raise ValueError(f'produce an environment layout for {qemu} and set SCOPT_ENVLAYOUT_PATH')
    admission = admission_facts(manifest=manifest, qemu_sha256=runtime['qemu_sha256'],
                                envlayout=layout, config_text=config, virtuals_text='')
    save(runtime_path, extend_runtime_identity(runtime, admission))
    imported = import_snapshot(sc=str(cache), scms=[str(scm)], manifest=str(manifest_path),
                               bundle=str(bundle_path), runtime_identity=str(runtime_path),
                               firmware=str(elf), store=str(out / 'store'))
    snapshot = Path(imported.store_dir)
    (out / 'snapshot').write_text(str(snapshot) + '\n')
    launch = prep / 'launch.json'
    save(launch, dict(schema='fastdyn.compiled-launch/1', argv=command(inputs[0]), cwd=str(out),
                      env_set={HELPER_SPEC_ENV: "on" if captured_helper_spec(run_info) else "off"},
                      reset_files=[], disable_aslr=True,
                      helper_pgo_oracle=dict(output_pattern='^[0-9a-f]{128}$', completion_pattern='^DONE$')))
    symbols = subprocess.check_output(['arm-none-eabi-nm', elf], text=True)
    markers = {words[2]: int(words[0], 16) & ~1 for line in symbols.splitlines()
               if len(words := line.split()) == 3 and words[2] in ('vComputeWindowStart', 'vComputeDone')}
    phase = f"steady@{markers['vComputeWindowStart']:#x},end@{markers['vComputeDone']:#x}"
    profiles = []
    for i, path in enumerate(inputs):
        raw, profile = out / f'train-{i+1}.qprof', out / f'train-{i+1}.json'
        run(command(path), out, dict(base_env, QEMU_SC_SEALED='1', QEMU_SC_TRUSTED='1',
                                     QEMU_SC_PROFILE=str(raw), QEMU_SC_PROFILE_PHASES=phase))
        subprocess.run([sys.executable, '-m', 'scopt', 'profile', 'ingest', raw, '--staged-sc', cache,
                        '--snapshot', snapshot, '--bundle-id', bundle['bundle_id'], '--contract-id',
                        bundle['contract_id'], '--runtime-identity', runtime_path, '--input',
                        f'train:{path}', '--out', profile], check=True)
        profiles.append(profile)
    subprocess.run([sys.executable, '-m', 'scopt', 'profile', 'merge', *profiles, '--out',
                    out / 'merged.json'], check=True)
    collect(snapshot, launch, out / 'calls.json', trusted=True)
    save(out / 'training.json', dict(qemu_sha256=digest(qemu), firmware_sha256=digest(elf),
                                    inputs={str(p): digest(p) for p in inputs}, phase=phase))


if __name__ == '__main__':
    main()
