"""Compiler/load/audit separation for ordinary scopt optimization."""

from __future__ import annotations

import errno
import json
from dataclasses import replace
from pathlib import Path

import pytest
from click.testing import CliRunner

from scopt import validate as V
from scopt.canon import hexaddr, sha256_id
from scopt.cli import cli, load_commands
from scopt.formats import artifact as A
from scopt.formats.sc_records import read_sc, sparse_copy
from scopt.importer.compiler_ir import NAME as COMPILER_IR, write_compiler_ir
from scopt.importer.import_cache import open_compiler_snapshot
from scopt.model.cache_snapshot import CacheSnapshot
from tests.synth import rich_tb as RT
from tests.unit.test_wp10_link import make_snapshot, pipeline


@pytest.fixture
def compiled(tmp_path, monkeypatch):
    """Compile an identity artifact while making the audit path fatal."""
    snap = make_snapshot(tmp_path, RT.rich_units(2))
    validate_static = V.validate_static
    reimport = V.reimport

    def audit_must_be_explicit(*_args, **_kwargs):
        pytest.fail("optimize invoked the normal audit/proof path")

    monkeypatch.setattr(V, "validate_static", audit_must_be_explicit)
    monkeypatch.setattr(V, "reimport", audit_must_be_explicit)
    result = V.optimize(snap, pipeline("identity", caps=()), tmp_path / "compiled")
    monkeypatch.setattr(V, "validate_static", validate_static)
    monkeypatch.setattr(V, "reimport", reimport)
    assert result.published, result.reason
    return snap, result, Path(result.artifact_dir)


def test_optimize_emits_unaudited_compiler_receipt_without_normal_proof(compiled):
    snap, result, artifact = compiled
    receipt_path = artifact / "compile-receipt.json"
    receipt_bytes = receipt_path.read_bytes()
    receipt = json.loads(receipt_bytes)
    sidecar = json.loads((artifact / A.SIDECAR).read_text())

    assert result.validation is None
    assert result.output_snapshot is not None
    assert result.output_snapshot.snapshot_id == result.output_snapshot_id
    assert receipt["schema"] == "scopt.compile-receipt"
    assert receipt["assurance"] == "compiler-produced/user-vouched"
    assert receipt["audited"] is False
    assert receipt["input_snapshot_id"] == snap.snapshot_id
    assert receipt["output_snapshot_id"] == result.output_snapshot_id
    assert receipt["audit_command"].startswith("scopt audit ")
    assert sidecar["x_assurance"] == receipt["assurance"]
    assert sidecar["x_audited"] is False
    assert sidecar["x_receipt"] == receipt_path.name
    assert sidecar["validation_sha256"] == sha256_id(receipt_bytes)
    assert not (artifact / A.VALIDATION).exists()
    assert A.verify_manifest(artifact) == []


def test_load_accepts_matching_runtime_and_refuses_mismatch(compiled, tmp_path):
    _snap, _result, artifact = compiled
    header = read_sc(artifact / "cache.sc").header
    runtime = json.loads((artifact / "runtime_identity.json").read_text())
    runtime_path = tmp_path / "runtime.json"
    runtime_path.write_text(json.dumps(runtime))

    runner, commands = CliRunner(), load_commands(cli)
    good = runner.invoke(commands, [
        "load", str(artifact), "--runtime-identity", str(runtime_path), "--json",
    ])
    assert good.exit_code == 0, good.output
    doc = json.loads(good.output)
    assert doc["loadable"] is True and doc["problems"] == []
    assert doc["assurance"] == "compiler-produced/user-vouched"
    assert doc["audited"] is False

    runtime["runtime_signature"] = hexaddr(header.runtime_signature ^ 1)
    runtime_path.write_text(json.dumps(runtime))
    bad = runner.invoke(commands, [
        "load", str(artifact), "--runtime-identity", str(runtime_path), "--json",
    ])
    assert bad.exit_code == 2, bad.output
    refused = json.loads(bad.output)
    assert refused["loadable"] is False
    assert any("runtime mismatch: runtime_signature" in problem
               for problem in refused["problems"])


def test_audit_is_a_discoverable_cli_command():
    result = CliRunner().invoke(load_commands(cli), ["audit", "--help"])
    assert result.exit_code == 0, result.output
    assert "Explicitly audit a published ARTIFACT" in result.output
    assert "--dynamic" in result.output


def test_explicit_audit_reconstructs_evidence_not_shipped_by_compiler(compiled):
    snap, _result, artifact = compiled
    assert not list(artifact.glob("*.scm"))
    assert not (artifact / A.VALIDATION).exists()

    doc = V.validate_artifact(artifact, snap)

    assert doc["verdict"] == "accepted"
    assert doc["stored_codes_agree"] is None
    assert doc["codes"]["V8"] == "pass"
    # Audit evidence is temporary: the compiler artifact remains unchanged.
    assert not list(artifact.glob("*.scm"))
    assert not (artifact / A.VALIDATION).exists()


