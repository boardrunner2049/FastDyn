import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from scopt.canon import sha256_id
from scopt.commands.optimize import optimize_cmd
from scopt.decode.symbols import ElfImage, ElfSegment, ElfSymbol, Maps
from scopt.decode.x86 import decode_one
from scopt.formats.artifact import verify_manifest
from scopt.formats.enums import SiteKind
from scopt.formats.sc_records import ScRecord, read_sc
from scopt.formats.sc_semantic import FEAT_REWRITTEN, read_semantic_cache
from scopt.formats.supercache import canonical_snapshot_id
from scopt.helper_relax import HelperCallBindings, _direct_call, _functions, relax_helper_calls
from scopt.helper_tail import ENDBR64
from scopt.link import B3Plan, LinkResultV2, relocate_unit
from scopt.model.cache_snapshot import CacheSnapshot
from scopt.validate import package_b3
from tests.synth.builders import SynthUnit
from tests.synth.fake_snapshot import fake_snapshot
from tests.unit.test_lookup_state_reuse import BASE, HELPER, SPECIALIZED, candidate


@pytest.mark.parametrize("delta,accepted", [
    (-(1 << 31) - 1, False), (-(1 << 31), True), (-1, True), (0, True),
    ((1 << 31) - 1, True), (1 << 31, False),
])
def test_rel32_limits_from_unchanged_return_pc(delta, accepted):
    next_ip = 0x100000000
    code = _direct_call(next_ip, next_ip + delta)
    if accepted:
        op = decode_one(code, next_ip - 6)
        assert op.is_call and op.end == next_ip and op.branch_target == next_ip + delta
        assert op.raw[:2] == b"\x67\xe8"
    else:
        assert code is None


@pytest.mark.parametrize("marker,mode,kind", [
    (ENDBR64, "r-xp", "STT_FUNC"), (bytes(4), "r-xp", "STT_FUNC"),
    (ENDBR64, "rwxp", "STT_FUNC"), (ENDBR64, "r-xp", "STT_OBJECT"),
    (ENDBR64, "r--p", "STT_FUNC"),
])
def test_exact_mapped_ibt_landing_pad(marker, mode, kind):
    image = ElfImage("/qemu", (ElfSegment(0x4000, 0x100, 0, 0x100, 5),),
                     (ElfSymbol(0x4020, 8, "helper_test", kind),), True)
    maps = Maps.parse(f"14000-14100 {mode} 00000000 00:00 0 /qemu\n")
    data = bytes(0x20) + marker + bytes(0x100)
    got = _functions(image, data, "/qemu", [maps])
    assert got == ({0x14020: {"helper_test"}} if (marker, mode, kind) ==
                   (ENDBR64, "r-xp", "STT_FUNC") else {})


def fixture(prefix=b"", *, base=BASE):
    source, lookup = candidate(prefix)
    encoded = SynthUnit(key=source.key, tb_offset=256, code=source.code,
                        guest_bytes=b"\x70\x47", search=b"", meta={
                            "sites": source.sites, "pool": source.pool,
                            "body_end": source.body_end, "ldst_end": source.ldst_end,
                            "pool_start": source.pool_start})
    fake = fake_snapshot([encoded])
    unit = replace(fake.units()[0], bindings=source.bindings)
    header = replace(fake.header, code_address=base)
    snap = CacheSnapshot(fake.snapshot_id, header, header.to_bytes(), (unit,))
    lookup.source = snap
    relax = HelperCallBindings(snap, "qemu", {("lookup_tb_ptr", HELPER): (54, 0x500)},
                               {HELPER: {"helper_lookup_tb_ptr"}, SPECIALIZED: {"exact"}})
    return unit, lookup, relax


def link_for(unit, header, dest=None):
    return LinkResultV2(ok=True, header=header, units=(relocate_unit(unit, unit.tb_offset if dest is None else dest),))


def test_real_rebinding_then_final_packaging_and_hashes(tmp_path):
    unit, lookup, binding = fixture()
    result = package_b3(binding.source, B3Plan(force_semantic_table=True), tmp_path,
                        candidate_id=sha256_id(b"relax"), lookup_bindings=lookup, helper_calls=binding)
    assert result.status == "published"
    out = Path(result.artifact_dir)
    assert not verify_manifest(out)
    receipt = json.loads((out / "compile-receipt.json").read_bytes())
    assert receipt["lookup_state_reuse"]["n_edits"] == receipt["relax_helper_calls"]["n_edits"] == 1
    assert receipt["relax_helper_calls"]["stats"]["callees"] == {"exact": 1}
    sc = read_sc(out / "cache.sc")
    sidecar = json.loads((out / "cache.sc.scopt.json").read_bytes())
    assert receipt["output_snapshot_id"] == canonical_snapshot_id(out / "cache.sc")
    assert sc.header.reserved & FEAT_REWRITTEN
    assert read_semantic_cache(out / "cache.sc").ext.artifact_id8.hex() == sidecar["x_ext_artifact_id8"]
    assert sidecar["x_relax_helper_calls"] == receipt["relax_helper_calls"]["stats"]
    off = unit.sites[0].insn_off
    expected = bytearray(unit.code + unit.search)
    expected[unit.pool_start:unit.pool_start + 8] = SPECIALIZED.to_bytes(8, "little")
    next_ip = BASE + unit.tc_offset + off + 6
    expected[off:off + 6] = _direct_call(next_ip, SPECIALIZED)
    assert decode_one(bytes(expected[off:off + 6]), next_ip - 6).branch_target == SPECIALIZED
    assert sc.record_bytes[0] == unit.record and sc.bodies[0] == expected


