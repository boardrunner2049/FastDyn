from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scopt.analysis.patch_join import parse_modifier, parse_virtual
from scopt.analysis.return_edges import THUMB_BIT
from scopt.decode.guest_symbols import GuestImage
from scopt.decode.search import CF_PCREL
from scopt.decode.x86 import sweep
from scopt.formats.enums import Encoding, OpMarkKind, SiteKind
from scopt.formats.envlayout_v1 import EnvField, EnvLayout
from scopt.formats.sc_records import ScRecord
from scopt.ids import TBKey
from scopt.link import CF_USE_ICOUNT, UnitLink, lookup_tails
from scopt.lookup_state_reuse import LookupStateBindings
from scopt.model.cache_snapshot import CacheSnapshot
from scopt.model.unit import Bindings, HelperBinding, Insn, OpMark, PoolEntry, Site, StaticExit
from scopt.multi_bl import MultiBL, RESET_NOP, _guest_call, _may_redirect, chain_public, emit_exit
from tests.synth.builders import SynthUnit
from tests.synth.fake_snapshot import fake_snapshot

PC = 0x1000
# nop; bl #0x2006
GUEST = bytes.fromhex("00 bf 01 f0 00 f8")
TARGET = 0x2006
LOOKUP = 0x55550000
FIELD_STORES = "c6 45 fc 01 c7 45 38 07 10 00 00 c7 45 3c 06 20 00 00"
LAYOUT = EnvLayout.build(
    exe_sha256="sha256:" + "b1" * 32, sizes={}, env_offset_in_cpu=128, neg_offset_in_cpustate=120,
    fields=[EnvField("regs", "env", 0, 64, 4, (16,)), EnvField("neg.can_do_io", "neg", -4, 1, 1),
            EnvField("thumb", "env", 64, 1, 1)])


def candidate(prefix=FIELD_STORES, *, guest=GUEST, pc=PC, target=TARGET, cflags=CF_USE_ICOUNT):
    prefix = bytes.fromhex("90 " + prefix)
    t = len(prefix)
    call = t + 3
    end = t + 11
    slot = (end + 7) & ~7
    disp = slot - (call + 6)
    code = prefix + b"\x48\x89\xef\xff\x15" + disp.to_bytes(4, "little") + b"\xff\xe0"
    code += b"\x90" * (slot - end) + LOOKUP.to_bytes(8, "little")
    site = Site(call + 2, call, 4, Encoding.POOL_INDIRECT, SiteKind.HELPER_CALL, 2, LOOKUP, 1, disp)
    goto = Site(call + 6, call + 6, 0, Encoding.NONE, SiteKind.GOTO_PTR, 0, 0, 1, 0)
    meta = {"insns": (Insn(0, (pc, 0, 0), 0, 1), Insn(1, (pc + 2, 0, 0), 1, end)),
            "sites": (site, goto), "pool": (PoolEntry(call + 2, slot, 2, 1, -4, LOOKUP),),
            "body_end": end, "ldst_end": end, "pool_start": slot,
            "static_exits": (StaticExit(255, False, 1, target),),
            "opmarks": (OpMark(t, OpMarkKind.CALL, 1, 2), OpMark(t + 9, OpMarkKind.GOTO_PTR, 1, None))}
    fake = fake_snapshot([SynthUnit(TBKey(pc, None, 16, THUMB_BIT, cflags), 256,
                                    code, guest_bytes=guest, icount=2, vaddr=pc, meta=meta),
                          SynthUnit(TBKey(target, None, 16, THUMB_BIT, cflags), 1024, b"\x90",
                                    guest_bytes=bytes.fromhex("70 47"), vaddr=target,
                                    meta={"record_overrides": {"pc": target}})])
    unit = replace(fake.units()[0], origin="elf_verified",
                   bindings=Bindings((HelperBinding(2, "lookup_tb_ptr", "qemu", "helper_lookup_tb_ptr", 6, LOOKUP),)))
    dest = replace(fake.units()[1], origin="elf_verified")
    src = CacheSnapshot(fake.snapshot_id, fake.header, fake.header.to_bytes(), (unit, dest))
    image = GuestImage("fw", "", ((pc, guest), (target, bytes.fromhex("70 47"))), (), (), ())
    b = MultiBL(LookupStateBindings(src, LAYOUT, "cortex-m4", "qemu", LOOKUP, {}), image,
                frozenset(), "test-slot", src.header.code_address + 24)
    return unit, b


