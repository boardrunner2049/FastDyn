"""Inventory coverage, frequency provenance and exact TCG call ordinals."""

import json
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from scopt.decode.search import CF_PCREL
from scopt.formats.enums import Encoding, OpMarkKind, SiteKind
from scopt.formats.sc_records import ScRecord
from scopt.helper_spec import collect as collector
from scopt.model.unit import AnchoredPointer, Bindings, HelperBinding, OpMark, RelocInfo, Site


def unit_fixture():
    base = 0x400
    code = bytearray.fromhex('bf 07 00 00 00')  # mov edi,7
    sites, marks = [], []
    for kind, helper_id, target in [
        (SiteKind.HELPER_CALL, 1, 0x1800), (SiteKind.LDST_HELPER_CALL, 1, 0x1820),
        (SiteKind.HELPER_CALL, 1, 0x1800), (SiteKind.HELPER_CALL, 2, 0x1810),
        (SiteKind.HELPER_CALL, 3, 0x1830),
    ]:
        off = len(code)
        disp = target - (base + off + 5)
        code.extend(b'\xe8' + disp.to_bytes(4, 'little'))
        sites.append(Site(off + 1, off, 4, Encoding.REL32, kind, helper_id, target, 0, disp))
        if kind == SiteKind.HELPER_CALL:
            marks.append(OpMark(off, OpMarkKind.CALL, 0, helper_id))
    rec = ScRecord.from_bytes(bytes(ScRecord.SIZE)).replace(pc=0x8070, cs_base=16, flags=32, cflags=64)
    helpers = (HelperBinding(1, 'math', 'qemu', 'helper_math', 0, 0x1800),
               HelperBinding(2, 'ptr', 'qemu', 'helper_ptr', 0, 0x1810))
    return NS(tc_offset=0, uid='unit-A', record=rec.to_bytes(), sites=sites, opmarks=marks,
              code=bytes(code), ldst_end=len(code), bindings=Bindings(helpers), meta_status='ok',
              insn0_start=0, insns=(), pool=(), recovery=(), ldst=(),
              reloc=RelocInfo(True, (), ()), splice_applied=False, inline_start=None, stub_start=None)


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    unit = unit_fixture()
    snap = NS(snapshot_id='snapshot-A', runtime={'qemu_exe_stat': {'path':'/bin/qemu'}, 'qemu_sha256':'elf'},
              firmware_regions=(), header=NS(code_address=0x400), units=lambda: [unit])
    source = tmp_path / 'snapshot'
    source.mkdir()
    (source / 'snapshot.json').write_text(json.dumps({'snapshot_id': snap.snapshot_id}))
    (source / 'compiler-ir.v1').write_bytes(b'fixture IR')
    symbols = {name: NS(name=name, type='STT_FUNC', value=addr) for name, addr in
               [('helper_math', 0x1800), ('helper_ptr', 0x1810), ('load_slow', 0x1820)]}
    image = NS(symbol=symbols.get, lookup=lambda addr: ('load_slow', 0) if addr == 0x1820 else None)
    masks = {('math', 0x1800): (2 << 3, 0x1800), ('ptr', 0x1810): (6 << 3, 0x1810)}
    monkeypatch.setattr(collector, 'read_compiler_ir', lambda _: snap)
    monkeypatch.setattr(collector, 'symbols', lambda *args: image)
    monkeypatch.setattr(collector, 'signatures', lambda *args: (masks, ['maps']))
    monkeypatch.setattr(collector, 'mapped_vaddr', lambda maps, addr, path, image: addr)
    return source, snap, unit


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


