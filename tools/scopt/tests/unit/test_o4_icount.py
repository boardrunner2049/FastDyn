from dataclasses import replace
from types import SimpleNamespace

import pytest

from scopt.decode.search import decode_search, encode_search
from scopt.formats.sc_records import ScRecord
from scopt.formats.sc_semantic import ExtTable
from scopt.ids import TBKey
from scopt.link import LinkFailure, LinkResultV2, UnitLink
from scopt.model.cache_snapshot import CacheSnapshot
from scopt.model.unit import Fixup
from scopt.o4_icount import PublicIcount, prepare_public_icount, rewrite_public_icount
from scopt.passes.icount_entry_sfb import CF_NOIRQ, CF_USE_ICOUNT, SFB_SHIFT
from tests.synth.builders import SynthUnit
from tests.synth.fake_snapshot import fake_snapshot
from tests.unit.test_icount_entry_sfb import _old_entry


def fixture(flags=(CF_USE_ICOUNT, CF_USE_ICOUNT), *, bad_instruction=False, helper_slot=False, packed=False):
    sources = []
    for index, bits in enumerate(flags):
        pc = 0x804000 + 8 * index
        entry = _old_entry("ebx", 1)
        code = entry + bytes.fromhex("90 90 90 90 c3")
        if index == 0 and packed:
            code += b"\x90" * 32
        if index == 0 and bad_instruction:
            code = bytes.fromhex("90") + code[1:]
        meta = {"insn0_start": len(entry)}
        if helper_slot and index == 0:
            # RIP-relative call followed by its aligned eight-byte helper address.
            slot = 32
            disp = slot - (len(code) + 6)
            code += b"\xff\x15" + disp.to_bytes(4, "little", signed=True)
            code += b"\x90" * (slot - len(code)) + (4096).to_bytes(8, "little")
            meta["pool_start"] = slot
        search = encode_search([((pc, 0, 0), len(code))], False, pc=pc)
        sources.append(SynthUnit(TBKey(pc, None, 0, 0, bits), 256 + 256 * index, code,
                                 search=search, guest_bytes=b"\x00\xbf", vaddr=pc,
                                 meta=meta))
    data = fake_snapshot(sources)
    src = CacheSnapshot(data.snapshot_id, data.header, data.header.to_bytes(), data.units(),
                        run_info=SimpleNamespace(highwater_off=4096))
    units = tuple(UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record, u.code + u.search)
                  for u in src.units())
    return PublicIcount(src), LinkResultV2(ok=True, header=src.header, units=units)


def test_mixed_icount_branches_and_search_rows():
    binding, link = fixture((CF_USE_ICOUNT, CF_NOIRQ | CF_USE_ICOUNT, 0))
    before = link.units
    result = rewrite_public_icount(link, binding)
    assert result["affected"] == [before[0].uid] and result["refusals"] == {"no_icount_poll": 2}
    assert link.units[1:] == before[1:]
    old, new = (ScRecord.from_bytes(item.record) for item in (before[0], link.units[0]))
    assert old.tc_offset == new.tc_offset and new.tc_size == old.tc_size + SFB_SHIFT
    old_rows = decode_search(before[0].body[old.tc_size:], 1, False, pc=old.pc)
    new_rows = decode_search(link.units[0].body[new.tc_size:], 1, False, pc=new.pc)
    assert new_rows[0] == replace(old_rows[0], host_end=old_rows[0].host_end + SFB_SHIFT)


@pytest.mark.parametrize("case", ["valid", "unwitnessed", "wrong_original", "other_edit", "arena"])
def test_icount_preserves_only_verified_external_helper_rebindings(case):
    binding, link = fixture(helper_slot=True)
    first, second = link.units
    unit = binding.source.unit(first.uid)
    slot = unit.pool_start
    target = binding.source.header.code_address + unit.tc_offset if case == "arena" else 8192
    body = bytearray(first.body)
    body[slot:slot + 8] = target.to_bytes(8, "little")
    if case == "other_edit":
        body[-1] ^= 1
    original = 4097 if case == "wrong_original" else 4096
    witness = () if case == "unwitnessed" else ((slot, original, target),)
    first = replace(first, body=bytes(body), rebound_helper_slots=witness)
    link.units = (first, second)
    stats = rewrite_public_icount(link, binding)
    if case == "valid":
        shifted = slot + SFB_SHIFT
        out = link.units[0]
        assert first.uid in stats["affected"]
        assert out.rebound_helper_slots == ((shifted, original, target),)
        assert out.body[shifted:shifted + 8] == body[slot:slot + 8]
        assert out.body[unit.insn0_start + SFB_SHIFT:shifted] == body[unit.insn0_start:slot]
    else:
        assert stats["affected"] == [second.uid]
        assert link.units[0] == first


