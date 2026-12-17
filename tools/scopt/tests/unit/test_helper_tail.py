from dataclasses import replace
from types import SimpleNamespace

import pytest

from scopt.decode.symbols import ElfImage, ElfSegment, ElfSymbol, Maps
from scopt.formats.enums import Encoding, SiteKind
from scopt.helper_tail import ENDBR64, HelperTailBindings, TailTarget, _resolve, fold_helper_tails
from scopt.link import UnitLink
from scopt.model.unit import Bindings, HelperBinding, PoolEntry, Site


BASE, WRAPPER, TARGET = 0x10000, 0x5020, 0x5060


def resolve(body, *, marker=ENDBR64, kind="STT_FUNC", writable=False, bias=0):
    base, source, target = 0x5000, WRAPPER + bias, TARGET
    data = bytearray(0x1000)
    data[WRAPPER - base:WRAPPER - base + len(body)] = body
    data[target - base:target - base + len(marker)] = marker
    functions = (ElfSymbol(WRAPPER, len(body), "helper_forward", "STT_FUNC"),
                 ElfSymbol(target, 8, "destination", kind))
    image = ElfImage("qemu", (ElfSegment(base, len(data), 0, len(data), 5),), functions, True)
    mode = "rwxp" if writable else "r-xp"
    maps = Maps.parse(f"{base+bias:x}-{base+bias+len(data):x} {mode} 00000000 00:00 0 /qemu\n")
    return _resolve(image, data, "/qemu", [maps], {("forward", source): (6, WRAPPER)})


@pytest.mark.parametrize("prefix", [b"", ENDBR64])
@pytest.mark.parametrize("opcode,width", [(b"\xeb", 1), (b"\xe9", 4)])
def test_accepts_only_fixed_tail_and_applies_load_bias(prefix, opcode, width):
    jump = TARGET - (WRAPPER + len(prefix) + 1 + width)
    targets = resolve(prefix + opcode + jump.to_bytes(width, "little", signed=True), bias=0x10000)
    assert targets == {("forward", WRAPPER + 0x10000):
                       TailTarget("helper_forward", "destination", TARGET + 0x10000)}


@pytest.mark.parametrize("body,opts", [
    (b"\xeb\xfe", {}), (b"\xeb\x3f", {}), (b"\x90\xeb\x3d", {}),
    (b"\xeb\x3e", {"marker": b"\x90" * 4}),
    (b"\xeb\x3e", {"kind": "STT_GNU_IFUNC"}), (b"\xeb\x3e", {"writable": True}),
])
def test_rejects_unproved_destination(body, opts):
    assert not resolve(body, **opts)


def fixture(*, prefix=b"", malformed=None):
    slot = 32
    body = bytearray(prefix)
    sites = []
    pool = []
    for i in range(2):
        off = len(body)
        rel = slot - (off + 6)
        body.extend(b"\xff\x15" + rel.to_bytes(4, "little"))
        sites.append(Site(off + 2, off, 4, Encoding.POOL_INDIRECT, SiteKind.HELPER_CALL, 1, WRAPPER, 0, rel))
        pool.append(PoolEntry(off + 2, slot, 2, 1, -4, WRAPPER))
    size = len(body)
    body.extend(bytes(slot - size) + WRAPPER.to_bytes(8, "little"))
    if malformed == "site":
        sites.append(sites[0])
    if malformed == "displacement":
        sites[0] = replace(sites[0], final_field=1)
    if malformed == "alias":
        pool.append(replace(pool[0], slot_off=slot-4))
    if malformed == "pointer":
        body[-1] = 4
    helper = HelperBinding(1, "forward", "qemu", "helper_forward", 6, WRAPPER)
    unit = SimpleNamespace(uid="u", tb_offset=0, tc_offset=0, end_offset=44,
                           meta_status="ok", reloc=SimpleNamespace(relocatable=True, fixups=()),
                           native_fragments=(), stub_start=None, pool_start=slot, pool_end=len(body),
                           ldst_end=size, code=bytes(body), search=b"info", record=b"rec", sites=sites,
                           pool=pool, bindings=Bindings((helper,)))
    snap = SimpleNamespace(units=lambda: (unit,), unit=lambda uid: unit,
                           header=SimpleNamespace(code_address=BASE, code_size=0x1000))
    binding = HelperTailBindings(snap, "qemu", {("forward", WRAPPER): TailTarget("helper_forward", "dest", TARGET)})
    original = UnitLink("u", 0, 0, 0, unit.record, unit.code + unit.search)
    link = SimpleNamespace(units=(original,), ext=None, firmware_regions=(), variants=())
    return unit, binding, link


