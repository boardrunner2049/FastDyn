"""Summarize immutable raw A–E samples without excluding final analysis drain."""
from __future__ import annotations

import argparse
import gzip
import json
import statistics
from pathlib import Path


def summarize(path):
    opener = gzip.open if path.suffix == '.gz' else open
    with opener(path, 'rt') as stream:
        records = [json.loads(line) for line in stream]
    metadata, rows = records[0], records[1:]
    result = dict(placement=metadata['placement'], groups=[])
    for phase in ('cold', 'warm'):
        for mode in 'ABCDE':
            selected = [r for r in rows if r['phase'] == phase and r['mode'] == mode
                        and (phase == 'cold' or r['warm_cache'])]
            def stats(values):
                return dict(mean=statistics.mean(values), stdev=statistics.stdev(values),
                            median=statistics.median(values), min=min(values), max=max(values))
            pauses = sorted(p/1000 for r in selected for p in r['pause_ns'])
            result['groups'].append(dict(phase=phase, mode=mode, count=len(selected),
                wall_ms=stats([r['wall_ns']/1e6 for r in selected]),
                guest_interval_ms=stats([r['heap']['guest_interval_ns']/1e6 for r in selected]),
                through_drain_ms=stats([(r['heap']['guest_interval_ns'] +
                    r['leak'].get('capture', {}).get('final_drain_ns', 0))/1e6 for r in selected]),
                cpu_seconds=stats([r['child_cpu_seconds'] for r in selected]),
                completed_operations_per_second=64e9/statistics.mean(r['wall_ns'] for r in selected),
                pause_us=None if not pauses else dict(median=statistics.median(pauses),
                    p95=pauses[int(.95*(len(pauses)-1))], maximum=max(pauses))))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('samples', nargs='+', type=Path)
    args = parser.parse_args()
    print(json.dumps([summarize(path) for path in args.samples], indent=2))
