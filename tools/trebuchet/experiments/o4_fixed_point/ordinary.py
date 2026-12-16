#!/usr/bin/env python3
"""Prepare ordinary icount-off FreeRTOS captures and matched optimizer arms.

Use the firmware/input corpus built by prepare.py's documented fixture commands.
Generated firmware, RAM, profiles and caches remain under --work, outside Git.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from scopt.helper_spec import HelperSpec

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'lib'))
from result_schema import WORKLOADS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--qemu', type=Path, required=True)
    parser.add_argument('--workload', action='append', choices=WORKLOADS,
                        help='repeat to select workloads; defaults to compute and kernbench')
    parser.add_argument('--guest-elf', type=Path,
                        help='capture this rewritten guest using the selected workload inputs')
    parser.add_argument('--plugin', type=Path, help='FastDyn native plugin used for capture and replay')
    parser.add_argument('--capture-only', action='store_true',
                        help='stop after warm capture and training profile for use with recompile.py')
    parser.add_argument('--baseline-pipeline', type=Path,
                        help='control pipeline TOML with hot helper profiling for the comparison')
    args = parser.parse_args()
    if args.guest_elf and len(args.workload or []) != 1:
        parser.error('--guest-elf requires exactly one --workload')
    if not args.capture_only and not (args.baseline_pipeline and args.baseline_pipeline.is_file()):
        parser.error('provide --baseline-pipeline FILE to build the optimizer arms')
    repo = Path(__file__).resolve().parents[4]
    work, corpus, qemu = args.work.resolve(), args.corpus.resolve(), args.qemu.resolve(strict=True)
    work.mkdir(parents=True, exist_ok=False)
    sha = hashlib.sha256(qemu.read_bytes()).hexdigest()
    env = dict(os.environ, PATH=str(Path(sys.executable).parent) + ':' + os.environ['PATH'],
               SCOPT_ENVLAYOUT_PATH=str(work/'envlayouts'),
               PYTHONDONTWRITEBYTECODE='1')
    generic_env = HelperSpec(False, 'generic_capture').env
    env.update(generic_env)
    sc = [sys.executable, '-m', 'scopt']
    sequence = 0

    def run(command, **kwargs):
        nonlocal sequence
        sequence += 1
        command = list(map(str, command))
        (work/f'command-{sequence:03}.json').write_text(json.dumps(command, indent=2)+'\n')
        subprocess.run(command, env=env, cwd=repo, check=True, **kwargs)

    (work/'envlayouts').mkdir()
    shutil.copytree(corpus/'inputs', work/'inputs')
    run([*sc, 'envlayout', 'produce', '--exe', qemu, '--out', work/'envlayouts'/f'{sha}.json'])
    if not args.capture_only:
        # Preserve the exact control settings alongside its captures and receipts.
        baseline = work/'baseline.toml'
        shutil.copyfile(args.baseline_pipeline, baseline)
    for name in args.workload or ('compute', 'kernbench'):
        w = work/name
        w.mkdir()
        elf = (args.guest_elf or corpus/name/'fw/O0/RTOSDemo.out').resolve(strict=True)
        cfg, prep = work/f'{name}.toml', w/'capture'
        gen_env = dict(env, TREBUCHET_FASTDYN=str(repo), TREBUCHET_QEMU=str(qemu),
                       TREBUCHET_WORK=str(work))
        generate = [sys.executable, str(repo/'tools/trebuchet/lib/gen_toml.py'), str(elf), str(cfg), name]
        if args.plugin:
            generate.extend(['--plugin', str(args.plugin.resolve(strict=True))])
        subprocess.run(generate, env=gen_env, cwd=repo, check=True)
        cfg.write_text('\n'.join(line for line in cfg.read_text().splitlines()
                                 if not line.startswith('icount ='))+'\n')
        training = [work/f'inputs/train/{name}/train-{i}.bin' for i in range(1, 4)]
        capture_input = training[0]
        if name == 'compute':
            capture_input = w/'capture-coverage.bin'
            run([sys.executable, repo/'tools/trebuchet/firmware/compute/gen_inputs.py',
                 '--capture-coverage-input', capture_input, '--training-input', training[0]])
        run([*sc, 'prepare', '-O4', '-c', cfg, '--out', prep, '--qemu', qemu, '--no-oracle',
             '--inputs', capture_input])
        from scopt.run.launcher import create_run_dir
        from scopt.run.deploy import oracle
        oracle(create_run_dir(prep/'run.toml', w/'oracle', qemu=str(qemu)),
               timeout_s=60, extra_env=generic_env)
        run([*sc, 'bundle', 'identity', '-c', prep/'run.toml', '--manifest',
             prep/f'cache/{name}.sc.fastdyn.json', '--out', w/'bundle.json'])
        run([*sc, 'bundle', 'runtime-identity', '--run-dir', w/'oracle', '--sc',
             prep/f'cache/{name}.sc', '--scm', prep/'capture.scm', '--out', w/'runtime.json'])
        def import_to(store, runtime):
            run([*sc, 'import', prep, '--scm', prep/'capture.scm', '--bundle', w/'bundle.json',
                 '--runtime-identity', runtime, '--store', store, '--no-progress'])
            return next((store/'snapshots').iterdir())
        initial = import_to(w/'bootstrap', w/'runtime.json')
        run([*sc, 'admission', 'identity', '--snapshot', initial, '--config', prep/'run.toml',
             '--out', w/'runtime-v2.json'])
        snap = import_to(w/'store', w/'runtime-v2.json')
        run([Path(sys.executable).parent/'fastdyn', 'compile-launch', '-c', prep/'run.toml',
             '-o', w/'launch', '--no-build-fmu'])
        # Helper PGO uses the original training distribution, without the extra coverage frame.
        bank = w/'launch/ram/input.ram'
        size = bank.stat().st_size
        if training[0].stat().st_size > size:
            raise ValueError(f'{name}: training input exceeds the compiled launch bank')
        with bank.open('wb') as dest, training[0].open('rb') as src:
            shutil.copyfileobj(src, dest)
            dest.truncate(size)
        launch = w/'launch/launch.json'
        doc = json.loads(launch.read_text())
        doc['env_set'].update(generic_env)
        if env.get('QEMU_SC_STABLE_PLUGIN_LAYOUT') == '1':
            doc['env_set']['QEMU_SC_STABLE_PLUGIN_LAYOUT'] = '1'
        doc['helper_pgo_runtime'] = 'ordinary'
        doc['helper_pgo_oracle'] = {'completion_pattern': rf'^\[BENCH\]\[{name}\]'}
        launch.write_text(json.dumps(doc, indent=2)+'\n')
        symbols = subprocess.check_output(['arm-none-eabi-nm', str(elf)], text=True)
        marker = next(int(line.split()[0], 16) & ~1 for line in symbols.splitlines()
                      if line.endswith(' vComputeWindowStart'))
        command = [*sc, 'profile', 'run', '-c', prep/'run.toml', '--snapshot', snap,
                   '--qemu', qemu, '--phase', f'steady@{marker:#x}', '--out', w/'profile']
        for path in training:
            command += ['--inputs', path]
        run(command)
        if args.capture_only:
            continue
        for arm, pipeline, extra in (
            ('baseline', baseline, []), ('iterative', 'O4', []),
            ('memory', 'O4', ['--chain-memory-bl'])):
            command = [*sc, 'optimize', snap, '--pipeline', pipeline, '--profile',
                       w/'profile/merged.profile.json', '--store', w/arm, '--qemu', qemu,
                       '--v6-exe', sha, '--v7-trusted-exe', sha, '--v7-member-skip-exe', sha,
                       '--runtime-identity', w/'runtime-v2.json', '--prep', prep,
                       '--elf', elf, '--json', *extra]
            command += (['--pgo-launch', launch] if arm == 'baseline' else
                        ['--helper-site-profile', next((w/'baseline').glob('helper-pgo-*/calls.json'))])
            with (w/f'{arm}.json').open('w') as out, (w/f'{arm}.err').open('w') as err:
                run(command, stdout=out, stderr=err)


if __name__ == '__main__':
    main()