def linked(binding):
    public = tuple(UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record, u.code + u.search)
                   for u in binding.source.units())
    return SimpleNamespace(units=public, variants=(), firmware_regions=(), firmware_table_offset=0, ext=None)


@pytest.mark.parametrize("source_pc,target", [(0x1000, 0x2006), (0xfffff000, 0x6)])
def test_pcrel_bl_proves_pc_and_thumb_lr_from_actual_entry(source_pc, target, monkeypatch):
    from hostsym import solver

    # PC comes from the live entry. ADD on the 32-bit result wraps in ARM's address space.
    # QEMU also emits LR as an addition of an odd displacement on aligned Thumb entries.
    prefix = "c6 45 fc 01 8b 45 3c 8d 58 07 89 5d 38 05 06 10 00 00 89 45 3c"
    u, b = candidate(prefix, pc=source_pc, target=target, cflags=CF_PCREL | CF_USE_ICOUNT)
    equivalent = solver.equivalent
    return_pc = (source_pc + len(GUEST)) | 1

    def observe(left, right, *args, **kwargs):
        assert left != right
        assert right not in (target, return_pc)
        return equivalent(left, right, *args, **kwargs)

    monkeypatch.setattr(solver, "equivalent", observe)
    link = linked(b)
    assert chain_public(link, b)["affected"] == [u.uid]
    tail, = lookup_tails(u)
    assert link.units[0].body[:tail.off] == u.code[:tail.off]


@pytest.mark.parametrize("pcrel,lr_add,pc_add,early_jump,expected", [
    (False, 7, 0x1006, "", 0),  # exact-PC mode has no live-entry PC contract
    (True, 6, 0x1006, "", 0),   # missing Thumb bit in LR
    (True, 7, 0x1008, "", 0),   # correct key at the wrong guest address
    (True, 7, 0x1006, "85 ff 74 03", 0),  # a second path can bypass the LR write
])
def test_unproved_pcrel_call_keeps_lookup(pcrel, lr_add, pc_add, early_jump, expected):
    prefix = (bytes.fromhex("c6 45 fc 01 8b 45 3c 8d 58") + bytes([lr_add])
              + bytes.fromhex(early_jump + " 89 5d 38 05") + pc_add.to_bytes(4, "little")
              + bytes.fromhex("89 45 3c"))
    _, b = candidate(prefix.hex(), cflags=CF_USE_ICOUNT | (CF_PCREL if pcrel else 0))
    assert chain_public(linked(b), b)["public_sites"] == expected


def test_public_slot_reaches_reset_and_preserves_prefix_and_unwind_rows():
    u, b = candidate()
    link = linked(b)
    result = chain_public(link, b)
    assert result["public_sites"] == link.multi_bl_slots == 1
    r = ScRecord.from_bytes(link.units[0].record)
    tc = b.source.header.code_address + u.tc_offset
    field, reset = r.jmp_insn_offset[0], r.jmp_reset_offset[0]
    tail, = lookup_tails(u)
    body = link.units[0].body
    assert r.checksum_ok and body[:tail.off] == u.code[:tail.off]
    assert body[tail.end:u.ldst_end] == u.code[tail.end:u.ldst_end]
    assert body[r.tc_size:] == u.search
    assert (tc + field) % 4 == 0
    jump, = sweep(body[field - 1:field + 4], tc + field - 1)
    assert jump.mnemonic == "jmp" and jump.branch_target == tc + reset
    nop, lea, ret = sweep(body[reset:r.tc_size], tc + reset)
    assert nop.raw == RESET_NOP
    assert lea.rip_target == b.source.header.code_address + u.tb_offset
    assert ret.branch_target == b.tb_ret
    assert emit_exit(u, tail, code_address=b.source.header.code_address, tb_ret=b.tb_ret,
                     limit=r.end_offset - 1) is None