def test_changes_one_literal_for_two_calls_and_preserves_return_sites_and_search():
    unit, binding, link = fixture()
    stats = fold_helper_tails(link, binding)
    assert (stats["public_sites"], link.folded_helper_slots, stats["pool_slots"]) == (2, 1, 1)
    assert stats["wrappers"] == {"helper_forward": 2}
    assert link.units[0].body == unit.code[:32] + TARGET.to_bytes(8, "little") + unit.search
    assert link.units[0].record == unit.record


@pytest.mark.parametrize("malformed", ["site", "displacement", "alias", "pointer"])
def test_disagreement_blocks_the_entire_shared_slot(malformed):
    unit, binding, link = fixture(malformed=malformed)
    assert fold_helper_tails(link, binding)["public_sites"] == 0
    assert link.units[0].body == unit.code + unit.search


def test_native_address_taken_without_matching_capture():
    # lea rax,[rip+25] takes the address of the same word at offset 32.
    _, binding, link = fixture(prefix=bytes.fromhex("48 8d 05 19 00 00 00"))
    stats = fold_helper_tails(link, binding)
    assert stats["refusals"] == {"other_native_reader": 1}
    assert not stats["public_sites"]


@pytest.mark.parametrize("changed", ["moved", "private", "body", "foreign", "foreign_fixup"])
def test_skips_interacting_link_edits(changed):
    unit, binding, link = fixture()
    linked, = link.units
    if changed == "private":
        link.variants = (SimpleNamespace(src_uid="u"),)
    elif changed == "body":
        link.units = (replace(linked, body=linked.body + b"extra"),)
    elif changed == "moved":
        link.units = (replace(linked, new_tb_offset=128),)
    else:
        site = replace(unit.sites[0], value=BASE + unit.pool_start + 1)
        other = SimpleNamespace(tb_offset=128, end_offset=256, sites=(site,), pool=(), reloc=unit.reloc)
        if changed == "foreign_fixup":
            other.sites = ()
            other.reloc = SimpleNamespace(fixups=(SimpleNamespace(target_abs=site.value),))
        binding.source.units = lambda: (unit, other)
    assert not fold_helper_tails(link, binding)["public_sites"]


def _source_with_pool_call():
    from tests.unit.test_native_splice_scm import _short_branch_fixture

    _, source, request, base = _short_branch_fixture(())
    call = 64
    slot = 136
    helper = source.bindings.helpers[0]
    code = bytearray(source.code)
    relative = slot - (call + 6)
    code[call:call + 6] = b"\xff\x15" + relative.to_bytes(4, "little")
    code[slot:slot + 8] = helper.func.to_bytes(8, "little")
    site = Site(call + 2, call, 4, Encoding.POOL_INDIRECT, SiteKind.HELPER_CALL,
                helper.id, helper.func, 0, relative)
    source = replace(source, code=bytes(code), sites=(*source.sites, site), body_end=slot,
                     ldst_end=slot, pool_start=slot, pool=(PoolEntry(call + 2, slot, 2, 1, -4, helper.func),))
    return source, request, base, call, slot


