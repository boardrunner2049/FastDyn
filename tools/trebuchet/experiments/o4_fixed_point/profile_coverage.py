#!/usr/bin/env python3
"""Describe the training-profile coverage of published scopt edits."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import json
from pathlib import Path
import subprocess


def read(path):
    return json.loads(path.read_text())


def guest_functions(elf):
    lines = subprocess.check_output(
        ['arm-none-eabi-nm', '-n', '-S', '--defined-only', elf], text=True).splitlines()
    ranges = []
    for line in lines:
        words = line.split(maxsplit=3)
        if len(words) == 4 and words[2] in ('t', 'T', 'w', 'W'):
            start = int(words[0], 16) & ~1
            size = int(words[1], 16)
            if size:
                ranges.append((start, start + size, words[3]))
    # Bound attribution to function extents. Leave unmapped code unattributed.
    ranges.sort()
    starts = [s for s, _, _ in ranges]

    def resolve(pc):
        index = bisect_right(starts, pc) - 1
        if index >= 0 and pc < ranges[index][1]:
            return ranges[index][2]
        return '<unattributed>'

    return resolve


def coverage(work, names):
    path = work / 'profile/merged.profile.json'
    profile = read(path)
    phase, = [str(p['id']) for p in profile['phases'] if p['name'] == 'steady' and p['reached']]
    if not profile['collection']['complete'] or not profile['collection']['chain_disabled']:
        raise ValueError(f'{path}: expected complete unchained training runs')
    entries = {u['unit']: u['phase'][phase]['entries'] for u in profile['units']}
    undistributed = sum(u['phase'].get(phase, {}).get('entries', 0) for u in profile['profile_only'])
    undistributed += profile['transient'].get('x_phase', {}).get(phase, {}).get('entries', 0)
    total = sum(entries.values()) + undistributed
    if not total:
        raise ValueError(f'{path}: empty steady phase')
    transfers = Counter()
    for edge in profile['edges']:
        if str(edge['phase']) == phase:
            transfers[edge['kind']] += edge['count']
    launch = read(work / 'launch/launch.json')['argv']
    resolve = guest_functions(launch[launch.index('-kernel') + 1])
    functions = Counter()
    function_of = {}
    for unit in profile['units']:
        labels = {resolve(int(pc, 16)) for pc in unit['vaddrs']}
        label = next(iter(labels)) if len(labels) == 1 else '<ambiguous>'
        function_of[unit['unit']] = label
        functions[label] += entries[unit['unit']]
    functions['<unattributed>'] += undistributed

    arms = {}
    for name in names:
        receipt = read(work / (name + '.json'))
        if receipt['status'] != 'published':
            raise ValueError(f'{name}: expected a published artifact')
        affected = defaultdict(set)
        edits = Counter()
        guard_estimates = defaultdict(Counter)
        for row in receipt['passes']:
            if not row['n_edits']:
                continue
            kind = row['pass']
            affected[kind].update(row['affected'])
            edits[kind] += row['n_edits']
            for key in ('train_guard_attempts', 'train_lookups_guarded', 'estimated_train_lookups_avoided'):
                if key in row['stats']:
                    guard_estimates[kind][key] += row['stats'][key]

        def measure(uids):
            weight = sum(entries.get(uid, 0) for uid in uids)
            return {'source_uids': len(uids), 'unmatched_uids': len(uids.difference(entries)),
                    'source_entries': weight, 'fraction_of_steady_entries': weight / total}

        arms[name] = {'artifact_id': receipt['artifact_id'],
                      'union': measure(set().union(*affected.values())),
                      'passes': {kind: {'edits': edits[kind], **measure(uids), **guard_estimates[kind]}
                                 for kind, uids in affected.items()}}
        guards = affected.get('chain-static', set()) | affected.get('chain-returns', set())
        guarded_functions = Counter()
        for uid in sorted(guards):
            if uid in entries:
                guarded_functions[function_of[uid]] += entries[uid]
        guard_entries = sum(guarded_functions.values())
        arms[name]['guard_source_entries'] = guard_entries
        arms[name]['top_guard_source_functions'] = [
            {'symbol': symbol, 'entries': count, 'fraction_of_guard_entries': count / guard_entries}
            for symbol, count in guarded_functions.most_common(8) if guard_entries]
        if 'firmware-inline' in affected:
            overlap = measure(guards & affected['firmware-inline'])
            overlap['fraction_of_public_guard_source_entries'] = (
                overlap['source_entries'] / guard_entries if guard_entries else None)
            arms[name]['private_region_and_public_guard_source_overlap'] = overlap
    return {'training_profile': profile['profile_id'], 'training_snapshot': profile['snapshot_id'],
            'steady_entries': total, 'steady_profile_only_or_transient_entries': undistributed,
            'steady_transfer_kinds': dict(transfers),
            'top_functions': [{'symbol': symbol, 'entries': count, 'fraction': count / total}
                              for symbol, count in functions.most_common(12)], 'arms': arms}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--workload', required=True, action='append')
    parser.add_argument('--arm', required=True, action='append', help='published receipt name')
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    doc = {
        'method': 'Unique source TB identities from each compile receipt, weighted by '
                  'steady-phase TB entries from the unchained training profile. Pass sets may '
                  'overlap. One entry can reach or leave before an edited instruction. '
                  'Guard and avoided-lookup counts are compiler estimates. Guest function '
                  'labels describe TB starts. No timing or hardware events attributed.',
        'workloads': {name: coverage(args.root / name, args.arm) for name in args.workload}}
    args.out.write_text(json.dumps(doc, indent=2) + '\n')


if __name__ == '__main__':
    main()