@pytest.mark.parametrize(("prefix", "expected"), [
    # The PC and LR both come from arithmetic rather than immediate stores.
    ("c6 45 fc 01 b8 04 10 00 00 83 c0 03 89 45 38 b8 00 20 00 00 83 c0 06 89 45 3c", 1),
    (FIELD_STORES + " 89 45 38", 0),  # unknown LR after the immediate store
    (FIELD_STORES + " c6 45 fc 00", 0),  # altered can_do_io
    (FIELD_STORES + " c7 45 3c 08 20 00 00", 0),  # different native target
    ("74 04 " + FIELD_STORES, 0),  # a path jumps over the can_do_io store
    (FIELD_STORES + " 88 45 40", 0),  # dynamic Thumb bit
    (FIELD_STORES + " 89 03", 0),  # external memory access
])
def test_exit_values_and_key_at_original_lookup(prefix, expected):
    u, b = candidate(prefix)
    assert chain_public(linked(b), b)["public_sites"] == expected


def test_decoder_and_publication_refuse_changed_context_or_private_sources():
    u, b = candidate()
    for bad in (replace(u, insns=(u.insns[0], replace(u.insns[1], words=(PC + 2, 8, 0)))),
                replace(u, icount=1), replace(u, key=replace(u.key, cflags=CF_USE_ICOUNT | 1)),
                replace(u, static_exits=(replace(u.static_exits[0], dest_vaddr=TARGET + 4),)),
                replace(u, guest_hash=u.guest_hash ^ 1)):
        assert _guest_call(bad, b.image, 10, single=False) is None
    assert chain_public(linked(b), replace(b, pc_modifiers=frozenset({PC + 2})))["public_sites"] == 0
    for field, change in (("body", b"\xcc" + u.code[1:] + u.search), ("record", ScRecord.from_bytes(u.record).replace(icount=1).to_bytes()),
                          ("new_tb_offset", u.tb_offset + 64)):
        link = linked(b)
        link.units = (replace(link.units[0], **{field: change}), *link.units[1:])
        assert chain_public(link, b)["public_sites"] == 0
    link = linked(b)
    link.firmware_regions = [SimpleNamespace(start_offset=0x800, members=[SimpleNamespace(source_uid=u.uid)])]
    assert chain_public(link, b)["public_sites"] == 0


def test_missing_or_changed_public_target_keeps_lookup():
    u, b = candidate()
    link = linked(b)
    link.units = link.units[:1]
    assert chain_public(link, b)["refusals"] == {"no_compatible_public_target": 1}
    link = linked(b)
    dest = link.units[1]
    changed = ScRecord.from_bytes(dest.record).replace(cs_base=0).to_bytes(fix_checksum=True)
    link.units = (link.units[0], replace(dest, record=changed))
    assert chain_public(link, b)["refusals"] == {"no_compatible_public_target": 1}


def test_star_is_first_character_of_virtual_arguments():
    assert _may_redirect(parse_virtual("0x1000 monitor * resume", 0))
    assert not _may_redirect(parse_virtual("0x1000 monitor 1 *", 0))
    assert not _may_redirect(parse_virtual("0x1000 observe", 0))
    assert _may_redirect(parse_modifier("0x1000 r15 r14", 0))
    assert not _may_redirect(parse_modifier("0x1000 r0 4", 0))


