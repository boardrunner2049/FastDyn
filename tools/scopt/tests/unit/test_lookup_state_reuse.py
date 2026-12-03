from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

from scopt.analysis.return_edges import THUMB_BIT
from scopt.formats.enums import Encoding, SiteKind
from scopt.formats.envlayout_v1 import EnvField, EnvLayout
from scopt.ids import TBKey
from scopt.link import UnitLink
from scopt.lookup_state_reuse import LookupStateBindings, _unit_edits, rebind_public
from scopt.model.unit import Bindings, HelperBinding, PoolEntry, Site


BASE = 0x10000
HELPER = 0x50000
SPECIALIZED = 0x60000


def candidate(prefix):
    # Read the return address from LR, write PC, then do the usual indirect lookup.
    prefix += bytes.fromhex("8b 45 38 89 45 3c 48 89 ef")
    call = len(prefix)
    body_end = call + 8
    slot = (body_end + 7) & ~7
    disp = slot - (call + 6)
    code = prefix + b"\xff\x15" + disp.to_bytes(4, "little") + b"\xff\xe0"
    code += b"\x90" * (slot - body_end) + HELPER.to_bytes(8, "little")
    site = Site(call + 2, call, 4, Encoding.POOL_INDIRECT, SiteKind.HELPER_CALL, 1, HELPER, 0, disp)
    goto = Site(call + 6, call + 6, 0, Encoding.NONE, SiteKind.GOTO_PTR, 0, 0, 0, 0)
    unit = SimpleNamespace(
        uid="unit", tc_offset=0, code=code, search=b"recovery", record=b"unchanged descriptor",
        key=TBKey(0x300, None, 0x10, THUMB_BIT | 0x400, 0),
        body_end=body_end, ldst_end=body_end, pool_start=slot, pool_end=len(code), sites=(site, goto),
        pool=(PoolEntry(site.field_off, slot, 2, 1, -4, HELPER),), ldst=(), reloc=SimpleNamespace(relocatable=True),
        bindings=Bindings((HelperBinding(1, "lookup_tb_ptr", "qemu", "helper_lookup_tb_ptr", 6, HELPER),)),
        meta_status="ok", inline_start=None, stub_start=None, native_fragments=(), splice_applied=False,
    )
    unit.tb_offset = 0
    unit.end_offset = len(unit.code + unit.search)
    src = SimpleNamespace(unit=lambda uid: unit, units=lambda: (unit,),
                          header=SimpleNamespace(code_address=BASE, code_size=0x1000))
    layout = EnvLayout.build(exe_sha256="sha256:" + 64 * "0", sizes={}, env_offset_in_cpu=128,
                             neg_offset_in_cpustate=16,
                             fields=(EnvField("regs", "env", 0, 64, 4, (16,)),
                                     EnvField("thumb", "env", 64, 4, 4),
                                     EnvField("condexec_bits", "env", 68, 4, 4)))
    wrappers = {(0x10, THUMB_BIT | 0x400, False): (SPECIALIZED, "exact"),
                (0x10, 0x400, True): (SPECIALIZED + 16, "live_thumb")}
    return unit, LookupStateBindings(src, layout, "cortex-m4", "qemu", HELPER, wrappers)


def test_binds_public_pool_only_and_preserves_dynamic_return():
    for prefix, expected, symbol in [(b"", SPECIALIZED, "exact"),
                                     (bytes.fromhex("89 45 40"), SPECIALIZED + 16, "live_thumb")]:
        unit, bindings = candidate(prefix)
        body = unit.code + unit.search
        original = UnitLink("unit", 0, 8, 8, unit.record, body)
        link = SimpleNamespace(ext=None, units=(original,), variants=(), firmware_regions=())
        report = rebind_public(link, bindings)
        assert report["wrappers"] == {symbol: 1}
        assert report["public_sites"] == report["public_units"] == 1
        assert link.units[0].body == (body[:unit.pool_start] + expected.to_bytes(8, "little")
                                      + body[unit.pool_start + 8:])
        assert original.body == body and link.units[0].record == original.record


def test_changed_prefix_or_private_copy_leaves_binding_generic():
    unit, bindings = candidate(b"")
    original = UnitLink("unit", 0, 8, 8, unit.record, unit.code + unit.search)
    for linked, variants in [(replace(original, body=b"\x90" + original.body[1:]), ()),
                             (original, (SimpleNamespace(src_uid=unit.uid),))]:
        link = SimpleNamespace(ext=None, units=(linked,), variants=variants, firmware_regions=())
        assert rebind_public(link, bindings)["public_sites"] == 0
        assert link.units == (linked,)


def test_refuses_shared_slot_bad_mapping_and_unknown_effect():
    unit, bindings = candidate(b"")
    unit.pool += (replace(unit.pool[0], user_field_off=2),)
    assert not _unit_edits(unit, bindings, Counter())
    unit, bindings = candidate(b"")
    assert not _unit_edits(unit, replace(bindings, helper=HELPER + 1), Counter())
    unit, bindings = candidate(bytes.fromhex("89 03"))
    assert not _unit_edits(unit, bindings, Counter())