def test_final_relocated_instruction_address():
    unit, _, bindings = fixture()
    link = link_for(unit, bindings.source.header, unit.tb_offset + 128)
    assert relax_helper_calls(link, bindings)["public_sites"] == 1
    linked, = link.units
    off = unit.sites[0].insn_off
    tc = bindings.source.header.code_address + ScRecord.from_bytes(linked.record).tc_offset
    assert decode_one(linked.body[off:off + 6], tc + off).branch_target == HELPER


@pytest.mark.parametrize("change", ["modified-function", "modified-record", "private", "stale-metadata",
                                    "branch-into-call", "jump-patch", "ldst", "unknown-signature",
                                    "foreign-interior", "malformed-pool", "other-pool-reader"])
def test_refusals_preserve_every_byte(change):
    prefix = b"\xeb\x0a" if change == "branch-into-call" else b""
    if change == "other-pool-reader":
        prefix = bytes.fromhex("48 8d 05 11 00 00 00")  # takes the address of the word at +24
    unit, _, binding = fixture(prefix)
    if change in ("stale-metadata", "ldst"):
        site, jump = unit.sites
        site = (replace(site, final_field=0) if change == "stale-metadata" else
                replace(site, kind=SiteKind.LDST_HELPER_CALL))
        unit = replace(unit, sites=(site, jump))
    elif change == "malformed-pool":
        unit = replace(unit, pool=(replace(unit.pool[0], nlong=2),))
    elif change == "jump-patch":
        record = ScRecord.from_bytes(unit.record).replace(jmp_insn_offset=(unit.sites[0].field_off, 0xffff))
        unit = replace(unit, record=record.to_bytes(fix_checksum=True))
    units = (unit,)
    if change == "foreign-interior":
        pointer = replace(unit.sites[0], value=BASE + unit.tc_offset + unit.sites[0].insn_off + 1)
        units += (replace(unit, uid="other", tb_offset=0x1000, end_offset=0x1080, sites=(pointer,), pool=()),)
    binding = replace(binding, source=replace(binding.source, _units=units))
    if change == "unknown-signature":
        binding = replace(binding, signatures={})
    link = link_for(unit, binding.source.header)
    linked, = link.units
    if change == "modified-function":
        body = bytearray(linked.body)
        body[unit.pool_start:unit.pool_start + 8] = SPECIALIZED.to_bytes(8, "little")
        link.units = (replace(linked, body=bytes(body)),)
    elif change == "modified-record":
        link.units = (replace(linked, record=bytes(len(unit.record))),)
    elif change == "private":
        link.variants = (SimpleNamespace(src_uid=unit.uid),)
    before = link.units
    assert relax_helper_calls(link, binding)["public_sites"] == 0
    assert before == link.units


def test_out_of_range_retains_pool_and_existing_chain():
    unit, _, binding = fixture(base=0x700000000000)
    link = link_for(unit, binding.source.header)
    assert relax_helper_calls(link, binding)["refusals"] == {"no_reachable_qemu_entries": 1}
    from tests.unit.test_multi_bl import candidate as bl
    from scopt.multi_bl import chain_public
    from tests.unit.test_multi_bl import linked

    caller, multi = bl()
    chain = linked(multi)
    chain.header = multi.source.header
    assert chain_public(chain, multi)["public_sites"] == 1
    before = chain.units
    assert relax_helper_calls(chain, replace(binding, source=multi.source))["public_sites"] == 0
    assert chain.units == before


def test_cli_option_is_optional_and_rejects_incompatible_exclusive_selection(tmp_path):
    runner = CliRunner()
    assert "--relax-helper-calls" in runner.invoke(optimize_cmd, ["--help"]).output
    r = runner.invoke(optimize_cmd, [str(tmp_path), "-O4", "--store", str(tmp_path),
                                     "--only", "firmware-inline", "--relax-helper-calls"])
    assert r.exit_code == 2 and "cannot run with --only" in r.output

def test_known_tail_fold_destination_is_retained():
    from scopt.helper_tail import HelperTailBindings, TailTarget, fold_helper_tails

    unit, _, bindings = fixture()
    link = link_for(unit, bindings.source.header)
    tails = HelperTailBindings(bindings.source, "qemu", {
        ("lookup_tb_ptr", HELPER): TailTarget("helper_lookup_tb_ptr", "exact", SPECIALIZED)})
    assert fold_helper_tails(link, tails)["public_sites"] == 1
    assert relax_helper_calls(link, bindings)["callees"] == {"exact": 1}
    assert int.from_bytes(link.units[0].body[unit.pool_start:unit.pool_start + 8], "little") == SPECIALIZED


def test_mismatched_link_arena_fails_closed():
    unit, _, binding = fixture()
    link = link_for(unit, replace(binding.source.header, code_address=BASE + 0x100000))
    with pytest.raises(ValueError, match="same arena and runtime signature"):
        relax_helper_calls(link, binding)


def test_o4_routes_only_an_explicit_request_to_postlink(tmp_path, monkeypatch):
    from scopt.commands import optimize
    from scopt import helper_relax
    from tests.unit.test_optimize_o4 import _Env

    env = _Env(tmp_path, monkeypatch)
    env.snap.runtime = json.loads((tmp_path / "runtime.json").read_bytes())
    observed = []
    token = object()
    monkeypatch.setattr(helper_relax, "prepare_helper_calls", lambda snap, qemu: token)
    monkeypatch.setattr(optimize, "_optimize_b3", lambda *args, **kwargs: observed.append(kwargs["helper_calls"]))
    assert env.invoke("-O4").exit_code == 0
    enabled = env.invoke("-O4", "--relax-helper-calls")
    assert enabled.exit_code == 0, enabled.output
    assert observed == [None, token]