def test_package_records_chaining_without_lookup_wrappers(tmp_path):
    import json

    from scopt.canon import sha256_id
    from scopt.formats.sc_semantic import FEAT_REWRITTEN, read_semantic_cache
    from scopt.link import B3Plan
    from scopt.validate import package_b3

    u, b = candidate()
    result = package_b3(b.source, B3Plan(force_semantic_table=True), tmp_path, candidate_id=sha256_id(b"bl"),
                        multi_bl=b)
    assert result.status == "published" and result.lookup_state_reuse is None
    cache = Path(result.artifact_dir)
    assert read_semantic_cache(cache / "cache.sc").sc.header.reserved & FEAT_REWRITTEN
    receipt = json.loads((cache / "compile-receipt.json").read_bytes())["chain_multi_bl"]
    assert receipt["n_edits"] == 1 and receipt["affected"] == [u.uid]
    assert json.loads((cache / "cache.sc.scopt.json").read_bytes())["x_chain_multi_bl"] == receipt["stats"]


def test_receipt_times_guarded_planning(tmp_path, monkeypatch):
    from scopt import multi_bl, validate
    from scopt.canon import sha256_id
    from scopt.link import B3Plan

    # Neither planner can prove this transfer to the recorded target.
    _, binding = candidate(guest=bytes.fromhex("00 bf 01 f0 00 b8"), target=0x3006)
    binding = replace(binding, witness=None)
    plan_guarded = multi_bl.plan_guarded_static
    indexes = []
    now = 1.0

    def measured_plan(*args, **kwargs):
        nonlocal now
        indexes.append(kwargs["index"])
        now += 2.5
        return plan_guarded(*args, **kwargs)

    monkeypatch.setattr(multi_bl, "plan_guarded_static", measured_plan)
    monkeypatch.setattr(validate, "time", SimpleNamespace(monotonic=lambda: now))
    result = validate.package_b3(binding.source, B3Plan(force_semantic_table=True), tmp_path,
                                 candidate_id=sha256_id(b"guarded-timing"), multi_bl=binding, pure_static=binding)
    assert result.status == "published", result.reason
    assert result.chain_multi_bl["duration_s"] == 2.5
    assert result.chain_pure_static["duration_s"] == 2.5
    assert len(indexes) == 2 and indexes[0] is indexes[1]
    with pytest.raises(ValueError, match="different snapshot or link"):
        plan_guarded(B3Plan(), linked(binding), binding, index=indexes[0])


@pytest.mark.parametrize("composed", [False, True])
def test_guarded_planner_keeps_generic_exit_when_extension_is_full(monkeypatch, composed):
    from scopt.formats import layouts, sc_semantic
    from scopt.link import B3Plan
    from scopt.multi_bl import plan_guarded_static

    u, binding = candidate()
    link = linked(binding)
    # Model an existing variant/link and space for exactly one GENERAL slot.
    link.variants = (SimpleNamespace(src_uid="existing"),)
    link.ext = SimpleNamespace(links=(object(),))
    limit = sc_semantic.ARRAYS_OFFSET + 64 + 16 + 32
    if composed:
        link.firmware_regions = (SimpleNamespace(members=()),)
        monkeypatch.setattr(sc_semantic, "COMPOSED_DIR_OFFSET", limit)
    else:
        monkeypatch.setattr(layouts, "SC_CODE_OFFSET", limit)
    admitted, stats = plan_guarded_static(B3Plan(), link, binding)
    assert stats["affected"] == [u.uid]
    # A previous pass has reserved the remaining slot for a different source.
    pending = B3Plan(grow={"earlier": admitted.grow[u.uid]})
    result, stats = plan_guarded_static(pending, link, binding)
    assert result == pending
    assert stats["public_sites"] == 0 and stats["refusals"] == {"extension_slot_capacity": 1}


