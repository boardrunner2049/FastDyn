"""Count proved guest stack returns and matching trained direct-call contexts in a published O4 cache."""
import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import json
from pathlib import Path

from prove import Guest, run
from scopt.analysis.return_edges import CONDEXEC_SHIFT, THUMB_BIT
from scopt.canon import fnv1a64
from scopt.decode.guest_symbols import load_guest_image
from scopt.decode.thumb_sem import classify_last, decode_at, direct_call_target
from scopt.formats.profile_v1 import read_profile
from scopt.formats.sc_records import SC_CODE_OFFSET, SC_RECORD_COMMIT, ScHeader, ScRecord
from scopt.formats.sealed_firmware import sha256_file
from scopt.ids import unit_ids


M32_LSPACT = 1 << 2  # QEMU TBFLAG_M32.LSPACT is in the ARM cs_base key.


def read_public(cache):
    with cache.open('rb') as stream:
        header = ScHeader.from_bytes(stream.read(ScHeader.SIZE))
        if not header.checksum_ok:
            raise ValueError('cache header checksum mismatch')
        stream.seek(SC_CODE_OFFSET + header.code_size)
        records = [ScRecord.from_bytes(stream.read(ScRecord.SIZE)) for _ in range(header.record_count)]
    if any(r.committed != SC_RECORD_COMMIT or not r.checksum_ok for r in records):
        raise ValueError('expected committed public artifact records with valid checksums')
    return dict(zip(unit_ids(r.tb_uid for r in records), records, strict=True))


def original_call_slots(cache, public, profile, phase_id, terminal, proved_visits, promoted, clear_fp=False):
    """Count original call slots which still have their x86 jump to reset in the artifact."""
    counts = defaultdict(Counter)
    with cache.open('rb') as stream:
        @lru_cache(maxsize=None)
        def has_jump(record_id, slot):
            record = public[record_id]
            field = record.jmp_insn_offset[slot]
            reset = record.jmp_reset_offset[slot]
            if not (1 <= field <= record.tc_size - 4 and reset < record.tc_size and
                    field != 0xffff and reset != 0xffff):
                return False
            stream.seek(SC_CODE_OFFSET + record.tc_offset + field - 1)
            jump = stream.read(5)
            return (len(jump) == 5 and jump[0] == 0xe9 and
                    field + 4 + int.from_bytes(jump[1:], 'little', signed=True) == reset)

        for edge in profile['edges']:
            src, dst = edge['src'], edge['dst']
            if (edge['phase'] != phase_id or edge['kind'] not in ('chain0', 'chain1')
                    or edge['status'] != 'exact' or edge['flags'] or src in promoted
                    or src not in public or dst not in public):
                continue
            owner, callee = public[src], public[dst]
            key = callee.pc, owner.pc + owner.guest_size
            if (key not in proved_visits or (clear_fp and callee.cs_base & M32_LSPACT) or not owner.cs_base & THUMB_BIT
                    or (owner.cs_base >> CONDEXEC_SHIFT) & 0xff):
                continue
            insn = terminal(src)
            if (insn is not None and not insn.conditional and direct_call_target(insn) == callee.pc
                    and has_jump(src, int(edge['kind'][-1]))):
                counts[key][src] += edge['count']
    return counts


