"""Keep compiler-captured helper specialization through deployment and replay."""
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scopt import validate as V
from scopt.formats.enums import RunInfoFlag
from scopt.helper_spec import HELPER_SPEC_ENV
from scopt.link import B3Plan
from scopt.run import deploy as D
from scopt.run import launcher as L
from tests.synth import rich_tb
from tests.unit.test_wp10_link import make_snapshot, pipeline
from tests.unit.test_wp26_harness import _small_sc


@pytest.mark.parametrize("semantic", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
def test_publish_captured_mode(tmp_path, semantic, enabled):
    snap = make_snapshot(tmp_path / "input", rich_tb.rich_units(2))
    if enabled:
        flags = snap.run_info.flags | RunInfoFlag.HELPER_SPECIALIZATION
        snap = replace(snap, run_info=replace(snap.run_info, flags=flags))
    if semantic:
        result = V.package_b3(snap, B3Plan(), tmp_path / "store", compile_only=True,
                              candidate_id="sha256:" + "16" * 32)
    else:
        result = V.optimize(snap, pipeline("identity", caps=()), tmp_path / "store")
    assert result.status == "published", result.reason
    side = json.loads((Path(result.artifact_dir) / "cache.sc.scopt.json").read_bytes())
    assert side.get("x_helper_spec") is (True if enabled else None)


def setup_artifact(root, mode):
    root.mkdir()
    sc = _small_sc(root / "cache.sc")
    if mode != "bare":
        side = {"schema": "fastdyn.artifact_sidecar"}
        if mode != "legacy":
            side["x_helper_spec"] = mode
        Path(str(sc) + ".scopt.json").write_text(json.dumps(side))
    return sc


@pytest.mark.parametrize("artifact_mode,expected", [
    (True, "on"), (False, "off"), ("legacy", "off"), ("bare", "unset"),
])
def test_direct_replays_persisted_mode(tmp_path, monkeypatch, artifact_mode, expected):
    monkeypatch.delenv(HELPER_SPEC_ENV, raising=False)
    sc = setup_artifact(tmp_path / "artifact", artifact_mode)
    exe = tmp_path / "qemu"
    exe.write_text('#!/bin/sh\nprintf "helper=%s\\n" "${QEMU_TCG_HELPER_SPECIALIZE-unset}"\n')
    exe.chmod(0o755)
    dest = tmp_path / "run"
    source = sc if artifact_mode in ("legacy", "bare") else sc.parent
    doc = D.deploy_direct(source, dest, argv=["@QEMU@", "@SUPERCACHE@"], qemu=exe)
    if artifact_mode != "bare":
        assert doc["artifact_checks"]["helper_spec"] is (expected == "on")
        opposite = "off" if expected == "on" else "on"
        with pytest.raises(L.RunDirError, match="helper_spec_mode_conflict"):
            D.launch_direct(dest, extra_env={HELPER_SPEC_ENV: opposite})
        assert not (dest / "run.json").exists()
    for path in sc.parent.iterdir():
        path.unlink()  # Replay must use the deployed artifact's mode.
    D.launch_direct(dest)
    assert (dest / "stdout.log").read_text().strip() == "helper=" + expected


def test_reject_corrupt_or_conflicting_deploy(tmp_path, monkeypatch):
    sc = setup_artifact(tmp_path / "artifact", "on")  # Invalid JSON type for this field.
    argv = ["/bin/true", "@SUPERCACHE@"]
    with pytest.raises(D.DeployError, match="invalid_helper_spec_metadata"):
        D.deploy_direct(sc.parent, tmp_path / "bad", argv=argv)
    side = sc.with_suffix(".sc.scopt.json")
    side.write_text("{")
    with pytest.raises(D.DeployError, match="invalid_artifact_sidecar"):
        D.deploy_direct(sc, tmp_path / "bad-json", argv=argv)
    side.write_text(json.dumps({"x_helper_spec": True}))
    monkeypatch.setenv(HELPER_SPEC_ENV, "off")
    with pytest.raises(D.DeployError, match="helper_spec_mode_conflict"):
        D.deploy_direct(sc, tmp_path / "conflict", argv=argv)


def test_fastdyn_oracle_and_rundir_inherit_mode(tmp_path, monkeypatch):
    monkeypatch.delenv(HELPER_SPEC_ENV, raising=False)
    sc = setup_artifact(tmp_path / "artifact", True)
    root = tmp_path / "run"
    root.mkdir()
    rd = SimpleNamespace(root=root, cache=root / "cache.sc", manifest=root / "cache.sc.fastdyn.json",
                         work=root / "work", qemu="/bin/true", meta_path=root / "rundir.json")

    def oracle(rd, *, extra_env, **unused):
        assert extra_env == {HELPER_SPEC_ENV: "on"}
        rd.manifest.write_text('{"fingerprint":"test"}')
        return {"argv": ["/bin/true"], "supercache": {"fingerprint": "test"}}

    monkeypatch.setattr(D, "oracle", oracle)
    monkeypatch.setattr(D, "_identity_checks", lambda *a: {"checked": False, "reasons": []})
    D.deploy(sc.parent, rd)
    with pytest.raises(L.RunDirError, match="helper_spec_mode_conflict"):
        L.launch(rd, extra_env={HELPER_SPEC_ENV: "off"})

    class ChildEnvironmentChecked(Exception):
        pass

    def intercept(*args, env, **kwargs):
        assert env[HELPER_SPEC_ENV] == "on"
        raise ChildEnvironmentChecked()

    monkeypatch.setattr(L, "reset_ram", lambda rd: [])
    monkeypatch.setattr(L, "fastdyn_args", lambda rd: [])
    monkeypatch.setattr(L.subprocess, "Popen", intercept)
    with pytest.raises(ChildEnvironmentChecked):
        L.launch(rd)