@pytest.mark.parametrize("capacity,counts,retained,ranked", [
    (3, (1, 1, 9), ("first", "hot"), True),
    (3, (1, None, 9), ("first", "second"), False),
    (4, (), ("first", "second", "hot"), False),
    (1, (), (), False),
])
def test_guarded_passes_share_remaining_slots(monkeypatch, capacity, counts, retained, ranked):
    from scopt.canon import canonical_json, sha256_id
    from scopt.formats import layouts, sc_semantic
    from scopt.link import B3Plan
    from scopt.multi_bl import GuardedStaticIndex, plan_guarded_static, rank_guarded_slots

    u, binding = candidate()
    link = linked(binding)
    plan, _ = plan_guarded_static(B3Plan(), link, binding)
    spec, = plan.grow[u.uid]
    names = ("first", "second", "hot")
    index = GuardedStaticIndex(binding.source, link)
    index.source = SimpleNamespace(unit=lambda uid: u)
    monkeypatch.setattr(layouts, "SC_CODE_OFFSET", sc_semantic.ARRAYS_OFFSET + 32 * capacity)
    initial = B3Plan(grow={"reserved": (spec,)})
    proposed = replace(initial, grow={**initial.grow, **dict.fromkeys(names, (spec,))})
    rows = {k: ({"affected": list(ids), "refusals": {}, "public_sites": len(ids)}, 0.0)
            for k, ids in (("calls", names[:2]), ("branches", names[2:]))}

    def edge_count(uid, dst, phase, kinds):
        assert dst == binding.source.units()[1].uid
        assert (phase, kinds) == ("steady", ("lookup_hit",))
        value = counts[names.index(uid)]
        return SimpleNamespace(exact=value is not None, value=value)

    profile = SimpleNamespace(profile=SimpleNamespace(profile_id="trained"), edge_count=edge_count)
    result, used = rank_guarded_slots(initial, proposed, index, profile, rows)
    assert used == ranked
    assert tuple(result.grow) == ("reserved", *retained)
    if len(retained) == len(names):
        assert result is proposed
        return
    for pass_name, members in (("calls", names[:2]), ("branches", names[2:])):
        stats, _ = rows[pass_name]
        keep = [uid for uid in members if uid in retained]
        assert stats["affected"] == keep and stats["public_sites"] == len(keep)
        assert stats["refusals"].get("extension_slot_capacity", 0) == len(members) - len(keep)
        assert stats["edit_digest"] == sha256_id(canonical_json([(uid, TARGET, spec.tail_off) for uid in keep]))
        if ranked:
            assert stats["slot_profile_id"] == "trained"
            assert stats["selected_steady_lookup_hits"] == sum(counts[names.index(uid)] for uid in keep)
        else:
            assert "slot_profile_id" not in stats


def test_guarded_ranking_rejects_partial_or_rebased_profile(tmp_path, monkeypatch):
    from scopt import multi_bl
    from scopt.canon import sha256_id
    from scopt.formats.profile_v1 import METHOD
    from scopt.link import B3Plan
    from scopt.validate import package_b3

    _, binding = candidate(target=0x3006)
    binding = replace(binding, witness=None)
    sid = binding.source.snapshot_id
    data = dict(snapshot_id=sid, method=METHOD, collection={"overflow": False, "chain_disabled": True},
                phase_id=lambda phase: 1, phase_reached=lambda phase_id: True)
    incomplete = SimpleNamespace(profile=SimpleNamespace(**data, complete=False),
                                 target=SimpleNamespace(snapshot_id=sid, kind="snapshot"))
    rebased = SimpleNamespace(profile=SimpleNamespace(**data, complete=True),
                              target=SimpleNamespace(snapshot_id="another snapshot", kind="snapshot"))

    def unexpected_ranking(*args):
        pytest.fail("an incomplete or unrelated profile changed public slot admission")

    monkeypatch.setattr(multi_bl, "rank_guarded_slots", unexpected_ranking)
    result = package_b3(binding.source, B3Plan(force_semantic_table=True), tmp_path,
                        candidate_id=sha256_id(b"original order"), multi_bl=binding,
                        guarded_profiles=(incomplete, rebased))
    assert result.status == "published"
    assert "slot_profile_id" not in result.chain_multi_bl["stats"]