@pytest.mark.parametrize('use_profile', (False, True))
def test_inventory_lists_every_annotation_and_keeps_generation_proof_only(snapshot, tmp_path, capsys, use_profile):
    source, snap, unit = snapshot
    profile = None
    if use_profile:
        profile = tmp_path / 'weights.json'
        doc = {'snapshot_id': snap.snapshot_id, 'schema': 'scopt.helper-call-profile/1', 'complete': True,
               'counts': [dict(unit=unit.uid, call_off=s.insn_off, count=i) for i, s in enumerate(unit.sites)]}
        profile.write_text(json.dumps(doc))
    out = tmp_path / 'collection'
    collector.collect(source, profile, tmp_path / 'qemu', out, inventory=True, quiet=True)
    assert not capsys.readouterr().out
    inventory = rows(out / 'all-sites.jsonl')
    assert [s['call_off'] for s in inventory] == [5, 10, 15, 20, 25]
    assert [s['helper'] for s in inventory] == ['helper_math', 'load_slow', 'helper_math', 'helper_ptr', None]
    assert [s['reason'] for s in inventory] == [None, 'backend_ldst_slow_path', 'no_proven_scalar_constant',
                                                'no_scalar_integer_arguments', 'missing_helper_binding']
    assert [s['site_calls'] for s in inventory] == (list(range(5)) if use_profile else [None] * 5)
    assert [s['kind'] for s in inventory].count('helper_call') == 4
    assert inventory[1]['selector'] is None
    assert [s['selector']['ordinal'] for s in inventory if s['selector']] == [0, 1, 2, 3]
    assert inventory[0]['selector'] == dict(pc=0x8070, cs_base=16, flags=32, cflags=64, ordinal=0)
    for s in inventory:
        assert s['code_sha256'] == collector.digest(unit.code)
        assert s['snapshot_id'] == snap.snapshot_id and s['unit'] == unit.uid
    facts = rows(out / 'site-facts.jsonl')
    assert len(facts) == 1 and facts[0]['call_off'] == 5 and facts[0]['constants'] == {'0': 7}
    if use_profile:
        assert facts[0]['site_calls'] == 0
    else:
        assert 'site_calls' not in facts[0]


@pytest.mark.parametrize(("target", "expected"), [
    (None, None), (5, "no_proven_scalar_constant"), (1, "unverified_unit_control_flow"),
])
def test_local_literal_proof_checks_backward_edges_after_last_candidate(snapshot, tmp_path, target, expected):
    source, _, unit = snapshot
    if target is not None:
        end = len(unit.code) + 2
        unit.code += bytes((0xeb, (target - end) & 0xff))
        unit.ldst_end = end
    out = tmp_path / "collection"
    collector.collect(source, None, tmp_path / "qemu", out, inventory=True, quiet=True)
    first = rows(out / "all-sites.jsonl")[0]
    assert first["call_off"] == 5 and first["reason"] == expected
    assert first["constants"] == ({"0": 7} if expected is None else {})


@pytest.mark.parametrize("entry", ["guest", "reset", "recovery", "ldst", "pool", "pool_second_word", "fixup", "lea", "movabs"])
@pytest.mark.parametrize("target,expected", [(0, None), (5, "no_proven_scalar_constant"),
                                              (1, "unverified_unit_control_flow")])
def test_helper_argument_entries(snapshot, tmp_path, entry, target, expected):
    source, snap, unit = snapshot
    base = snap.header.code_address + unit.tc_offset
    if entry == "guest":
        unit.insns = (NS(host_start=target),)
    elif entry == "reset":
        unit.record = ScRecord.from_bytes(unit.record).replace(jmp_reset_offset=(target, 0xffff)).to_bytes()
    elif entry == "recovery":
        unit.recovery = (NS(host_return_offset=target),)
    elif entry == "ldst":
        unit.ldst = (NS(raddr_off=target),)
    elif entry in ("pool", "pool_second_word"):
        slot = (len(unit.code) + 7) & ~7
        values = [base + target] if entry == "pool" else [0, base + target]
        unit.code = unit.code.ljust(slot, b"\x90") + b"".join(v.to_bytes(8, "little") for v in values)
        unit.pool = (NS(data0=values[0], slot_off=slot, nlong=len(values)),)
    elif entry == "movabs":
        unit.code += bytes.fromhex("48b8") + (base + target).to_bytes(8, "little")
        unit.ldst_end = len(unit.code)
    elif entry == "fixup":
        unit.reloc = replace(unit.reloc, fixups=(NS(target_abs=base + target, field_off=20, width=4),))
    else:
        disp = target - len(unit.code) - 7
        unit.code += bytes.fromhex("488d05") + disp.to_bytes(4, "little", signed=True)
        unit.ldst_end = len(unit.code)
    out = tmp_path / "collection"
    collector.collect(source, None, tmp_path / "qemu", out, inventory=True, quiet=True)
    first = rows(out / "all-sites.jsonl")[0]
    assert first["reason"] == expected
    assert first["constants"] == ({"0": 7} if expected is None else {})


