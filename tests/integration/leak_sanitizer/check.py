"""Real firmware detection, retained roots, replay, isolation, and incomplete capture."""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

from replay_evidence import verify as verify_replay_evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=lambda s: Path(s).resolve())
    parser.add_argument('--kernel', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    spec = importlib.util.spec_from_file_location('leak_scanner', 'virtuals/leak_sanitizer/host/scanner.py')
    scanner = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = scanner
    spec.loader.exec_module(scanner)
    introduced = args.output / 'introduced.elf'
    subprocess.run(['bash', 'tests/integration/heap_sanitizer/build-queue.sh', str(args.kernel),
                    str(introduced), 'introduced-leak'], check=True)
    instances = set()
    for side in ('left', 'right'):
        for fixture in ('baseline', 'introduced', 'bins', 'incomplete'):
            config = Path(f'configs/leak_sanitizer/{side}.toml').read_text()
            config = config.replace('save_all_snapshots = false', 'save_all_snapshots = true')
            if fixture == 'introduced':
                config = config.replace('tests/binaries/heap_sanitizer/queue_workload.elf', str(introduced))
            if fixture == 'bins':
                config = config.replace('[CPU.cpu0.plugins.leak_sanitizer]',
                    'preallocate = [{size = 4096, count = 128}]\n\n[CPU.cpu0.plugins.leak_sanitizer]')
            if fixture == 'incomplete':
                config = config.replace('snapshot_bytes = 1048576', 'snapshot_bytes = 1024')
            name = f'{side}-{fixture}'
            config = config.replace('[Machine]', f'[Machine]\nsupercache = "{args.output / (name + ".sc")}"\nsupercache_flat = true')
            cfg = args.output / f'{name}.toml'
            cfg.write_text(config)
            for attempt in range(2 if fixture != 'incomplete' else 1):
                work = args.output / f'{name}-{attempt}'
                with (args.output / f'{name}-{attempt}.log').open('w') as log:
                    proc = subprocess.run(['fastdyn', '-q', 'run', '-c', cfg, '-o', work],
                                          stdout=log, stderr=log, timeout=40)
                artifacts = work / 'run-artifacts/leak_sanitizer'
                manifest = json.loads((artifacts / 'manifest.json').read_text())
                results = [json.loads(x) for x in (artifacts / 'results.jsonl').read_text().splitlines()]
                assert len(results) == 2, results
                assert (proc.returncode == 0) == (fixture != 'incomplete'), (name, proc.returncode)
                assert (manifest['status'] == 'completed') == (fixture != 'incomplete'), manifest
                instance = results[0]['instance']
                assert instance not in instances
                instances.add(instance)
                for result in results:
                    expected = 2 if fixture == 'introduced' else 0
                    assert len(result['candidates']) == expected, result
                    if fixture == 'incomplete':
                        assert result['status'] == 'analysis_incomplete'
                    else:
                        assert result['status'] == 'completed'
                        assert all(p['status'] == 0 for p in result['providers'])
                        assert result['reachable_objects'] >= 6
                        if side == 'left' and fixture == 'introduced' and not attempt and result['checkpoint'] == 1:
                            verify_replay_evidence(scanner, artifacts / result['snapshot'], result['snapshot_sha256'])
                        offline = scanner.analyze(scanner.decode((artifacts / result['snapshot']).read_bytes()))
                        for key in ('candidates', 'status', 'instance', 'generation', 'checkpoint'):
                            assert offline[key] == result[key], (key, offline, result)
                if fixture == 'introduced':
                    assert manifest['worker']['unique_candidate_objects'] == 2
                    assert all(c['requested_bytes'] == 24 for r in results for c in r['candidates'])
                assert manifest['capture']['peak_slots'] <= 2
                print(name, attempt, manifest['status'], flush=True)


if __name__ == '__main__':
    main()
