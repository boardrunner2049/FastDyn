"""Apply the icount entry rewrite to unowned public entries after O4 linking."""

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

from elftools.common.exceptions import ELFError
from elftools.elf.elffile import ELFFile

from .analysis.envlayout import envlayout_for_runtime
from .canon import canonical_json, sha256_id
from .decode.x86 import DecodeMemo
from .formats.enums import RunInfoFlag
from .link import _artifact_id8, arena_limit
from .run.launcher import file_sha256
from .lookup_state_reuse import _external_arena_targets, _private_sources
from .model.cache_snapshot import CacheSnapshot
from .passes.icount_entry_sfb import CF_NOIRQ, CF_USE_ICOUNT, SfbError, sfb_rebuild


@dataclass(frozen=True)
class PublicIcount:
    source: CacheSnapshot


class IcountEntryUnavailable(ValueError):
    """The capture lacks a supported executable or CPU layout for the rewrite."""


def prepare_public_icount(snapshot, qemu=None):
    if snapshot.run_info is None or not snapshot.run_info.flags & RunInfoFlag.ICOUNT_ENABLED:
        raise ValueError("--icount-entry-sfb requires an instruction-counted capture")
    identity = snapshot.runtime or {}
    path = qemu or (identity.get("qemu_exe_stat") or {}).get("path")
    if not path or not identity.get("qemu_sha256") or not Path(path).is_file():
        raise IcountEntryUnavailable("--icount-entry-sfb requires the exact capturing QEMU executable")
    if file_sha256(Path(path)) != identity["qemu_sha256"]:
        raise ValueError("--icount-entry-sfb requires the exact capturing QEMU executable")
    try:
        with Path(path).open("rb") as stream:
            machine = ELFFile(stream).header["e_machine"]
    except ELFError as exc:
        raise IcountEntryUnavailable("--icount-entry-sfb requires an x86-64 ELF executable") from exc
    if machine != "EM_X86_64":
        raise IcountEntryUnavailable("--icount-entry-sfb supports x86-64 TCG output")
    bound = envlayout_for_runtime(identity)
    if not bound["bound"]:
        raise IcountEntryUnavailable("--icount-entry-sfb requires the capturing QEMU's CPU layout")
    layout = bound["layout"]
    for disp, width, name in ((-8, 4, "neg.icount_decr.u32"), (-8, 2, "neg.icount_decr.u16.low"),
                              (-6, 2, "neg.icount_decr.u16.high")):
        field = layout.classify(disp, width)
        if field is None or not field.exact or field.name != name:
            raise IcountEntryUnavailable("--icount-entry-sfb requires the x86 TCG icount entry layout")
    return PublicIcount(snapshot)


def rewrite_public_icount(link, binding):
    """Keep all published entry addresses and reject references into a shifted body."""
    source = binding.source
    base = source.header.code_address
    protected = _private_sources(link) | set(link.grown) | set(link.rewritten)
    if link.ext:
        by_address = {u.new_tb_offset: u.uid for u in link.units}
        for slot in link.ext.slots:
            protected.add(by_address[slot.src_tb_offset])
        for variant in link.ext.variants:
            protected.add(by_address[variant.general_tb_offset])
    limits = {u.new_tb_offset for u in link.units} | {v.tb_offset for v in link.variants}
    limits.update(r.start_offset for r in link.firmware_regions)
    if link.firmware_table_offset:
        limits.add(link.firmware_table_offset)
    limits.add(min(arena_limit(source.header), source.run_info.highwater_off) - 1)
    starts = sorted(limits)
    targets = set(_external_arena_targets(source, link=link))
    for u in (*source.units(), *link.effective.values()):
        low, high = base + u.tb_offset, base + u.end_offset
        targets.update(f.target_abs for f in u.reloc.fixups if f.target_abs is not None
                       and base <= f.target_abs < base + source.header.code_size
                       and not low <= f.target_abs < high)
    external = sorted(targets)
    # An unclassified foreign instruction may hold an interior code or pool address.
    known_references = all(u.meta_status == "ok" and u.reloc.relocatable for u in source.units())
    outputs = list(link.units)
    reasons = Counter()
    rows = []
    memo = DecodeMemo()
    for i, linked in enumerate(outputs):
        u = source.unit(linked.uid)
        if not u.key.cflags & CF_USE_ICOUNT or u.key.cflags & CF_NOIRQ:
            reasons["no_icount_poll"] += 1
            continue
        if u.uid in protected or u.stub_start is not None or u.native_fragments or u.splice_applied:
            reasons["private_or_transformed_source"] += 1
            continue
        if (linked.moved or linked.record != u.record
                or not linked.matches_rebound_body(u, u.code + u.search)):
            reasons["changed_source"] += 1
            continue
        if not known_references:
            reasons["incomplete_foreign_reference_metadata"] += 1
            continue
        if bisect_right(external, base + u.tc_offset) < bisect_left(external, base + u.end_offset):
            reasons["external_interior_reference"] += 1
            continue
        # The source metadata still describes all arena references if both
        # ends of each helper rebind are outside the translated-code arena.
        if any(base <= target < base + source.header.code_size
               for _, old, new_target in linked.rebound_helper_slots for target in (old, new_target)):
            reasons["arena_helper_target"] += 1
            continue
        try:
            rebuilt = sfb_rebuild(u, base, memo=memo)
        except SfbError as exc:
            reasons[exc.reason] += 1
            continue
        if not (rebuilt.shape.length <= rebuilt.shape.exit_target < u.tc_size and rebuilt.shape.n == u.icount):
            reasons["unexpected_entry_exit_or_debit"] += 1
            continue
        next_index = bisect_right(starts, u.tb_offset)
        limit = starts[next_index] if next_index < len(starts) else 0
        next_ref = bisect_left(external, base + u.end_offset)
        if next_ref < len(external):
            limit = min(limit, external[next_ref] - base)
        new = rebuilt.unit
        if new.end_offset > limit:
            reasons["no_in_place_space"] += 1
            continue
        shifted_slots = tuple((slot + rebuilt.shift, before, after)
                              for slot, before, after in linked.rebound_helper_slots)
        body = new.code + new.search
        if shifted_slots:
            patched = bytearray(body)
            for slot, _, target in shifted_slots:
                patched[slot:slot + 8] = target.to_bytes(8, "little")
            body = bytes(patched)
        outputs[i] = replace(linked, record=new.record, body=body,
                             rebound_helper_slots=shifted_slots)
        rows.append((u.uid, u.tb_offset, rebuilt.prefix.hex()))
    link.units = tuple(outputs)
    link.icount_entry_sites = len(rows)
    if rows and link.ext:
        link.ext = replace(link.ext, checksum=None, artifact_id8=_artifact_id8(link.ext, link.units, link.variants))
    return {"public_sites": len(rows), "affected": [uid for uid, _, _ in rows],
            "refusals": dict(sorted(reasons.items())), "edit_digest": sha256_id(canonical_json(rows))}