@pytest.mark.parametrize("case", ["surviving_call", "different_input", "modified_body", "owned_by_b3", "foreign_fixup"])
def test_specialization_follows_a_certified_splice(case):
    from scopt.formats.sc_records import ScRecord
    from scopt.helper_tail import rebind_helper_slots
    from scopt.link import LinkResultV2, relocate_unit
    from scopt.splice_layout import materialize_splices, splice_group_offsets

    source, request, base, call, slot = _source_with_pool_call()
    helper = source.bindings.helpers[0]
    native = materialize_splices(source, (request,), base)
    placed = relocate_unit(native, source.tb_offset + 512)
    rec = ScRecord.from_bytes(placed.record)
    compiled = replace(native, record=placed.record, tb_offset=rec.tb_offset, tc_offset=rec.tc_offset,
                       end_offset=rec.end_offset, code=placed.body[:rec.tc_size], search=placed.body[rec.tc_size:])
    published = replace(placed, old_tb_offset=rec.tb_offset)
    snapshot = SimpleNamespace(unit=lambda uid: source, units=lambda: (source,),
                               header=SimpleNamespace(code_address=base, code_size=65536))
    binding = HelperTailBindings(snapshot, helper.module, {})
    if case == "different_input":
        source = replace(source, content_hash="different")
    elif case == "modified_body":
        compiled = replace(compiled, code=bytes([compiled.code[0] ^ 1]) + compiled.code[1:])
        published = replace(published, body=compiled.code + compiled.search)
    link = LinkResultV2(ok=True, header=snapshot.header, units=(published,),
                        effective={source.uid: compiled})
    if case == "owned_by_b3":
        link.rewritten = {source.uid}
    elif case == "foreign_fixup":
        from scopt.model.unit import Fixup

        ref = Fixup(0, 4, "rel_minus_delta", 0, "other", base + compiled.tc_offset + 1)
        other = replace(source, uid="other", reloc=replace(source.reloc, fixups=(ref,)))
        link.effective[other.uid] = other
    target = TailTarget(helper.symbol, "specialized", TARGET)
    stats = rebind_helper_slots(link, binding, lambda unit: {call: target, request.call_off: target})
    expected = int(case == "surviving_call")
    assert stats["public_sites"] == expected
    shifted_slot = splice_group_offsets((request,))(slot)
    after, = link.units
    word = TARGET if expected else helper.func
    assert after.body == published.body[:shifted_slot] + word.to_bytes(8, "little") + published.body[shifted_slot + 8:]


@pytest.mark.parametrize("case", ["moved", "modified_body", "modified_record", "different_target",
                                  "foreign_original", "foreign_destination", "owned_by_b3"])
def test_specialization_after_whole_tb_relocation(case):
    from scopt.helper_tail import rebind_helper_slots
    from scopt.link import LinkResultV2, relocate_unit
    from scopt.model.unit import Fixup

    source, _, base, call, slot = _source_with_pool_call()
    helper = source.bindings.helpers[0]
    placed = relocate_unit(source, source.tb_offset + 512)
    if case == "modified_body":
        placed = replace(placed, body=placed.body[:-1] + bytes([placed.body[-1] ^ 1]))
    if case == "modified_record":
        placed = replace(placed, record=source.record)
    snapshot = SimpleNamespace(unit=lambda uid: source, units=lambda: (source,),
                               header=SimpleNamespace(code_address=base, code_size=65536))
    binding = HelperTailBindings(snapshot, helper.module, {})
    link = LinkResultV2(ok=True, header=snapshot.header, units=(placed,), effective={source.uid: source})
    if case == "owned_by_b3":
        link.rewritten = {source.uid}
    if case.startswith("foreign_"):
        interior = base + source.tc_offset + slot
        if case == "foreign_destination":
            interior += placed.delta
        ref = Fixup(0, 4, "rel_minus_delta", 0, "other", interior)
        link.effective["other"] = replace(source, uid="other", reloc=replace(source.reloc, fixups=(ref,)))
    target = TailTarget(helper.symbol, "specialized", TARGET)

    def choose(unit):
        if case == "different_target" and unit.tc_offset != source.tc_offset:
            return {}
        return {call: target}

    stats = rebind_helper_slots(link, binding, choose)
    after, = link.units
    assert stats["public_sites"] == int(case == "moved")
    assert after.record == placed.record
    expected = TARGET if case == "moved" else helper.func
    assert after.body == placed.body[:slot] + expected.to_bytes(8, "little") + placed.body[slot + 8:]