def test_ambiguous_physical_alias_and_two_page_target_keep_lookup():
    u, b = candidate()
    dest = b.source.units()[1]
    for units in (
        (u, dest, replace(dest, uid="alias", key=replace(dest.key, page_addr0=TARGET + 0x1000))),
        (u, replace(dest, key=replace(dest.key, page_addr1=TARGET + 0x400))),
        (u, replace(dest, key=replace(dest.key, page_addr0=TARGET + 0x1000))),
    ):
        src = CacheSnapshot(b.source.snapshot_id, b.source.header, b.source.header_bytes, units)
        ctx = replace(b, lookup=replace(b.lookup, source=src))
        assert chain_public(linked(ctx), ctx)["refusals"] == {"no_compatible_public_target": 1}


def test_generic_capture_needs_only_a_matching_dispatcher(monkeypatch):
    from scopt.multi_bl import prepare_multi_bl

    _, b = candidate()
    plan = SimpleNamespace(modifiers_known=True, virtuals_status="empty", entries=())
    monkeypatch.setattr("scopt.multi_bl.resolve_for_snapshot", lambda *args, **kwargs: (b.image, plan))
    head = b.source.header
    for signature in (head.runtime_signature, 1):
        ri = SimpleNamespace(tb_ret_off=24, code_address=head.code_address, runtime_signature=signature)
        src = replace(b.source, run_info=ri)
        if signature == head.runtime_signature:
            assert prepare_multi_bl(replace(b.lookup, source=src)).witness is None
        else:
            with pytest.raises(ValueError, match="dispatcher"):
                prepare_multi_bl(replace(b.lookup, source=src))



def test_external_reference_from_new_native_generation_blocks_public_edit():
    u, b = candidate()
    other = b.source.units()[1]
    refer = replace(u.sites[0], value=b.source.header.code_address + u.tc_offset + 1)
    link = linked(b)
    link.effective = {other.uid: replace(other, content_hash="new generation", sites=(refer,))}
    assert chain_public(link, b)["public_sites"] == 0


def test_memoryless_packed_call_requires_opt_in_and_relocates_the_cold_reset():
    from scopt.link import LinkResultV2, TB_ALIGN, round_up

    source, binding = candidate()
    public = linked(binding).units
    # A firmware directory immediately follows the source. The original
    # lookup fits, but there is no space left for the 20-byte cold exit.
    def packed_link():
        return LinkResultV2(True, binding.source.header, public,
                            firmware_table_offset=source.end_offset, firmware_table_size=32)

    control = packed_link()
    assert chain_public(control, binding)["refusals"] == {"slot_or_space_unavailable": 1}
    assert control.units == public
    output = packed_link()
    placement = round_up(output.max_end, TB_ALIGN)
    row = chain_public(output, replace(binding, append_packed=True))
    assert row["relocated_public_sites"] == row["public_sites"] == 1
    assert row["refusals"] == {}
    caller, callee = output.units
    assert callee == public[1]
    record = ScRecord.from_bytes(caller.record)
    assert record.checksum_ok and record.tb_offset == placement == caller.new_tb_offset
    assert record.tc_offset - placement == source.tc_offset - source.tb_offset
    assert record.end_offset == record.tc_offset + len(caller.body)
    assert caller.body[record.tc_size:] == source.search
    base = binding.source.header.code_address
    tc = base + record.tc_offset
    field, reset = record.jmp_insn_offset[0], record.jmp_reset_offset[0]
    jump, = sweep(caller.body[field - 1:field + 4], tc + field - 1)
    marker, descriptor, dispatch = sweep(caller.body[reset:record.tc_size], tc + reset)
    assert (tc + field) % 4 == 0 and jump.branch_target == tc + reset
    assert marker.raw == RESET_NOP and descriptor.rip_target == base + placement
    assert dispatch.branch_target == binding.tb_ret


