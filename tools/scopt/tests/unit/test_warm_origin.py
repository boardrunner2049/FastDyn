import json
import shutil
from pathlib import Path

from click.testing import CliRunner

from scopt.commands.optimize import optimize_cmd
from scopt.formats.sc_records import sha256_sparse
from scopt.importer.import_cache import import_snapshot
from scopt.importer.warm_origin import ordinary_warm
from tests.synth import rich_tb as RT
from tests.unit.test_wp10_link import make_snapshot, run as package


def test_capture_and_staged_fallback_follow_real_cache_bytes(tmp_path):
    snap = make_snapshot(tmp_path, RT.rich_units(2))
    warm = Path(snap.path)
    prep = tmp_path / "prep-s"
    (prep / "prep.json").write_text(json.dumps({
        "schema": "scopt.prepare/1", "verdict": "PASS", "runs": [{"kind": "cold"}],
        "sc_sha256": "sha256:" + sha256_sparse(warm / "cache.sc"),
    }))
    assert ordinary_warm(warm) is None
    assert ordinary_warm(warm, prep=prep).path == warm
    prepared = import_snapshot(prep, store=tmp_path / "store")
    assert prepared.snapshot.snapshot_id == snap.snapshot_id
    assert ordinary_warm(warm).path == warm
    unit = snap.units()[0]
    moved = package(snap, tmp_path/"artifacts", ("move-units", {"deltas":{unit.uid: 64*50}}))
    assert moved.published
    artifact = Path(moved.artifact_dir)
    child = Path(import_snapshot(sc=str(artifact / "cache.sc"), scms=list(artifact.glob("*.scm")),
                                 store=tmp_path/"derived").store_dir)
    assert ordinary_warm(child) is None
    assert ordinary_warm(child, baseline=child, prep=prep) is None
    assert ordinary_warm(child, baseline=warm).path == warm

    # Old imports have no auxiliary origin index. A verified package bridges the stores.
    (tmp_path/"legacy/snapshots").mkdir(parents=True)
    legacy = tmp_path / "legacy/snapshots" / child.name
    shutil.copytree(child, legacy)
    assert ordinary_warm(legacy, baseline=warm, prep=prep) is None
    assert ordinary_warm(legacy, baseline=warm, prep=prep, stages=[artifact]).path == warm
    assert ordinary_warm(warm, baseline=child, prep=prep, stages=[artifact]) is None
    cases = tmp_path / "cases.json"
    cases.write_text('{"inputs":[]}')
    result = CliRunner().invoke(optimize_cmd, [str(legacy), "--store", str(tmp_path/"out"),
        "--pipeline", "identity", "--warm-baseline", str(warm), "--select-with", str(cases),
        "--selection-out", str(tmp_path/"timings")])
    assert result.exit_code == 2
    assert "Cannot establish the original warm baseline" in result.output


def test_warm_identity_stays_bound_between_packaging_and_timing(tmp_path):
    from scopt.run.warm_selection import select_warm_cache

    warm, candidate = tmp_path / "warm.sc", tmp_path / "candidate.sc"
    warm.write_bytes(b"capture")
    digest = "sha256:" + sha256_sparse(warm)
    warm.write_bytes(b"replacement")
    candidate.write_bytes(warm.read_bytes())
    result = select_warm_cache(warm, candidate, tmp_path/"selection",
                               inputs=[], expected_warm_sha256=digest)
    assert result["reason"] == "warm_baseline_changed"
    assert result["selected_artifact"] is None


def test_convergent_sources_require_an_explicit_capture(tmp_path):
    from scopt.importer.warm_origin import record_import
    import pytest

    captures = []
    for n in (1, 2):
        snap = make_snapshot(tmp_path, RT.rich_units(n), name=str(n))
        path, prep = Path(snap.path), tmp_path / f"prep-{n}"
        proof = {"schema": "scopt.prepare/1", "verdict": "PASS", "runs": [{"kind": "cold"}],
                 "sc_sha256": "sha256:" + sha256_sparse(path / "cache.sc")}
        (prep/"prep.json").write_text(json.dumps(proof))
        record_import(path, path/"cache.sc", prep)
        record_import(path, path/"cache.sc", prep)
        captures.append((snap.snapshot_id, path))
    target = make_snapshot(tmp_path, RT.rich_units(3), name="target")
    target_path = Path(target.path)
    edges = tmp_path/"store/warm-origins"/target.snapshot_id[7:]
    edges.mkdir(parents=True)
    for parent, _ in captures:
        (edges/(parent[7:]+".json")).write_text(json.dumps(
            {"snapshot_id": target.snapshot_id, "parent": parent}))
    assert ordinary_warm(target_path) is None
    for _, path in captures:
        assert ordinary_warm(target_path, baseline=path).path == path

    first = captures[0][1]
    assert ordinary_warm(target_path, baseline=first, prep=tmp_path/"prep-2") is None
    (tmp_path/"prep-1/prep.json").write_text('{"verdict":"FAIL"}')
    with pytest.raises(ValueError, match="invalid ordinary capture receipt"):
        ordinary_warm(target_path, baseline=first, prep=tmp_path/"prep-1")


