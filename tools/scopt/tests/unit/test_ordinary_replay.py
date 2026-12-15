"""An ordinary replay may append valid TBs while every original byte stays usable."""

import json

import pytest

from scopt.formats.sc_records import SC_CODE_OFFSET, read_sc
from scopt.run.ordinary_replay import (
    bind_replay, observed_modes, replay_environment, trial_proof, unchanged_start,
)
from tests.synth.builders import build_sc, simple_units


@pytest.fixture
def caches(tmp_path):
    units = simple_units(2)
    source, measured = (tmp_path / name for name in ("source.sc", "measured.sc"))
    build_sc(units[:1], path=str(source))
    build_sc(units, path=str(measured))
    return source, measured


def test_proves_complete_start_and_valid_appended_record(caches):
    assert unchanged_start(*caches) == {"initial_records": 1, "record_count_after": 2, "appended": 1}


@pytest.mark.parametrize("damage", ["old_body", "old_table", "unused_space", "overlap",
                                     "new_checksum", "dirty_destination", "trailing_bytes"])
def test_rejects_changes_outside_legal_new_record_and_body(caches, damage):
    source, measured = caches
    records = read_sc(measured)
    old, new = records.records
    target, offset = measured, 0
    data = b"X"
    if damage == "old_body":
        offset = SC_CODE_OFFSET + old.tc_offset
    elif damage == "old_table":
        offset = records.header.records_offset
    elif damage == "unused_space":
        offset = SC_CODE_OFFSET + new.end_offset + 20
    elif damage == "overlap":
        offset = records.header.records_offset + new.SIZE
        data = new.replace(tb_offset=old.tb_offset).to_bytes(fix_checksum=True)
    elif damage == "new_checksum":
        offset = records.header.records_offset + new.SIZE + 93
    elif damage == "dirty_destination":
        target, offset = source, SC_CODE_OFFSET + new.tc_offset
    else:
        offset = measured.stat().st_size
    with target.open("r+b") as stream:
        stream.seek(offset)
        stream.write(data)
    with pytest.raises(ValueError):
        unchanged_start(source, measured)


def test_replay_controls_include_disabled_capture_modes():
    modes = {"helper_spec": True, "direct_bl": True, "sealed": False,
             "immutable_firmware": True, "trusted": True, "stable_plugin_layout": True}
    env = replay_environment({"modes": modes})
    assert env["QEMU_SC_SEALED"] is None
    assert observed_modes({k: v for k, v in env.items() if v is not None}) == modes
    with pytest.raises(ValueError, match="conflicts"):
        replay_environment({"modes": modes}, {"QEMU_SC_SEALED": "1"})
    with pytest.raises(ValueError, match="invalid ordinary"):
        replay_environment({"modes": {**modes, "sealed": True}})
    with pytest.raises(ValueError, match="strict replay"):
        bind_replay({"restore_hints": "hints"}, "digest", None)


def test_capture_preserves_only_an_explicit_stable_plugin_layout():
    from scopt.run.launcher import scrub_env

    key = "QEMU_SC_STABLE_PLUGIN_LAYOUT"
    assert scrub_env({key: "1", "QEMU_SC_TRUSTED": "1"})[0] == {key: "1"}
    assert scrub_env({key: "0"})[0] == {}
    assert scrub_env({key: "1"}, extra={key: None})[0] == {}
    assert observed_modes({key: "0"})["stable_plugin_layout"] is False
    assert observed_modes({key: "1"})["stable_plugin_layout"] is True


def test_requires_measured_restores_exact_modes_and_appends(tmp_path):
    modes = observed_modes({})
    counts = {"initial_records": 1, "record_count_after": 2, "appended": 1}
    contract = {"modes": modes, "qemu_sha256": "qemu"}
    run = {"replay_modes": modes, "qemu_sha256": "qemu", "appended": 1, "env_diff": {"set": {}, "unset": []},
           "proof": {"n": 1, "record_count_after": 2, "appended": 1}}
    stats = {"schema": "fastdyn.supercache_restore_stats/1", "records_validated": 2,
             "immutable_firmware": False, "guest_hash_checks": 1, "hint_file_valid": False,
             "all": {"attempted": 1}, "benchmark": {"attempted": 1}}
    path = tmp_path / "restore-stats.json"
    path.write_text(json.dumps(stats))
    assert trial_proof(tmp_path, run, {"n": 1}, contract, counts)["appended"] == 1
    for bad in ({"benchmark": {"attempted": 0}}, {"guest_hash_checks": 0},
                {"immutable_firmware": True}, {"records_validated": False},
                {"records_validated": 1}, {"records_validated": 3}, {"benchmark": {"attempted": 2}}):
        path.write_text(json.dumps({**stats, **bad}))
        with pytest.raises(ValueError):
            trial_proof(tmp_path, run, {"n": 1}, contract, counts)


