import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

RUNNER = Path(__file__).resolve().parents[1] / "runner"
sys.path.insert(0, str(RUNNER))
import arducopter_task_sample as sample
from arducopter_mission import preflight_readiness
from arducopter_pass_report import factorial, gain, observations
from arducopter_training import trained_helper_spec_env
from scopt.helper_spec import HELPER_SPEC_ENV


@pytest.mark.parametrize("lines,expected", [
    (["ArduPilot ready with GPS and EKF initialized"], "ready"),
    (["readiness wait timed out with state={}", "mission start requested"], "timeout"),
    (["mission start requested", "ArduPilot ready with GPS and EKF initialized"], "unreported"),
    ([], "unreported"),
])
def test_preflight_readiness_uses_only_the_pilot_status_before_auto(tmp_path, lines, expected):
    log = tmp_path / "mission.log"
    log.write_text("".join(f"1.0000 [mission] {line}\n" for line in lines))
    assert preflight_readiness(log) == expected


def test_offline_specialization_replays_with_the_generic_translator():
    receipt = {"o4": {"helper_spec": {"enabled": True}}}
    env = {HELPER_SPEC_ENV: "off", "QEMU_TB_DIRECT_BL": "off"}
    assert trained_helper_spec_env(receipt) == env
    assert trained_helper_spec_env({"o4": {}}) == env
    with pytest.raises(ValueError, match="legacy capture-time"):
        trained_helper_spec_env({"o4": {"helper_spec": {"enabled": True, "captured_enabled": True}}})
    with pytest.raises(ValueError, match="does not match the trained cache"):
        trained_helper_spec_env(receipt, False)


def test_standalone_sample_files_recreate_known_factorial_effects(tmp_path):
    arms = {"open-off": 1, "open-on": 1.1, "sealed-off": 1.2, "sealed-on": 1.32}
    for block in (1, 2):
        for arm, speed in arms.items():
            directory = tmp_path / f"block-{block:02d}-{arm}"
            directory.mkdir()
            mode, direct = arm.split("-")
            metadata = {"names": ["task"], "step_ns": 3500, "contract": {"shift": 4}, "seed": 1,
                        "mode": mode, "direct_bl": direct, "artifact": "hot-" + direct, "guest_sha256": "fw"}
            (directory / "observation.json").write_text(json.dumps(metadata))
            tasks = {"tasks": [{"calls": block, "active_ns": block * 100 / speed}]}
            (directory / "tasks.json").write_text(json.dumps(tasks))
    metrics = factorial(observations(tmp_path), 2)["fixed_mix"]
    assert gain(metrics["direct_BL_mean"])[0] == pytest.approx(10)
    assert gain(metrics["sealed_mean"])[0] == pytest.approx(20)
    assert gain(metrics["direct_BL_by_sealed_interaction"])[0] == pytest.approx(0)
    assert gain(metrics["sealed-on_vs_open-off"])[0] == pytest.approx(32)
    path = tmp_path / "block-02-sealed-on/observation.json"
    wrong = json.loads(path.read_bytes()) | {"artifact": "other-hot-artifact"}
    path.write_text(json.dumps(wrong))
    with pytest.raises(ValueError, match="arm inputs changed"):
        observations(tmp_path)



def test_uncertified_open_exact_pc_replay_is_rejected(tmp_path, monkeypatch):
    training = tmp_path / "training"
    training.mkdir()
    sealed = training / "sealed"
    sealed.mkdir()
    (sealed / "qualification.json").touch()
    artifacts = tmp_path / "artifact"
    artifacts.mkdir()
    o4 = {"pipeline": "O4", "runtime_mode": "irq", "phase": "steady", "pgo_launch": "--helper-site-profile"}
    data = {
        "optimization.json": {"status": "published", "downgraded": [], "o4": o4, "artifact_dir": str(artifacts)},
        "runtime_identity.json": {"qemu_sha256": "sha256:q"},
        "bundle.json": {"image_hash": "sha256:f"}, "result.json": {"valid": True},
    }
    monkeypatch.setattr(sample, "read", lambda path: data[path.name])
    monkeypatch.setattr(sample, "sha256_file", lambda path: "sha256:f")
    monkeypatch.setattr(sample, "verify_manifest", lambda path: [])
    args = SimpleNamespace(training=training, mode="open", coverage=None)
    with pytest.raises(ValueError, match="open exact-PC replay"):
        sample.cache_input(args, training / "warm.toml", tmp_path / "firmware", {"qemu_sha256": "q"})