@pytest.mark.parametrize("index,reason", [(0, None), (5, "no_proven_scalar_constant"),
                                           (6, "unverified_unit_control_flow")])
def test_pointer_site_index_is_resolved_to_the_defining_instruction(snapshot, tmp_path, index, reason):
    source, _, unit = snapshot
    unit.sites.append(Site(1, 0, 4, Encoding.IMM32_ZX, SiteKind.MOVI_CONST, 0, 7, 0, 7))
    unit.bindings = replace(unit.bindings, unchecked_host_pointers=(AnchoredPointer("heap", "p", index),))
    out = tmp_path / "collection"
    collector.collect(source, None, tmp_path / "qemu", out, inventory=True, quiet=True)
    call = next(r for r in rows(out / "all-sites.jsonl") if r["call_off"] == 5)
    assert call["reason"] == reason
    assert call["constants"] == ({"0": 7} if reason is None else {})


def test_inventory_records_unusable_original_unit_without_proofs(snapshot, tmp_path):
    source, _, unit = snapshot
    unit.meta_status = 'incomplete'
    out = tmp_path / 'collection'
    collector.collect(source, None, tmp_path / 'qemu', out, inventory=True, quiet=True)
    inventory = rows(out / 'all-sites.jsonl')
    assert len(inventory) == 5 and all(not site['constants'] for site in inventory)
    assert {site['reason'] for site in inventory if site['kind'] == 'helper_call'} == {'unit_metadata_unavailable'}
    assert not rows(out / 'site-facts.jsonl')


def test_exact_selector_requires_unambiguous_tb_and_matching_tcg_call_stream():
    unit = unit_fixture()
    context = collector.tb_context(unit)
    assert collector.exact_selectors(unit, context[:3] + (CF_PCREL,), 1) == ({}, 'pc_relative_tb')
    assert collector.exact_selectors(unit, context, 2) == ({}, 'ambiguous_tb_context')
    unit.opmarks[0] = replace(unit.opmarks[0], helper_id=2)
    assert collector.exact_selectors(unit, context, 1) == ({}, 'call_opmark_mismatch')
    unit.opmarks.pop()
    assert collector.exact_selectors(unit, context, 1) == ({}, 'call_opmark_count_mismatch')


def test_ambiguous_annotations_stay_visible_without_assigning_a_proof_or_ordinal(snapshot, tmp_path):
    source, _, unit = snapshot
    unit.sites.append(unit.sites[0])
    out = tmp_path / 'collection'
    collector.collect(source, None, tmp_path / 'qemu', out, inventory=True, quiet=True)
    inventory = rows(out / 'all-sites.jsonl')
    dup = [site for site in inventory if site['call_off'] == 5]
    assert len(dup) == 2 and all(site['reason'] == 'ambiguous_callsite' for site in dup)
    assert all(site['selector'] is None for site in inventory)
    assert not rows(out / 'site-facts.jsonl')


def test_model_only_site_requires_verified_env_only_call(snapshot, tmp_path, monkeypatch):
    source, snap, unit = snapshot
    helper = collector.M3_REBUILD
    binding = replace(unit.bindings.helpers[1], symbol=helper)
    unit.bindings = Bindings((unit.bindings.helpers[0], binding))
    image = NS(symbol=lambda name: NS(type='STT_FUNC', value=binding.func) if name == helper else None,
               lookup=lambda addr: None)
    monkeypatch.setattr(collector, 'symbols', lambda *args: image)
    mask = {('ptr', binding.func): (6 << 3, binding.func)}
    monkeypatch.setattr(collector, 'signatures', lambda *args: (mask, ['maps']))
    for label, model, bad_return in [('accepted', 'cortex-m3', False), ('off', None, False),
                                     ('mismatch', 'cortex-m4', False), ('wrong-abi', 'cortex-m3', True)]:
        if bad_return:
            mask[('ptr', binding.func)] = ((6 << 3) | 2, binding.func)
        out = tmp_path / label
        collector.collect(source, None, tmp_path / 'qemu', out, inventory=True, quiet=True, helper_model=model)
        facts = rows(out / 'site-facts.jsonl')
        if label == 'accepted':
            fact, = facts
            assert (fact['helper'], fact['model'], fact['constants']) == (helper, 'cortex-m3', {})
            assert fact['call_off'] == unit.sites[3].insn_off
        else:
            assert not facts
