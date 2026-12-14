import argparse
import json
import os
from pathlib import Path
import sys
import tomllib

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runner"))
import arducopter_sealed as sealed
import arducopter_training as training


def test_lookup_state_reuse_requires_wrappers_before_training(tmp_path, monkeypatch):
    config = tmp_path / "mission.toml"
    config.write_text(f'[Machine]\nqemu_path = "{sys.executable}"\n[[CPU.cpu0]]\n')
    output = tmp_path / "training"
    monkeypatch.setattr(training, "flight", lambda *args, **kwargs: pytest.fail("unexpected flight"))
    with pytest.raises(ValueError, match="functions required by --lookup-state-reuse"):
        training.train(config, tmp_path, tmp_path, output, tmp_path, lookup_state_reuse=True)
    assert not output.exists()


def producer(tmp_path):
    paths = {}
    native = {}
    for name in ("qemu", "firmware", "plugin", "trace", "trace.pages", "cache", "config", "sidecar", "coverage"):
        path = paths[name] = tmp_path / name
        path.write_text(name)
        st = path.stat()
        if name in ("qemu", "firmware", "plugin"):
            native[name] = {"path": str(path), "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    cfg = '[Machine]\nsupercache = "old.sc"\nsupercache_flat = false\nport = 42\n'
    paths["config"].write_text(cfg)
    staged = tmp_path / "warm.toml"
    staged.write_text(sealed.staged_config(cfg, tmp_path / "active.sc"))
    inputs = {"native_files": native, "content_files": {"fastdyn_config": sealed.content_identity(paths["config"])}}
    paths["sidecar"].write_text(json.dumps({
        "version": 1, "inputs": inputs, "fingerprint": sealed.fingerprint(inputs)}))
    cert = {"schema": sealed.MANIFEST_SCHEMA, "coverage": {"complete": True},
            "contract": {"sealed_runtime": "icount", "jit_fallback": False, "interrupt_poll_at_tb_entry": True,
                         "user_verified_immutable_firmware": True}, "ranges": [{"start": 0x100, "end": 0x106}],
            "identities": {n: sealed.sha256_file(paths[n]) for n in ("cache", "firmware", "qemu", "trace")}}
    cert["identities"]["context_pages"] = sealed.sha256_file(paths["trace.pages"])
    paths["coverage"].write_text(json.dumps(cert))
    p = sealed.SealedProducer(**{n: paths[n] for n in ("cache", "trace", "config", "sidecar", "coverage")})
    return p, staged, paths


def prepare(p, cfg, paths):
    return p.prepare(cfg, paths["qemu"], paths["firmware"], paths["plugin"])


def test_qualified_source_and_frontend_fingerprint(tmp_path):
    p, staged, paths = producer(tmp_path)
    inputs = json.loads(p.sidecar.read_bytes())["inputs"]
    manifest, env = prepare(p, staged, paths)
    inputs["content_files"]["fastdyn_config"] = sealed.content_identity(staged)
    assert manifest["inputs"] == inputs
    assert manifest["fingerprint"] == sealed.fingerprint(inputs)
    assert env == {"QEMU_SCOPT_SEALED_RANGES": "100-106", "QEMU_SCOPT_SEALED_TRACE": str(p.trace)}
    assert json.loads(p.sidecar.read_bytes())["fingerprint"] != manifest["fingerprint"]


@pytest.mark.parametrize("tamper,error", [
    ("config", "TOML differ"), ("sidecar", "sidecar fingerprint"), ("plugin", "plugin differs"),
    ("trace.pages", "context_pages differs"), ("trace", "trace differs"), ("qemu", "qemu differs"),
    ("firmware", "firmware differs"), ("coverage", "complete sealed-icount"),
])
def test_refuse_mismatched_inputs(tmp_path, tamper, error):
    p, staged, paths = producer(tmp_path)
    if tamper == "config":
        staged.write_text(staged.read_text().replace("42", "43"))
    elif tamper == "sidecar":
        j = json.loads(p.sidecar.read_text())
        j["fingerprint"] = "0" * 64
        p.sidecar.write_text(json.dumps(j))
    elif tamper == "coverage":
        j = json.loads(p.coverage.read_text())
        j["contract"]["jit_fallback"] = True
        p.coverage.write_text(json.dumps(j))
    else:
        paths[tamper].write_bytes(b"changed file")
    with pytest.raises(ValueError, match=error):
        prepare(p, staged, paths)


def test_rebinding_before_publishing_hot_cache(tmp_path, monkeypatch):
    p, _, _ = producer(tmp_path)
    active = tmp_path / "active.sc"
    active.write_text("seeded")
    cold, warm = (tmp_path / n for n in ("cold.scm", "warm.scm"))
    cold.touch()
    warm.touch()
    commands = []

    def run(cmd, check):
        assert check and active.read_text() == "seeded"
        commands.append([str(i) for i in cmd])
        if cmd[1].name == "layer_sealed_firmware.py":
            Path(cmd[cmd.index("--out") + 1]).write_text("extracted")
        else:
            assert cmd[1].name == "rebind_hot_scm.py"
            assert cmd[cmd.index("--seeded-sc") + 1] == active
            assert cmd[cmd.index("--hot-sc") + 1].read_text() == "extracted"
            assert cmd.count("--capture") == 2

    monkeypatch.setattr(sealed.subprocess, "run", run)
    assert p.extract_capture(active, cold, warm, tmp_path) == (
        tmp_path / "rebound/cold.scm", tmp_path / "rebound/warm.scm")
    assert active.read_text() == "extracted"
    assert len(commands) == 2 and commands[0][2] == "extract-hot"


def test_phase_environment_preserves_direct_bl(monkeypatch):
    monkeypatch.setenv("QEMU_TB_DIRECT_BL", "on")
    monkeypatch.setenv("QEMU_SCOPT_SEALED_CONTEXT_PAGES", "1")
    monkeypatch.setenv("QEMU_SC_TRUSTED", "1")
    with training.instrument(clean_sealed_producer=True, QEMU_SC_SEALED="icount"):
        assert os.environ["QEMU_TB_DIRECT_BL"] == "on"
        assert os.environ["QEMU_SC_SEALED"] == "icount"
        assert "QEMU_SC_TRUSTED" not in os.environ
        assert "QEMU_SCOPT_SEALED_CONTEXT_PAGES" not in os.environ
    assert os.environ["QEMU_SCOPT_SEALED_CONTEXT_PAGES"] == "1"
    with training.instrument():
        assert os.environ["QEMU_SCOPT_SEALED_CONTEXT_PAGES"] == "1"


@pytest.mark.parametrize("key", ["QEMU_SC_NEAR_HELPERS", "QEMU_SC_STABLE_PLUGIN_LAYOUT"])
def test_phase_environment_keeps_requested_layout_across_capture_and_replay(monkeypatch, key):
    monkeypatch.delenv(key, raising=False)
    with training.instrument():
        assert key not in os.environ
    monkeypatch.setenv(key, "1")
    monkeypatch.setenv("QEMU_SC_PROFILE", "previous.qprof")
    with training.instrument(QEMU_SC_CAPTURE="cold.scm"):
        assert os.environ[key] == "1"
        assert "QEMU_SC_PROFILE" not in os.environ
        with training.instrument(**{key: "0"}):
            assert os.environ[key] == "0"
            assert "QEMU_SC_CAPTURE" not in os.environ
        assert os.environ[key] == "1"
        assert os.environ["QEMU_SC_CAPTURE"] == "cold.scm"
    with training.instrument(QEMU_SC_RESTORE_STATS="replay.json"):
        assert os.environ[key] == "1"
        assert "QEMU_SC_CAPTURE" not in os.environ
    assert os.environ["QEMU_SC_PROFILE"] == "previous.qprof"


def test_cli_requires_complete_input_and_preserves_default(tmp_path):
    parser = argparse.ArgumentParser()
    parser.set_defaults(immutable_firmware=True)
    sealed.add_arguments(parser)
    assert sealed.arguments(parser, parser.parse_args([])) is None
    for flags in (["--sealed-icount"], ["--producer-cache", str(tmp_path / "cache")]):
        with pytest.raises(SystemExit):
            sealed.arguments(parser, parser.parse_args(flags))
    p, _, _ = producer(tmp_path)
    flags = ["--sealed-icount"]
    for name in ("cache", "coverage", "trace", "config", "sidecar"):
        flags.extend(["--producer-" + name, str(getattr(p, name))])
    args = parser.parse_args(flags)
    assert sealed.arguments(parser, args) == p
    args.immutable_firmware = False
    with pytest.raises(SystemExit):
        sealed.arguments(parser, args)
    uncached = '[Machine]\nport = 42\n'
    staged = tomllib.loads(sealed.staged_config(uncached, tmp_path / "active.sc"))["Machine"]
    assert staged == {"port": 42, "supercache_flat": False, "supercache": str(tmp_path / "active.sc")}


@pytest.mark.parametrize("o4", [
    {"pipeline": "O4", "runtime_mode": "irq"},
    {"pipeline": "O4-emu", "runtime_mode": "irq"},
    {"pipeline": "O4-irq"},
])
def test_qualification_checks_whopr_and_strict_runtime(o4):
    opt = {"o4": o4, "passes": [{"pass": "firmware-inline", "stats": {"whopr_partitions": 4}}]}
    stats = {"sealed_runtime": "icount", "loaded": True, "mode": "safe",
             "regions_loaded": 3, "immutable_firmware": True, "guest_hash_checks": 0}
    sealed.verify_qualification(opt, stats)
    for key, value in (("loaded", False), ("sealed_runtime", "legacy"), ("guest_hash_checks", 1)):
        with pytest.raises(ValueError, match="sealed-icount mission"):
            sealed.verify_qualification(opt, stats | {key: value})
    opt["passes"][0]["stats"]["whopr_partitions"] = 1
    with pytest.raises(ValueError, match="four WHOPR partitions"):
        sealed.verify_qualification(opt, stats)


def test_public_o4_qualifies_on_its_semantic_activations():
    receipt = {"o4": {"pipeline": "O4", "runtime_mode": "irq", "lowering": "public-tbs"}}
    counters = {"sealed_runtime": "icount", "regions_loaded": 0,
                "immutable_firmware": True, "guest_hash_checks": 0}
    semantic = {"loaded": True, "sealed": True, "activations": 5}
    sealed.verify_qualification(receipt, counters, semantic)
    with pytest.raises(ValueError, match="activate the public O4"):
        sealed.verify_qualification(receipt, counters, semantic | {"activations": 0})