@pytest.mark.parametrize("case", ["placed", "rewritten", "missing_patch", "foreign_native", "bare", "rebound"])
def test_placed_tail_folding_checks_the_original_and_final_caller(case):
    from scopt.link import LinkResultV2, relocate_unit, rewrite_unit
    from scopt.passes.base import Patch

    source, _, base, call, slot = _source_with_pool_call()
    helper = source.bindings.helpers[0]
    targets = {(helper.name, helper.func): TailTarget(helper.symbol, "destination", TARGET)}
    snap = SimpleNamespace(unit=lambda uid: source, units=lambda: (source,),
                           header=SimpleNamespace(code_address=base, code_size=65536,
                                                  tb_size=source.tc_offset-source.tb_offset))
    bindings = HelperTailBindings(snap, helper.module, targets, {} if case == "bare" else targets)
    patches = (Patch(source.uid, call-2, b"\x90\x90", b"\x66\x90", "dho_nop", "test"),)
    current = rewrite_unit(source, patches) if case in ("rewritten", "missing_patch") else source
    placed = relocate_unit(current, source.tb_offset + 512)
    if case == "rebound":
        word = TARGET + 8
        placed = replace(placed, body=placed.body[:slot] + word.to_bytes(8, "little") + placed.body[slot+8:],
                         rebound_helper_slots=((slot, helper.func, word),))
    link = LinkResultV2(ok=True, header=snap.header, units=(placed,), effective={source.uid: current})
    if case == "rewritten":
        link.rewritten = {source.uid: patches}
    if case == "foreign_native":
        # Only a newly emitted private body refers into the final pool.
        addr = base + source.tc_offset + placed.delta + slot
        link.effective["other"] = source
        link.variants = (SimpleNamespace(src_uid="other", tb_offset=8192, tc_offset=8448,
                                        code=b"\x48\xb8" + addr.to_bytes(8, "little")),)
    stats = fold_helper_tails(link, bindings)
    if case in ("placed", "rewritten"):
        assert stats["public_sites"] == 1
        assert link.units[0].body == placed.body[:slot] + TARGET.to_bytes(8, "little") + placed.body[slot+8:]
    else:
        assert stats["public_sites"] == 0 and link.units == (placed,)


