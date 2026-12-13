#!/usr/bin/env python3
"""Build another scopt arm from an existing ordinary.py FreeRTOS capture."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'lib'))
from result_schema import WORKLOADS


def read(path):
    return json.loads(path.read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--workload', action='append', choices=WORKLOADS, required=True)
    parser.add_argument('--arm', required=True, help='new result/store name')
    parser.add_argument('--pipeline', default='O4-emu', help='packaged name or pipeline TOML')
    parser.add_argument('--site-profile-arm', help='reuse this arm\'s measured helper counts')
    parser.add_argument('extra', nargs=argparse.REMAINDER, help='additional scopt optimize options after --')
    args = parser.parse_args()
    if not args.arm or args.arm in ('.', '..') or Path(args.arm).name != args.arm:
        parser.error('--arm must be a single directory name')
    root = args.root.resolve(strict=True)
    repo = Path(__file__).resolve().parents[4]
    env = dict(os.environ, SCOPT_ENVLAYOUT_PATH=str(root / 'envlayouts'),
               QEMU_TB_DIRECT_BL='on', PATH=str(Path(sys.executable).parent) + ':' + os.environ['PATH'])
    pipeline = Path(args.pipeline).resolve() if Path(args.pipeline).is_file() else args.pipeline
    extra = args.extra[1:] if args.extra[:1] == ['--'] else args.extra
    for name in args.workload:
        w = root / name
        launch_file = w / 'launch/launch.json'
        launch = read(launch_file)
        prep = Path(launch['env_set']['FASTDYN_CONFIG']).parent
        argv = launch['argv']
        qemu = Path(argv[0])
        firmware = Path(argv[argv.index('-kernel') + 1])
        identity_file = w / 'runtime-v2.json'
        identity = read(identity_file)
        with qemu.open('rb') as image:
            digest = hashlib.file_digest(image, 'sha256').hexdigest()
        if identity['qemu_sha256'] != 'sha256:' + digest:
            raise ValueError(f'{name}: captured QEMU identity differs from the launch executable')
        profile = w / 'profile/merged.profile.json'
        snapshot_id = read(profile)['snapshot_id'].removeprefix('sha256:')
        # Older capture directories added the admission-bound identity in a second store.
        snapshots = [w / store / 'snapshots' / snapshot_id for store in ('store', 'store-admission')]
        snapshot = next((s for s in snapshots if s.is_dir() and read(s / 'runtime_identity.json') == identity), None)
        if snapshot is None:
            raise ValueError(f'{name}: missing profile-matched snapshot with the captured runtime identity')
        store = w / args.arm
        receipt = w / (args.arm + '.json')
        if receipt.exists() or store.exists():
            raise FileExistsError(f'{name}: choose a fresh --arm for this compilation: {args.arm}')
        command = [sys.executable, '-m', 'scopt', 'optimize', snapshot, '--pipeline', pipeline,
                   '--profile', profile, '--store', store, '--qemu', qemu, '--v6-exe', digest,
                   '--v7-trusted-exe', digest, '--v7-member-skip-exe', digest,
                   '--runtime-identity', identity_file, '--prep', prep, '--elf', firmware, '--json']
        if args.site_profile_arm:
            counts = list((w / args.site_profile_arm).glob('helper-pgo-*/calls.json'))
            if len(counts) != 1:
                raise ValueError(f'{name}/{args.site_profile_arm}: expected exactly one helper site profile')
            command += ['--helper-site-profile', counts[0]]
        else:
            command += ['--pgo-launch', launch_file]
        command = list(map(str, [*command, *extra]))
        (w / (args.arm + '.command.json')).write_text(json.dumps(command, indent=2) + '\n')
        with receipt.open('x') as out, (w / (args.arm + '.err')).open('w') as err:
            subprocess.run(command, cwd=repo, env=env, stdout=out, stderr=err, check=True)
        result = read(receipt)
        if result.get('status') != 'published':
            raise ValueError(f'{name}/{args.arm}: compiler did not publish an artifact')
        print(name, result['artifact_id'], flush=True)


if __name__ == '__main__':
    main()