def test_audit_reconstructs_native_plan_and_retains_actual_output(tmp_path):
    from scopt.formats.sc_records import ScFormatError
    from scopt.formats.supercache import write_public_cache
    from scopt.link import relocate_unit
    from scopt.splice_layout import materialize_splice
    from tests.synth.fake_snapshot import FakeSnapshot, fake_snapshot
    from tests.unit.test_helper_argument_splice import compile_site

    unit, call, base = compile_site(0)
    reference = fake_snapshot(1)
    snapshot = FakeSnapshot([unit], reference.snapshot_id, reference.header)
    materialized = materialize_splice(unit, call, base)
    expected = relocate_unit(materialized, unit.tb_offset + 1024)
    # Embed a changed instruction in a structurally valid cache. The link must
    # expose those bytes to the semantic audit alongside the original plan.
    changed = bytearray(expected.body)
    changed[call.call_off] ^= 1
    write_public_cache(tmp_path / "cache.sc", snapshot.header, [(expected.record, changed)])
    plans = tmp_path / "native-plans.json"
    plans.write_text(json.dumps({unit.uid: [call.to_json()]}))
    link, = V.artifact_link(snapshot, tmp_path).units
    assert link.native_fragments == (call,) and link.native_unit == materialized
    assert link.patched == expected.patched and link.body == changed

    plans.write_text(json.dumps({unit.uid: [replace(call, unit_hash="wrong").to_json()]}))
    with pytest.raises(ScFormatError, match="source unit"):
        V.artifact_link(snapshot, tmp_path)


def test_exact_pc_audit_recovers_absolute_guest_words(tmp_path):
    from scopt.decode.search import CF_PCREL, encode_search

    unit, = RT.rich_units(1)
    insns = [replace(insn, words=(unit.vaddr + 2 * i, *insn.words[1:]))
             for i, insn in enumerate(unit.meta["insns"])]
    unit = replace(unit, key=replace(unit.key, cflags=unit.key.cflags & ~CF_PCREL),
                   meta={**unit.meta, "insns": insns, "record_overrides": {"pc": unit.vaddr}},
                   search=encode_search([(insn.words, insn.host_end) for insn in insns],
                                        pcrel=False, pc=unit.vaddr))
    snap = make_snapshot(tmp_path, [unit])
    assert snap.units()[0].recovery and unit.vaddr != 0
    res = V.optimize(snap, pipeline("identity", caps=()), tmp_path / "compiled")
    assert res.published
    doc = V.validate_artifact(res.artifact_dir, snap)
    assert doc["verdict"] == "accepted" and doc["codes"]["V6"] == "pass"


def test_publish_reuses_only_supplied_digests(tmp_path, monkeypatch):
    stage = A.staging_dir(tmp_path)
    (stage / "cache.sc").write_bytes(b"cache")
    (stage / "notes.json").write_text("{}")
    cache_hash = A.sha256_sparse(stage / "cache.sc")
    hashed = []
    original = A.sha256_sparse

    def trace(path):
        hashed.append(Path(path).name)
        return original(path)

    monkeypatch.setattr(A, "sha256_sparse", trace)
    _, artifact, _ = A.publish(stage, tmp_path, known={"cache.sc": cache_hash})
    assert hashed == ["notes.json"]
    assert A.verify_manifest(artifact) == []
    assert hashed[1:] == ["cache.sc", "notes.json"]


def test_cross_device_audit_keeps_cache_sparse(compiled, monkeypatch):
    snap, _, artifact = compiled
    cache = artifact / "cache.sc"
    source = cache.stat()
    if source.st_blocks * 512 >= source.st_size:
        pytest.skip("test filesystem did not create a sparse cache")

    def cross_device(src, dst):
        assert src == cache
        raise OSError(errno.EXDEV, "cross-device link")

    validate = V.validate_static

    def check_staged_cache(snapshot, link, art_dir, **kwargs):
        staged = (art_dir / "cache.sc").stat()
        assert staged.st_size == source.st_size
        assert staged.st_blocks * 512 < staged.st_size
        return validate(snapshot, link, art_dir, **kwargs)

    monkeypatch.setattr(V.os, "link", cross_device)
    monkeypatch.setattr(V, "validate_static", check_staged_cache)
    assert V.validate_artifact(artifact, snap)["verdict"] == "accepted"