@pytest.mark.parametrize("moved", (False, True))
@pytest.mark.parametrize("case", ("retained", "argument_changed", "undeclared_bytes", "stale_patch"))
def test_recheck_helper_arguments_after_declared_public_rewrite(moved, case):
    from scopt.helper_tail import rebind_helper_slots
    from scopt.link import LinkResultV2, relocate_unit, rewrite_unit
    from scopt.passes.base import Patch

    source, _, base, call, slot = _source_with_pool_call()
    # A literal argument in an otherwise ordinary body. The selection function
    # accepts the original and rewritten proof only when their values agree.
    off = call - 5
    raw = b"\xbf\x01\0\0\0"
    source = replace(source, code=source.code[:off - 5] + raw + raw + source.code[call:])
    new = b"\xbf\x02\0\0\0" if case == "argument_changed" else b"\x90" * 5
    patch = Patch(source.uid, off, raw, new, "dho_nop", "test")
    current = rewrite_unit(source, (patch,))
    placed = relocate_unit(current, source.tb_offset + (512 if moved else 0))
    if case == "undeclared_bytes":
        placed = replace(placed, body=placed.body[:-1] + bytes((placed.body[-1] ^ 1,)))
    if case == "stale_patch":
        patch = replace(patch, old_bytes=bytes(len(raw)))
    snapshot = SimpleNamespace(unit=lambda uid: source, units=lambda: (source,),
                               header=SimpleNamespace(code_address=base, code_size=65536))
    helper = source.bindings.helpers[0]
    target = TailTarget(helper.symbol, "specialized", TARGET)
    link = LinkResultV2(ok=True, header=snapshot.header, units=(placed,),
                        effective={source.uid: current}, rewritten={source.uid: (patch,)})
    seen = []

    def choose(unit):
        seen.append(unit.code[off:call])
        # Evaluate the fixture's MOV EDI, imm32 and five-byte NOP sequence.
        value = None
        for pos in (off - 5, off):
            insn = unit.code[pos:pos + 5]
            if insn[0] == 0xbf:
                value = int.from_bytes(insn[1:], "little")
            else:
                assert insn == b"\x90" * 5
        return {call: target} if value == 1 else {}

    stats = rebind_helper_slots(link, HelperTailBindings(snapshot, helper.module, {}), choose)
    assert stats["pool_slots"] == int(case == "retained")
    if case in ("retained", "argument_changed"):
        assert seen == [raw, new]
    after, = link.units
    expected = TARGET if case == "retained" else helper.func
    assert after.body == placed.body[:slot] + expected.to_bytes(8, "little") + placed.body[slot + 8:]


@pytest.mark.parametrize("moved", [False, True])
@pytest.mark.parametrize("case", ["ok", "before", "after", "duplicate", "orphan", "mixed_pool",
                                  "wrong_reader", "overlapping", "outside", "alignment"])
def test_v2_accounts_only_exact_rebound_helper_words(moved, case):
    from scopt.link import relocate_unit
    from scopt.validate import _account_helper_slots

    source, _, base, call, slot = _source_with_pool_call()
    before = source.bindings.helpers[0].func
    linked = relocate_unit(source, source.tb_offset + (512 if moved else 0))
    word = (slot, before, TARGET)
    linked = replace(linked, body=linked.body[:slot] + TARGET.to_bytes(8, "little") + linked.body[slot + 8:],
                     rebound_helper_slots=(word,))
    if case == "before":
        linked = replace(linked, rebound_helper_slots=((slot, before + 1, TARGET),))
    elif case == "after":
        linked = replace(linked, rebound_helper_slots=((slot, before, TARGET - 1),))
    elif case == "duplicate":
        linked = replace(linked, rebound_helper_slots=(word, word))
    elif case == "orphan":
        source = replace(source, sites=())
    elif case == "mixed_pool":
        source = replace(source, pool=(*source.pool, replace(source.pool[0], user_field_off=1)))
    elif case == "wrong_reader":
        linked = replace(linked, body=linked.body[:call + 1] + b"\x25" + linked.body[call + 2:])
    elif case == "overlapping":
        source = replace(source, pool=(*source.pool, replace(source.pool[0], slot_off=slot - 4)))
    elif case == "outside":
        linked = replace(linked, rebound_helper_slots=((len(linked.body), before, TARGET),))
    elif case == "alignment":
        base += 1
    allowed = bytearray(len(linked.body))
    issues = _account_helper_slots(source, linked, base, allowed)
    assert bool(issues) == (case != "ok")
    if case == "ok":
        assert {i for i, mark in enumerate(allowed) if mark} == set(range(slot, slot + 8))


def test_rebinding_requires_public_equivalence_even_without_a_pass_manager_rewrite():
    from scopt.validate_sym.link_check import required_hostsym, u_label

    unit = SimpleNamespace(uid="caller", rebound_helper_slots=((24, 1, 2),))
    link = SimpleNamespace(units=(unit,), rewritten={})
    assert required_hostsym(link).equiv == (u_label("caller"),)
    link.rewritten = {"caller": ()}
    assert required_hostsym(link).equiv == (u_label("caller"),)