def screen(elf, optimization, profile_path, phase, retained_symbols=None, include_original_chains=False, m4_fp=None):
    release = json.loads(optimization.read_text())
    if release.get('status') != 'published' or release.get('downgraded'):
        raise ValueError('use a successfully published O4 optimization receipt')
    folder = Path(release['artifact_dir'])
    if folder.name != release['artifact_id'].removeprefix('sha256:'):
        raise ValueError('unexpected artifact directory for optimization receipt')
    cache = folder / 'cache.sc'
    manifest = {key: digest for digest, key in (line.split(maxsplit=1) for line in
                                                 (folder / 'MANIFEST.sha256').read_text().splitlines())}
    for name in ('cache.sc', 'bundle.json', 'profiles.json'):
        if sha256_file(folder / name) != 'sha256:' + manifest[name]:
            raise ValueError(f'manifest mismatch for {name}')
    profile = read_profile(profile_path).doc
    bundle = json.loads((folder / 'bundle.json').read_text())
    if m4_fp and bundle.get('target', {}).get('cpu') != 'cortex-m4':
        raise ValueError('the lazy FP model requires a Cortex-M4 capture')
    image = load_guest_image(elf)
    if image.sha256 != bundle['image_hash'] or profile['bundle_id'] != bundle['bundle_id']:
        raise ValueError('ELF, profile and published bundle must agree')
    used = json.loads((folder / 'profiles.json').read_text())['profiles']
    if not any(p['verdict'] == 'used' and p['profile_id'] == profile['profile_id'] for p in used):
        raise ValueError('profile was not used in this artifact')
    phase_id, = [p['id'] for p in profile['phases'] if p['name'] == phase and p['reached']]
    public = read_public(cache)
    promoted = set()
    for option in ('chain_multi_bl', 'chain_memory_bl'):
        promoted.update(release.get(option, {}).get('affected', ()))
    if not promoted.issubset(public):
        raise ValueError('published direct call is missing from the public record table')

    @lru_cache(maxsize=4096)
    def terminal(uid):
        r = public[uid]
        data = image.read(r.pc, r.guest_size)
        if not data or fnv1a64(data) != r.guest_hash:
            return None
        seq = decode_at(data, r.pc)
        if not seq or len(seq) != r.icount or seq[-1].vaddr + seq[-1].size != r.pc + r.guest_size:
            return None
        return seq[-1]

    outgoing = defaultdict(Counter)
    incoming = defaultdict(Counter)
    for e in profile['edges']:
        src, dst = e['src'], e['dst']
        if (e['phase'] != phase_id or e['kind'] != 'lookup_hit' or e['status'] != 'exact'
                or e['flags'] or src not in public or dst not in public):
            continue
        if src in promoted:
            t = terminal(src)
            if (t is not None and direct_call_target(t) == public[dst].pc
                    and (m4_fp != 'clear-entry' or not public[dst].cs_base & M32_LSPACT)):
                incoming[public[dst].pc, t.vaddr + t.size][src] += e['count']
        else:
            outgoing[src][public[dst].pc] += e['count']

    functions = defaultdict(list)
    stack_hits = stack_records = 0
    guest = Guest(elf, retained_symbols=retained_symbols)
    recovered_hits = recovered_records = 0
    for uid, visits in outgoing.items():
        t = terminal(uid)
        if t is None:
            continue
        kind, form = classify_last(t)
        if kind != 'return' or form == 'bx_lr':
            continue
        stack_hits += visits.total()
        stack_records += 1
        f = image.func_at(t.vaddr)
        if f:
            functions[f.start].append((t.vaddr, uid))
        else:
            entry = guest.retained_entry_at(t.vaddr)
            if entry is not None:
                functions[entry].append((t.vaddr, uid))
                recovered_hits += visits.total()
                recovered_records += 1

    proofs = {}
    ret_visits = Counter()
    proved_sites = set()
    nested_hits = 0
    for entry, sites in functions.items():
        result = run(guest, entry, budget=4096, max_depth=6, seconds=2, m4_fp=m4_fp)
        proofs[hex(entry)] = result
        ends = {int(p, 16) for p in result.get('root_return_pcs', ())}
        for addr, uid in sites:
            if addr not in ends:
                continue
            proved_sites.add(uid)
            if result['depth'] > 1:
                nested_hits += outgoing[uid].total()
            for continuation, count in outgoing[uid].items():
                ret_visits[entry, continuation] += count

    matches = {key: min(count, incoming[key].total()) for key, count in ret_visits.items() if incoming[key]}
    report = {
        'artifact_id': release['artifact_id'], 'profile_id': profile['profile_id'], 'elf': image.sha256,
        'phase': phase, 'stack_return_training_hits': stack_hits, 'stack_return_records': stack_records,
        'named_functions_screened': len(functions), 'proved_functions_with_hits': len({f for f, c in ret_visits}),
        'proved_source_records': len(proved_sites), 'proved_source_hits': ret_visits.total(),
        'source_hits_in_functions_with_proved_nested_calls': nested_hits,
        'matched_functions': len({f for f, c in matches}), 'matched_contexts': len(matches),
        'matched_inbound_records': len({u for key in matches for u in incoming[key]}),
        'matched_training_upper': sum(matches.values()),
        'functions': proofs, 'contexts': [{'entry': hex(f), 'continuation': hex(c), 'bound': bound}
                                         for (f, c), bound in sorted(matches.items())],
    }
    if m4_fp:
        report['m4_fp'] = m4_fp
    if retained_symbols is not None:
        report['retained_symbols'] = {
            'reference_sha256': sha256_file(retained_symbols),
            'verified_function_bounds': len(guest.retained),
            'stack_return_records_with_recovered_owner': recovered_records,
            'training_hits_with_recovered_owner': recovered_hits,
            'proved_hits_with_recovered_owner': sum(n for (f, _), n in ret_visits.items() if f in guest.retained),
            'matched_bound_with_recovered_owner': sum(n for (f, _), n in matches.items() if f in guest.retained),
        }
    if include_original_chains:
        original = original_call_slots(cache, public, profile, phase_id, terminal, ret_visits, promoted,
                                       clear_fp=m4_fp == 'clear-entry')
        combined = {k: min(n, incoming[k].total() + original[k].total()) for k, n in ret_visits.items()
                    if k in matches or original.get(k)}
        report['including_original_chains'] = {
            'additional_inbound_records': len({u for sources in original.values() for u in sources}),
            'matched_functions': len({f for f, c in combined}), 'matched_contexts': len(combined),
            'matched_training_upper': sum(combined.values()),
            'additional_matched_upper': sum(combined.values()) - sum(matches.values()),
            'contexts': [{'entry': hex(f), 'continuation': hex(c), 'bound': bound,
                          'existing_slot_hits': original[f, c].total(), 'promoted_hits': incoming[f, c].total(),
                          'return_hits': ret_visits[f, c]} for (f, c), bound in sorted(combined.items())],
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('elf', 'optimization', 'profile'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--phase', default='steady')
    parser.add_argument('--retained-symbols', type=Path,
                        help='optional input ELF with same-address, byte-identical Thumb bodies')
    parser.add_argument('--include-original-chains', action='store_true',
                        help='also match verified direct calls using original QEMU public chain slots')
    parser.add_argument('--m4-fp', choices=('unknown-entry', 'clear-entry'),
                        help='model Cortex-M4F scalar floating point and its lazy-save memory effects')
    args = parser.parse_args()
    print(json.dumps(screen(args.elf, args.optimization, args.profile, args.phase, args.retained_symbols,
                            args.include_original_chains, args.m4_fp), indent=2))


if __name__ == '__main__':
    main()