def test_public_branch_preserves_live_lr_without_promoting_an_immediate_call(tmp_path):
    from scopt.canon import sha256_id
    from scopt.link import B3Plan
    from scopt.memory_bl import MemoryBL
    from scopt.validate import package_b3

    # nop; b.w #0x2006. The native body stores PC and can_do_io; LR remains live.
    u, b = candidate("c6 45 fc 01 c7 45 3c 06 20 00 00", guest=bytes.fromhex("00 bf 01 f0 00 b8"))
    assert not chain_public(linked(b), b)["affected"]
    from scopt.memory_specialization import MemorySpecialization

    binding = MemoryBL(b.lookup, b.image, b.pc_modifiers, b.witness, b.tb_ret, helpers={},
                       specialization=MemorySpecialization(b.source.snapshot_id, b.source.header.runtime_signature, "synthetic"),
                       entry_bits=5, read_tag=0, write_tag=8, addend=24, chain_calls=False, chain_branches=True)
    result = package_b3(b.source, B3Plan(force_semantic_table=True), tmp_path, candidate_id=sha256_id(b"branch"),
                        memory_bl=binding)
    assert result.status == "published" and result.chain_direct_b["affected"] == [u.uid]
    assert result.chain_memory_bl is None and result.link.direct_b_slots == 1
    record = ScRecord.from_bytes(result.link.units[0].record)
    (tail,) = lookup_tails(u)
    body = result.link.units[0].body
    assert body[:tail.off] == u.code[:tail.off] and record.checksum_ok


def test_public_page_fallthrough_publishes_independently(tmp_path):
    from scopt.canon import sha256_id
    from scopt.formats.sc_records import read_sc
    from scopt.link import B3Plan
    from scopt.memory_bl import MemoryBL
    from scopt.validate import package_b3

    # A nop and adds finish at the last halfword before the next 1 KiB page.
    u, b = candidate("c6 45 fc 01 c7 45 3c 00 14 00 00", guest=bytes.fromhex("00 bf 01 31"),
                     pc=0x13fc, target=0x1400)
    from scopt.memory_specialization import MemorySpecialization

    binding = MemoryBL(b.lookup, b.image, b.pc_modifiers, b.witness, b.tb_ret, helpers={},
                       specialization=MemorySpecialization(b.source.snapshot_id, b.source.header.runtime_signature, "synthetic"),
                       entry_bits=5, read_tag=0, write_tag=8, addend=24, chain_calls=False, chain_fallthroughs=True)
    result = package_b3(b.source, B3Plan(force_semantic_table=True), tmp_path, candidate_id=sha256_id(b"fallthrough"),
                        memory_bl=binding)
    assert result.status == "published" and result.chain_page_fallthrough["affected"] == [u.uid]
    assert result.chain_memory_bl is None and result.chain_direct_b is None
    assert result.link.fallthrough_slots == 1
    persisted = read_sc(Path(result.artifact_dir) / "cache.sc", strict=True)
    assert persisted.record_bytes[0] == result.link.units[0].record != u.record


def test_fallthrough_decoder_requires_sequential_execution():
    from scopt.decode.thumb_sem import decode_one, fallthrough_target

    add = decode_one(bytes.fromhex("01 31"), 0x13fe)
    assert fallthrough_target(add) == 0x1400
    assert fallthrough_target(replace(add, condexec=0x08)) is None
    for bits in ("00 d0", "00 e0", "00 b1", "01 f0 00 f8", "70 47", "00 bd", "87 46", "08 bf", "00 df"):
        assert fallthrough_target(decode_one(bytes.fromhex(bits), 0x13fe)) is None


def test_offpage_branch_decoder_excludes_conditional_and_linking_forms():
    from scopt.decode.thumb_sem import decode_one, direct_branch_target, direct_call_target

    branch = decode_one(bytes.fromhex("00 e6"), PC)
    assert direct_branch_target(branch) == 0xc04
    assert direct_branch_target(replace(branch, condexec=0x08)) is None
    assert direct_branch_target(decode_one(bytes.fromhex("00 e0"), 0xfffff000)) == 0xfffff004
    assert direct_call_target(decode_one(bytes.fromhex("00 f0 00 f8"), 0x80000000)) == 0x80000004
    for bits in ("00 d0", "01 f0 00 f8", "70 47"):
        assert direct_branch_target(decode_one(bytes.fromhex(bits), PC)) is None


