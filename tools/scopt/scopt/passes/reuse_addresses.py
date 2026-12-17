"""Reuse a proven register value when computing a native address in a public TB."""

from bisect import bisect_left

from ..analysis.address_values import available_addresses
from ..analysis.hcfg import build_hcfg
from ..analysis.hlive import build_hlive
from ..analysis.syncdead import b4_pair_anchors
from ..decode.x86 import sweep
from ..formats.enums import SiteKind
from ..formats.sc_records import ScRecord
from ..validate_sym.equiv import check_equiv
from ..validate_sym.program import patched, program_of, world_of
from ._b3util import REG32, nops
from .base import Budgets, EditKind, Outcome, PassDescriptor, PassResult, Patch
from .public_input import public_input_refusal


TEMPLATE = 'available_address'
_LOCAL = {SiteKind.LABEL_JMP, SiteKind.LABEL_JCC, SiteKind.LDST_FAST_JCC, SiteKind.LDST_RET_JMP}


def address_entries(snapshot):
    """Absolute references that may enter native code independently of its local CFG."""
    entries = set()
    for unit in snapshot.units():
        base = snapshot.header.code_address + unit.tc_offset
        end = unit.pool_start if unit.pool_start is not None else unit.ldst_end
        sites = {s.insn_off: s for s in unit.sites}

        def known_local(kind, value, off):
            return (kind in _LOCAL and base <= value < base + end
                    or kind == SiteKind.MOVI_LDST_RA and any(
                        d.slow_start <= off < d.slow_end and value == base + d.raddr_off for d in unit.ldst))

        for ins in sweep(unit.code[:end], base):
            site = sites.get(ins.address - base)
            for target in (ins.branch_target, ins.rip_target):
                if target is not None and not (site and known_local(site.kind, target, site.insn_off)):
                    entries.add(target)
        for site in unit.sites:
            if not known_local(site.kind, site.value, site.insn_off):
                entries.add(site.value)
        for fix in unit.reloc.fixups:
            if fix.target_abs is not None and not known_local(fix.site_kind, fix.target_abs, fix.field_off):
                entries.add(fix.target_abs)
        for pool in unit.pool:
            entries.add(pool.data0)
            if pool.nlong == 1 and 0 <= pool.slot_off <= len(unit.code) - 8:
                entries.add(int.from_bytes(unit.code[pool.slot_off:pool.slot_off + 8], 'little'))
    return entries


def placed_address_entries(snapshot, link):
    """Collect foreign entries in final public and private placements as well."""
    from ..validate_sym.helper_rebinding import foreign_targets

    targets = set(foreign_targets(snapshot, link))
    base = snapshot.header.code_address
    placed = []
    for lu in link.units:
        record = ScRecord.from_bytes(lu.record)
        placed.append((lu.uid, base + record.tc_offset, lu.body[:record.tc_size]))
    placed.extend((v.src_uid, base + v.tc_offset, v.code) for v in link.variants)
    for uid, addr, code in placed:
        u = link.effective[uid]
        end = u.pool_start if u.pool_start is not None else u.ldst_end
        ranges = [(0, end)]
        if u.pool_start is not None:
            ranges.append((u.pool_end, len(code)))
        for first, last in ranges:
            if first >= last:
                continue
            for ins in sweep(code[first:last], addr + first):
                for target in (ins.branch_target, ins.rip_target):
                    if target is not None and not addr <= target < addr + len(code):
                        targets.add(target)
        for row in u.pool:
            if row.nlong == 1 and 0 <= row.slot_off <= len(code) - 8:
                targets.add(int.from_bytes(code[row.slot_off:row.slot_off + 8], 'little'))
    # Source analysis is replayed at capture coordinates. Entries into any
    # placed copy must break facts at the corresponding source offset.
    refs = sorted(targets)
    entries = address_entries(snapshot)
    for uid, addr, code in placed:
        original = base + snapshot.unit(uid).tc_offset
        for target in refs[bisect_left(refs, addr):bisect_left(refs, addr + len(code))]:
            entries.add(original + target - addr)
    return entries


