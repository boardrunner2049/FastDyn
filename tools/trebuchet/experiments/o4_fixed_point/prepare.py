#!/usr/bin/env python3
"""Regenerate FreeRTOS firmware, sealed captures, profiles and both O4 artifacts.

All intermediate products stay in --work. Requires the repository's FreeRTOS
build tools, a matching QEMU with v7/member-skip support, and an installed scopt.
The QEMU capability flags are explicit user attestations; use the pinned fork.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--work', type=Path, required=True)
    p.add_argument('--qemu', type=Path, required=True)
    p.add_argument('--workload', action='append', choices=['compute', 'kernbench'], required=True)
    p.add_argument('--baseline', required=True, help='baseline pipeline name or TOML path')
    p.add_argument('--candidate', default='O4-emu', help='candidate pipeline name or TOML path')
    args = p.parse_args()
    def pipeline(spec):
        path = Path(spec)
        return str(path.resolve()) if path.is_file() else spec

    baseline, candidate = pipeline(args.baseline), pipeline(args.candidate)
    if baseline == candidate:
        p.error('choose two distinct pipelines')
    repo = Path(__file__).resolve().parents[4]
    work, qemu = args.work.resolve(), args.qemu.resolve(strict=True)
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PATH=str(Path(sys.executable).parent) + ':' + os.environ['PATH'],
               TREBUCHET_WORK=str(work), TREBUCHET_FASTDYN=str(repo), TREBUCHET_QEMU=str(qemu),
               SCOPT_ENVLAYOUT_PATH=str(work/'envlayouts'))
    scopt = [sys.executable, '-m', 'scopt']
    seq = 0

    def run(cmd, **kwargs):
        nonlocal seq
        seq += 1
        with (work/f'command-{seq:03}.json').open('w') as f: json.dump([str(x) for x in cmd], f, indent=2)
        subprocess.run([str(x) for x in cmd], env=kwargs.pop('env', env), cwd=repo, check=True, **kwargs)

    run([repo/'tools/trebuchet/trebuchet.sh', 'fixture', 'firmware'])
    sha = hashlib.file_digest(qemu.open('rb'), 'sha256').hexdigest()
    (work/'envlayouts').mkdir(exist_ok=True)
    run([*scopt, 'envlayout', 'produce', '--exe', qemu, '--out', work/'envlayouts'/f'{sha}.json'])
    for name in args.workload:
        w = work/name; elf = w/'fw/O0/RTOSDemo.out'; cfg = work/f'{name}.toml'; prep=w/'sealed'
        run([repo/'tools/trebuchet/trebuchet.sh', 'fixture', 'build'], env=dict(env,TREBUCHET_WORKLOAD=name))
        run([sys.executable, repo/'tools/trebuchet/lib/gen_toml.py', elf, cfg, name])
        cfg.write_text('\n'.join(l for l in cfg.read_text().splitlines() if not l.startswith('icount ='))+'\n')
        cmd=[sys.executable, repo/'tools/scopt/scripts/prepare_sealed_firmware.py', '--config',cfg,
             '--out',prep,'--qemu',qemu,'--trust-user-no-recovery']
        for i in range(1,4):cmd+=['--input',work/f'inputs/train/{name}/train-{i}.bin']
        run(cmd)
        from scopt.run.launcher import create_run_dir
        from scopt.run.deploy import oracle
        rd=create_run_dir(prep/'run.toml',w/'oracle',qemu=str(qemu))
        oracle(rd,timeout_s=60)
        run([*scopt,'bundle','identity','-c',prep/'run.toml','--manifest',prep/f'cache/{name}.sc.fastdyn.json','--out',w/'bundle.json'])
        run([*scopt,'bundle','runtime-identity','--run-dir',w/'oracle','--sc',prep/f'cache/{name}.sc',
             '--scm',prep/'capture.scm','--out',w/'runtime.json'])
        run([*scopt,'import',prep,'--bundle',w/'bundle.json','--runtime-identity',w/'runtime.json',
             '--store',w/'store','--no-progress'])
        snap=next((w/'store/snapshots').iterdir())
        run([*scopt,'admission','identity','--snapshot',snap,'--config',prep/'run.toml','--out',w/'runtime-v2.json'])
        run([Path(sys.executable).parent/'fastdyn','compile-launch','-c',prep/'run.toml','-o',w/'launch','--no-build-fmu'])
        launch=w/'launch/launch.json';d=json.loads(launch.read_text())
        d['helper_pgo_oracle']={'completion_pattern':rf'^\[BENCH\]\[{name}\]'}
        launch.write_text(json.dumps(d,indent=2)+'\n')
        symbols=subprocess.check_output(['arm-none-eabi-nm',str(elf)],text=True)
        marker=next(int(line.split()[0],16)&~1 for line in symbols.splitlines() if line.endswith(' vComputeWindowStart'))
        cmd=[*scopt,'profile','run','-c',prep/'run.toml','--snapshot',snap,'--qemu',qemu,
             '--sealed','--trusted','--phase',f'steady@{marker:#x}','--out',w/'profile']
        for i in range(1,4):cmd+=['--inputs',work/f'inputs/train/{name}/train-{i}.bin']
        run(cmd)
        for arm, spec in (('baseline', baseline), ('candidate', candidate)):
            cmd=[*scopt,'optimize',snap,'--pipeline',spec,'--profile',w/'profile/merged.profile.json',
                 '--store',w/arm,'--qemu',qemu,'--v6-exe',sha,'--v7-trusted-exe',sha,
                 '--v7-member-skip-exe',sha,'--runtime-identity',w/'runtime-v2.json',
                 '--prep',prep,'--elf',elf,'--json']
            if arm=='baseline':cmd+=['--pgo-launch',launch]
            else:cmd+=['--helper-site-profile',next((w/'baseline').glob('helper-pgo-*/calls.json'))]
            with (w/(arm+'.json')).open('w') as out, (w/(arm+'.err')).open('w') as err:
                run(cmd,stdout=out,stderr=err)


if __name__=='__main__':
    main()