@pytest.mark.parametrize("encoding", ("00 d0", "00 d1", "00 b1", "00 b9"))
def test_two_way_guest_exit_needs_both_decoded_targets_and_an_existing_same_page_slot(encoding):
    from scopt.decode.thumb_sem import conditional_branch_target, decode_one
    from scopt.multi_bl import _guest_transfer

    insn = bytes.fromhex(encoding)
    pc = 0x800013fa
    # The conditional instruction at 0x13fc has a taken target at 0x1400.
    # The immediately following halfword at 0x13fe is still on its own page.
    u, b = candidate(guest=bytes.fromhex("00 bf") + insn, pc=pc, target=pc + 6)
    taken, = u.static_exits
    other = StaticExit(1, True, 1, pc + 4)
    def transfer(exits):
        return _guest_transfer(replace(u, static_exits=exits), b.image, 10, single=False, kind="conditional")
    assert transfer((taken, other)).vaddr == pc + 2
    for exits in ((taken,), (other, taken), (replace(taken, dest_vaddr=pc + 8), other),
                  (taken, replace(other, dest_vaddr=pc + 6)), (taken, replace(other, slot=0)),
                  (taken, replace(other, direct=False)), (taken, replace(other, insn_idx=0))):
        assert transfer(exits) is None
    assert conditional_branch_target(replace(decode_one(insn, pc + 2), condexec=8)) is None
    for bits in ("00 e0", "70 47", "01 f0 00 f8", "00 df", "00 bf"):
        assert conditional_branch_target(replace(decode_one(bytes.fromhex(bits), pc), condexec=0)) is None


@pytest.mark.parametrize('pinned', (None, 'descriptor', 'body', 'missing_metadata'))
def test_packed_public_source_moves_past_all_occupied_spans(pinned):
    from scopt.link import LinkResultV2, round_up
    from scopt.multi_bl import _chain_public

    u, binding = candidate()
    # Use the same packed public source for each test. A stand-in emitter
    # exercises layout separately from the instruction-by-instruction load proof.
    u = replace(u, ldst=(object(),))
    target = binding.source.units()[1]
    ca = binding.source.header.code_address
    if pinned in ('descriptor', 'body'):
        inbound = replace(u.sites[0], value=ca + (u.tb_offset if pinned == 'descriptor' else u.tc_offset + 1))
        target = replace(target, sites=(inbound,))
    elif pinned == 'missing_metadata':
        target = replace(target, meta_status='missing')
    src = replace(binding.source, _units=(u, target))
    binding = replace(binding, lookup=replace(binding.lookup, source=src))
    output = LinkResultV2(True, src.header, linked(binding).units,
                          firmware_table_offset=0x1000, firmware_table_size=213)
    floor = round_up(output.max_end, 64)

    def emit(unit, tail, binding, last, limit, reasons, *, new_tb=None):
        place = unit.tb_offset if new_tb is None else new_tb
        tc = place + unit.tc_offset - unit.tb_offset
        body = unit.code + bytes(800) + unit.search
        if tc + len(body) > limit:
            reasons['slot_or_space_unavailable'] += 1
            return None
        rec = ScRecord.from_bytes(unit.record).replace(tb_offset=place, tc_offset=tc,
                                                       tc_size=len(unit.code) + 800, end_offset=tc + len(body))
        return rec.to_bytes(fix_checksum=True), body

    row = _chain_public(output, binding, emit, slot_attr='ram_bl_slots', with_memory=True)
    if pinned is None:
        assert row['relocated_public_sites'] == row['public_sites'] == 1
        assert output.units[0].new_tb_offset == floor
        assert output.move_map()[u.uid]['delta'] == floor - u.tb_offset
        assert row['refusals'] == {}
    else:
        assert row['public_sites'] == 0
        assert output.units[0].new_tb_offset == u.tb_offset
        assert sum(row['refusals'].values()) == 1