def _number(reg):
    return REG32[reg + 'd' if reg[1].isdigit() else 'e' + reg[1:]]


def _move32(dest, source, size):
    d, s = _number(dest), _number(source)
    rex = 0x40 | ((s >> 3) << 2) | (d >> 3)
    code = (bytes([rex]) if rex != 0x40 else b'') + bytes((0x89, 0xc0 | ((s & 7) << 3) | (d & 7)))
    if len(code) + 1 == size:
        # Address-size override has no effect on this register-only MOV.
        code = b'\x67' + code
    return code if len(code) == size else None


def address_rewrites(unit, host, code_address, entries):
    if (not host.ok or not unit.ldst or unit.meta_status != 'ok' or not unit.reloc.relocatable
            or unit.native_fragments or unit.splice_applied):
        return {}
    cfg = build_hcfg(host)
    if not cfg.ok:
        return {}
    live = build_hlive(host, cfg)
    start = code_address + unit.tc_offset
    anchors = b4_pair_anchors(unit, code_address)
    if any(start + k in entries for op in host.ops for k in range(op.off + 1, op.end)):
        return {}  # A reference into an instruction can admit an overlapping decode.
    roots = {op.off for op in host.ops if start + op.off in entries}
    result = {}
    for i, dest, sources, zero_high in available_addresses(unit.code, host.ops, cfg, entries=roots):
        op = host.ops[i]
        if (op.block != 'insn' or op.insn is None or op.sites or op.log is not None
                or op.flags_read or op.flags_written & live.live_out[i]
                or any(off in anchors or start + off in entries for off in range(op.off + 1, op.end))
                or any(f.field_off < op.end and op.off < f.field_off + f.width for f in unit.reloc.fixups)):
            continue
        if dest in sources and zero_high:
            result[op.off] = (unit.code[op.off:op.end], nops(op.size))
            continue
        for source in sources:
            replacement = _move32(dest, source, op.size)
            if replacement is not None:
                result[op.off] = (unit.code[op.off:op.end], replacement)
                break
    return result


class ReuseAddressValues:
    descriptor = PassDescriptor(name='reuse-address-values', version=1, requires=(('hostops', 1),),
                                capabilities=frozenset({EditKind.PURE_REWRITE}),
                                budgets=Budgets(max_wall_s=900), invalidates=frozenset({'code'}))

    def run(self, snap, ctx, edits):
        b3 = ctx.b3
        if b3 is None or not b3.layout_bound:
            return PassResult(Outcome.SKIPPED_UNKNOWN, 'missing_bound_layout')
        refusal = public_input_refusal(b3.snapshot.header)
        if refusal is not None:
            return refusal
        entries = address_entries(b3.snapshot)
        world = world_of(b3.snapshot, b3.layout)
        affected = []
        count = refused = 0
        for uid in snap.unit_ids():
            unit = b3.unit(uid)
            ctx.budget()
            if not unit.ldst or ctx.b3_state.rewrites.get(uid):
                continue
            spans = address_rewrites(unit, b3.hostops(uid), b3.code_address, entries)
            if not spans:
                continue
            original = program_of(unit, world)
            candidate = patched(original, [(off, new) for off, (_, new) in spans.items()])
            if not check_equiv(original, candidate, layout=b3.layout).ok:
                refused += 1
                continue
            for off, (old, new) in spans.items():
                edits.pure_rewrite(Patch(uid, off, old, new, TEMPLATE, 'available low-word register value on every path'))
            count += len(spans)
            affected.append(uid)
        return PassResult(Outcome.CANDIDATE if count else Outcome.NO_CHANGE,
                          'reused_addresses' if count else 'no_proved_addresses',
                          affected=tuple(affected), stats={'reused_addresses': count, 'unproved_blocks': refused})


PASSES = (ReuseAddressValues,)