@pytest.mark.parametrize("barrier", ["private", "changed", "foreign", "fixup", "no_room", "shape"])
def test_sfb_leaves_ineligible_entries_in_place(barrier):
    binding, link = fixture(bad_instruction=barrier == "shape")
    first, second = link.units
    if barrier == "private":
        member = SimpleNamespace(source_uid=first.uid)
        link.firmware_regions = (SimpleNamespace(members=[member], start_offset=2048),)
    elif barrier == "changed":
        first = replace(first, body=first.body[:-1] + b"\x01")
        link.units = (first, second)
    elif barrier == "foreign":
        u, v = binding.source.units()
        site = SimpleNamespace(value=binding.source.header.code_address + u.tc_offset + 1)
        binding = PublicIcount(replace(binding.source, _units=(u, replace(v, sites=(site,)))))
    elif barrier == "fixup":
        u, v = binding.source.units()
        target = binding.source.header.code_address + u.tc_offset + 1
        ref = Fixup(0, 4, "rel_minus_delta", 0, "other", target)
        effective = replace(v, reloc=replace(v.reloc, fixups=(ref,)))
        link.effective = {v.uid: effective}
    elif barrier == "no_room":
        old_end = ScRecord.from_bytes(first.record).end_offset
        link.firmware_table_offset = old_end
    result = rewrite_public_icount(link, binding)
    assert result["affected"] == [second.uid] and link.units[0] == first


def test_incomplete_foreign_reference_metadata_preserves_all_entries():
    binding, link = fixture()
    u, v = binding.source.units()
    source = replace(binding.source, _units=(u, replace(v, reloc=replace(v.reloc, relocatable=False))))
    before = link.units
    stats = rewrite_public_icount(link, PublicIcount(source))
    assert stats["affected"] == [] and link.units == before
    assert stats["refusals"] == {"incomplete_foreign_reference_metadata": 2}


def test_extension_identifier_is_updated_for_new_public_bytes():
    from scopt.link import _artifact_id8

    binding, link = fixture()
    link.ext = ExtTable()
    old = _artifact_id8(link.ext, link.units, link.variants)
    assert rewrite_public_icount(link, binding)["public_sites"] == 2
    assert link.ext.artifact_id8 == _artifact_id8(link.ext, link.units, link.variants) != old


def test_preparation_refuses_capture_without_icount():
    with pytest.raises(ValueError, match="instruction-counted"):
        prepare_public_icount(SimpleNamespace(run_info=SimpleNamespace(flags=0)))


def test_signed_remaining_budget_matches_combined_word():
    z3 = pytest.importorskip("z3")
    low, high = z3.BitVecs("icount_low icount_high", 16)
    debit = z3.BitVec("icount_debit", 32)
    old = z3.Concat(high, low) - debit < 0
    new = z3.ZeroExt(16, low) - debit < z3.ZeroExt(16, high)
    solver = z3.Solver()
    solver.add(z3.Or(high == 0, high == 65535), debit >= 1, debit <= 512, old != new)
    assert solver.check() == z3.unsat
    # The pending/high case depends on every real translated block executing >=1 instruction.
    solver = z3.Solver()
    solver.add(low == 65535, high == 65535, debit == 0, old != new)
    assert solver.check() == z3.sat


@pytest.mark.parametrize("case", ["move", "cold", "full", "descriptor", "code", "destination",
                                  "untracked_edit", "private_layout", "rolled_back"])
def test_packed_relocation_preserves_public_entries(case):
    from scopt.link import TB_ALIGN, relocate_unit, round_up
    from scopt.passes.icount_entry_sfb import sfb_rebuild

    binding, link = fixture((CF_USE_ICOUNT, 0), packed=True)
    first, second = link.units
    source = binding.source
    u, v = source.units()
    assert u.end_offset == v.tb_offset
    tail = round_up(v.end_offset, TB_ALIGN)
    if case in ("descriptor", "code", "destination"):
        target = {"descriptor": u.tb_offset, "code": u.tc_offset, "destination": tail}[case]
        ref = SimpleNamespace(value=source.header.code_address + target)
        source = replace(source, _units=(u, replace(v, sites=(ref,))))
    elif case == "full":
        source = replace(source, run_info=SimpleNamespace(highwater_off=tail + 16))
    elif case == "rolled_back":
        link.rollbacks = (LinkFailure(u.uid, "placement", "kept at the captured address"),)
    elif case == "private_layout":
        link.ext = ExtTable()
    elif case == "untracked_edit":
        second = replace(second, body=b"X" + second.body[1:])
        link.units = (first, second)
    selected = frozenset() if case == "cold" else frozenset([u.uid])
    stats = rewrite_public_icount(link, PublicIcount(source, selected))
    if case == "move":
        rebuilt = sfb_rebuild(u, source.header.code_address).unit
        assert link.units[0] == relocate_unit(rebuilt, tail)
        assert stats["relocated_sites"] == 1
        assert link.move_map()[u.uid]["slot"] == first.slot
    else:
        assert link.units[0] == first
        assert stats["relocated_sites"] == 0
    assert link.units[1] == second