def test_sealed_producer_binds_default_replay_to_original_cache(tmp_path):
    from dataclasses import replace

    import pytest

    from scopt.formats.sealed_firmware import MANIFEST_SCHEMA
    from scopt.importer.join import ImportRejected
    from scopt.run.profile_run import sealed_audit_env
    from scopt.run.warm_selection import select_warm_cache
    from tests.synth import builders as B

    key = replace(B.DEFAULT_KEY, cflags=B.DEFAULT_KEY.cflags & ~B.CF_PCREL)
    snap = make_snapshot(tmp_path, B.simple_units(2, key=key, icount_entry=True))
    path, prep = Path(snap.path), tmp_path / "prep-s"
    digest = "sha256:" + sha256_sparse(path / "cache.sc")
    assert sealed_audit_env(path, path, requested=False) == {}
    (prep / "prep.json").write_text(json.dumps({"schema": "scopt.prepare/1", "verdict": "PASS",
                    "runs": [{"kind": "cold"}], "sc_sha256": digest}))
    manifest = {"schema": MANIFEST_SCHEMA, "identities": {"cache": digest},
                "coverage": {"complete": True}, "contract": {"jit_fallback": False,
                "user_verified_immutable_firmware": True, "sealed_runtime": "icount"}}
    coverage = prep / "sealed-firmware.json"
    coverage.write_text(json.dumps(manifest))
    import_snapshot(prep, store=tmp_path / "store")
    assert ordinary_warm(path).path == path
    assert sealed_audit_env(path, path, requested=False) == {"QEMU_SC_SEALED": "icount"}
    report = select_warm_cache(path, path, tmp_path / "selection", inputs=[])
    assert report["artifacts"]["warm"]["sealed_mode"] == "icount"
    assert report["reason"] == "identical_cache_bytes"

    # A compiled cache carries the replay mode when moved to a different store.
    from scopt.importer.warm_origin import captured_sealed_mode

    compiled = package(snap, tmp_path / "compiled", "identity")
    assert compiled.published
    artifact = Path(compiled.artifact_dir)
    portable = tmp_path / "portable"
    shutil.copytree(artifact, portable)
    assert captured_sealed_mode(portable) == "icount"
    child = Path(import_snapshot(sc=str(portable / "cache.sc"), store=tmp_path / "reimport").store_dir)
    assert captured_sealed_mode(child) == "icount"

    manifest["identities"]["cache"] = "sha256:" + "0" * 64
    coverage.write_text(json.dumps(manifest))
    fresh = tmp_path / "other-store"
    with pytest.raises(ImportRejected, match="sealed_capture_binding"):
        import_snapshot(prep, store=fresh)
    assert not fresh.exists()

    # A separate SC override can reuse the preparation for its capture metadata.
    other = tmp_path / "override.sc"
    shutil.copyfile(prep / "s.sc", other)
    imported = import_snapshot(prep, sc=str(other), store=fresh)
    alt = Path(imported.store_dir)
    assert sealed_audit_env(alt, alt, requested=False) == {}
    assert sealed_audit_env(portable / "cache.sc", alt, requested=False) == {"QEMU_SC_SEALED": "icount"}
    private = tmp_path / "private.sc"
    private.write_bytes(b"different")
    with pytest.raises(ValueError, match="does not bind"):
        captured_sealed_mode(portable, deployed_cache=private)
    sidecar = portable / "cache.sc.scopt.json"
    sidecar.chmod(0o644)
    sidecar.write_text(sidecar.read_text().replace('"icount"', '"1"'))
    with pytest.raises(ValueError, match="does not bind"):
        captured_sealed_mode(portable)
    with pytest.raises(ImportRejected, match="sealed_capture_binding"):
        import_snapshot(sc=str(portable / "cache.sc"), store=tmp_path / "broken-import")
    assert not (tmp_path / "broken-import").exists()

    binding = path.parent.parent / "warm-origins" / path.name / "sealed" / "capture.json"
    doc = json.loads(binding.read_bytes())
    doc["sealed_mode"] = "1"
    binding.write_text(json.dumps(doc))
    refused = package(snap, tmp_path / "wrong-mode", "identity")
    assert not refused.published and refused.reason == "sealed_capture_binding"