@pytest.mark.parametrize("trusted,immutable,hashes", [
    (False, False, 34), (True, False, 0), (False, True, 0), (True, True, 0),
])
def test_repeated_restores_after_flush(tmp_path, trusted, immutable, hashes):
    env = {}
    if trusted:
        env["QEMU_SC_TRUSTED"] = "1"
    if immutable:
        env["QEMU_SC_IMMUTABLE_FIRMWARE"] = "1"
    modes = observed_modes(env)
    counts = {"initial_records": 13, "record_count_after": 13, "appended": 0}
    contract = {"modes": modes, "qemu_sha256": "qemu"}
    run = {"replay_modes": modes, "qemu_sha256": "qemu", "appended": 0,
           "env_diff": {"set": env, "unset": []}, "proof": {**counts, "n": 13}}
    stats = {"schema": "fastdyn.supercache_restore_stats/1", "records_validated": 13,
             "immutable_firmware": immutable, "guest_hash_checks": hashes, "hint_file_valid": False,
             "all": {"attempted": 34}, "benchmark": {"attempted": 32}}
    path = tmp_path / "restore-stats.json"
    path.write_text(json.dumps(stats))
    result = trial_proof(tmp_path, run, {"n": 13}, contract, counts)
    assert result["restores_attempted"] == 34 and result["benchmark_restores_attempted"] == 32
    stats["guest_hash_checks"] = 0 if hashes else 34
    path.write_text(json.dumps(stats))
    with pytest.raises(ValueError, match="not proved"):
        trial_proof(tmp_path, run, {"n": 13}, contract, counts)


def test_binds_compiled_translation_modes_to_the_capture_and_sidecar(tmp_path, monkeypatch, caches):
    from scopt.formats import bundle_v1
    from scopt.run.launcher import file_sha256
    from scopt.run.ordinary_replay import verify_binding

    cache = caches[0]
    qemu, plugin, kernel = (tmp_path / x for x in ("qemu", "plugin", "kernel"))
    for path in (qemu, plugin, kernel):
        path.write_bytes(path.name.encode())
    signature = hex(read_sc(cache).header.runtime_signature)
    bundle = {"image_hash": file_sha256(kernel), "bundle_id": "firmware"}
    runtime = {"qemu_sha256": file_sha256(qemu), "plugin_sha256": file_sha256(plugin),
               "runtime_signature": signature, "runtime_identity_id": "runtime"}
    monkeypatch.setattr(bundle_v1, "read_bundle", lambda path: bundle)
    monkeypatch.setattr(bundle_v1, "read_runtime_identity", lambda path: runtime)
    artifact = {"sc": str(cache), "bundle": "bundle", "runtime_identity": "runtime"}
    digest = file_sha256(cache)
    sidecar = cache.with_name(cache.name + ".scopt.json")
    side = {"x_helper_spec": True, "bundle_id": "firmware", "runtime_identity_id": "runtime"}
    sidecar.write_text(json.dumps(side))
    source = tmp_path / "launch.json"
    source.write_text(json.dumps({"schema": "fastdyn.compiled-launch/1", "cwd": str(tmp_path),
        "argv": [str(qemu), "-kernel", str(kernel), "--plugin", str(plugin) + ",dev=a",
                 "-accel", f"tcg,supercache={cache}"],
        "env_set": {"QEMU_TB_DIRECT_BL": "on", "QEMU_TCG_HELPER_SPECIALIZE": "on"}}))
    declaration = {"source": str(source), "immutable_firmware": True, "trusted": True}
    bound = bind_replay(artifact, digest, declaration)
    assert bound["modes"]["direct_bl"] is bound["modes"]["helper_spec"] is True
    verify_binding(artifact, digest, bound)
    with pytest.raises(ValueError, match="contract changed"):
        verify_binding(artifact, digest, {**bound, "source_sha256": "wrong"})
    sidecar.write_text(json.dumps({**side, "x_helper_spec": False}))
    with pytest.raises(ValueError, match="sidecar"):
        bind_replay(artifact, digest, declaration)
    launch = json.loads(source.read_text())
    launch["env_set"] = {}
    source.write_text(json.dumps(launch))
    side.pop("x_helper_spec")
    sidecar.write_text(json.dumps(side))
    generic = bind_replay(artifact, digest, declaration)
    assert generic["modes"]["helper_spec"] is False
    verify_binding(artifact, digest, generic)
    launch["env_set"]["QEMU_TCG_HELPER_SPECIALIZE"] = "invalid"
    source.write_text(json.dumps(launch))
    with pytest.raises(ValueError, match="unknown captured helper"):
        bind_replay(artifact, digest, declaration)
    plugin.write_bytes(b"different runtime")
    with pytest.raises(ValueError, match="different capture"):
        bind_replay(artifact, digest, declaration)