def test_frozen_compiler_ir_opens_without_reimport(tmp_path, monkeypatch):
    source = make_snapshot(tmp_path / "source", RT.rich_units(2))
    store = tmp_path / "snapshot"
    store.mkdir()
    snapshot = CacheSnapshot(source.snapshot_id, source.header, source.header.to_bytes(),
                             source.units(), runtime=source.runtime, path=str(store))
    (store / "runtime_identity.json").write_text(json.dumps(dict(source.runtime)))
    write_compiler_ir(store / COMPILER_IR, snapshot)

    def no_audit(*_args, **_kwargs):
        pytest.fail("frozen compiler IR invoked the importer")

    monkeypatch.setattr("scopt.importer.import_cache.open_snapshot", no_audit)
    opened = open_compiler_snapshot(store)
    assert opened.snapshot_id == source.snapshot_id
    assert opened.units() == source.units()


def test_trusted_load_skips_only_record_checksum_and_restores_default(compiled, tmp_path):
    _, _, source = compiled
    artifact = tmp_path / "altered"
    artifact.mkdir()
    cache = artifact / "cache.sc"
    sparse_copy(source / "cache.sc", cache)
    parsed = read_sc(cache)
    rec = parsed.records[0]
    runner, commands = CliRunner(), load_commands(cli)

    def load(*options):
        result = runner.invoke(commands, ["load", str(artifact), "--json", *options])
        return result.exit_code, json.loads(result.output)

    with cache.open("r+b") as stream:
        stream.seek(parsed.header.records_offset)
        stream.write(rec.replace(checksum=rec.checksum ^ 1).to_bytes())
    assert load("--trusted")[1]["loadable"]
    code, checked = load()
    assert code == 2 and any("record_checksum" in p for p in checked["problems"])
    with cache.open("r+b") as stream:
        stream.seek(parsed.header.records_offset)
        stream.write(rec.replace(tc_offset=rec.end_offset).to_bytes())
    code, invalid = load("--trusted")
    assert code == 2 and any("bounds" in p for p in invalid["problems"])


@pytest.mark.parametrize("omit_second", [False, True])
def test_audit_checks_captures_shipped_with_older_artifacts(tmp_path, omit_second):
    from scopt.link import capture_join, derive_scm
    from tests.unit.test_b1fix import _two_capture_snapshot

    snap = _two_capture_snapshot(tmp_path)
    store = tmp_path / "store"
    result = V.optimize(snap, pipeline("identity", caps=()), store)
    source = Path(result.artifact_dir)
    verdict = V.validate_artifact(source, snap)
    assert verdict["verdict"] == "accepted"
    stage = A.staging_dir(store)
    for name in ("bundle.json", "runtime_identity.json", A.LEDGER):
        (stage / name).write_bytes((source / name).read_bytes())
    sparse_copy(source / "cache.sc", stage / "cache.sc")
    side = json.loads((source / A.SIDECAR).read_bytes())
    for key in ("x_receipt", "x_audited", "x_assurance"):
        del side[key]
    captures, names = derive_scm(capture_join(snap), result.link.by_uid(), snap)
    assert [name for name, _ in captures] == ["cache.scm", "cache.1.scm"]
    side["x_link"].update(capture_sources=names, derived_captures=[n for n, _ in captures])
    for name, body in captures:
        if not omit_second or name != "cache.1.scm":
            (stage / name).write_bytes(body)
    stored = A.write_json_file(stage / A.VALIDATION, verdict)
    side["validation_sha256"] = sha256_id(stored)
    A.write_json_file(stage / A.SIDECAR, side)
    _, art, _ = A.publish(stage, store)
    assert A.verify_manifest(art) == []
    audited = V.validate_artifact(art, snap)
    assert audited["codes"]["V8"] == ("fail" if omit_second else "pass")
    assert audited["stored_codes_agree"] == (not omit_second)


def test_dynamic_audit_compares_the_debug_message_and_cpu(tmp_path):
    (tmp_path / "virtuals.txt").write_text("0x42 debug_log window opened\n0x52 debug_log done\n")
    launch = {"cwd": str(tmp_path), "argv": ["qemu", "-plugin", "plugin.so,virtual=virtuals.txt"]}
    config = tmp_path / "qemu_argv.json"
    config.write_text(json.dumps(launch))
    output = tmp_path / "output.norm"

    def compare(*lines):
        output.write_text("\n".join(lines) + "\n")
        return V._dynamic_debug_output(str(tmp_path))

    a = "[0][0.100000] : window opened"
    b = "[1][0.200000] : done"
    reference = compare(a, "Reg 0:0x12", b)
    assert reference == compare(a.replace("0.100000", "1.000000"), "Reg 0:0x12", b)
    assert reference != compare(a.replace("[0]", "[1]"), "Reg 0:0x12", b)
    assert reference != compare(a, "Reg 0:0x13", b)
    assert reference != compare(b, "Reg 0:0x12", a)
    assert reference != compare(a, "Reg 0:0x12", b + " extra")
    assert compare(a, "[0][0.123456] : guest timer") != compare(a, "[0][0.234567] : guest timer")
    launch["argv"].extend(["-icount", "shift=0"])
    config.write_text(json.dumps(launch))
    assert compare(a, b) is None