def test_external_public_pool_reference_is_preserved():
    unit, bindings = candidate(b"")
    pointer = replace(unit.sites[0], value=BASE + unit.pool_start + 4)
    other = SimpleNamespace(tb_offset=0x100, end_offset=0x200, sites=(pointer,), pool=())
    bindings.source.units = lambda: (unit, other)
    original = UnitLink("unit", 0, 8, 8, unit.record, unit.code + unit.search)
    link = SimpleNamespace(ext=None, units=(original,), variants=(), firmware_regions=())
    result = rebind_public(link, bindings)
    assert result["public_sites"] == 0
    assert result["refusals"] == {"external_interior_reference": 1}
    assert link.units == (original,)


def test_native_recompilation_can_introduce_a_new_reference_to_a_lookup_pool():
    unit, bindings = candidate(b"")
    other = SimpleNamespace(uid="foreign", content_hash="before", tb_offset=0x100, end_offset=0x200,
                            sites=(), pool=())
    changed = SimpleNamespace(**{**vars(other), "content_hash": "after",
                                 "sites": (replace(unit.sites[0], value=BASE + unit.pool_start),)})
    bindings.source.units = lambda: (unit, other)
    bindings.source.unit = {unit.uid: unit, other.uid: other}.__getitem__
    original = UnitLink(unit.uid, 0, 8, 8, unit.record, unit.code + unit.search)
    link = SimpleNamespace(ext=None, units=(original,), variants=(), firmware_regions=(),
                           effective={other.uid: changed})
    assert rebind_public(link, bindings)["refusals"] == {"external_interior_reference": 1}
    assert link.units == (original,)


def test_published_cache_rebinds_only_proven_site_and_records_no_change(tmp_path):
    import json
    from pathlib import Path

    from scopt.canon import sha256_id
    from scopt.formats.sc_records import read_sc
    from scopt.formats.sc_semantic import FEAT_REWRITTEN, read_semantic_cache
    from scopt.formats.supercache import canonical_snapshot_id
    from scopt.link import B3Plan, _artifact_id8
    from scopt.model.cache_snapshot import CacheSnapshot
    from scopt.validate import package_b3
    from tests.synth.builders import SynthUnit
    from tests.synth.fake_snapshot import fake_snapshot

    # Rebinding here requires the SMT proof of the restored condexec bytes.
    source, bindings = candidate(bytes.fromhex("83 45 44 01 83 6d 44 01"))
    encoded = SynthUnit(key=source.key, tb_offset=256, code=source.code,
                        guest_bytes=b"\x70\x47", search=b"", meta={
                            "sites": source.sites, "pool": source.pool,
                            "body_end": source.body_end, "ldst_end": source.ldst_end,
                            "pool_start": source.pool_start})
    fake = fake_snapshot([encoded])
    unit = replace(fake.units()[0], bindings=source.bindings)
    snap = CacheSnapshot(fake.snapshot_id, fake.header, fake.header.to_bytes(), (unit,))
    bindings.source = snap
    for count in (1, 0):
        if count == 0:
            bindings.wrappers = {}
        result = package_b3(snap, B3Plan(force_semantic_table=True), tmp_path, candidate_id=sha256_id(bytes([count])),
                            lookup_bindings=bindings)
        assert result.status == "published"
        output = Path(result.artifact_dir)
        receipt = json.loads((output / "compile-receipt.json").read_bytes())
        assert receipt["lookup_state_reuse"]["n_edits"] == count
        assert receipt["lookup_state_reuse"]["outcome"] == ("candidate" if count else "no_change")
        assert receipt["output_snapshot_id"] == canonical_snapshot_id(output / "cache.sc")
        cache = read_sc(output / "cache.sc")
        ext = read_semantic_cache(output / "cache.sc").ext
        assert ext.artifact_id8 == _artifact_id8(ext, result.link.units, ())
        assert bool(cache.header.reserved & FEAT_REWRITTEN) == bool(count)
        sidecar = json.loads((output / "cache.sc.scopt.json").read_bytes())
        assert ext.artifact_id8.hex() == sidecar["x_ext_artifact_id8"]
        expected = SPECIALIZED if count else HELPER
        assert cache.bodies[0] == unit.code[:source.pool_start] + expected.to_bytes(8, "little") + unit.search


def test_exclusive_pass_selection_rejects_extra_link_pass(tmp_path):
    from click.testing import CliRunner
    from scopt.commands.optimize import optimize_cmd

    for stage in ("host-inline", "firmware-inline", "host-inline=maximal"):
        result = CliRunner().invoke(optimize_cmd, [str(tmp_path), "-O4", "--store", str(tmp_path),
                                                   "--only", stage, "--lookup-state-reuse"])
        assert result.exit_code == 2
        assert "cannot run with --only" in result.output
