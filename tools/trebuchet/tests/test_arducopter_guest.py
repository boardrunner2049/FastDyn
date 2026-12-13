import hashlib
import json
import os
from pathlib import Path
import sys
import tomllib

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runner"))
import arducopter_guest as guest


@pytest.mark.parametrize(("reported_profile", "rebound", "error"), [
    ("emu", "0x8000 callback", None),
    ("hw", "0x8000 callback", "O4-emu"),
    ("emu", "0x8010 callback", "resolved peripheral binding"),
    ("emu", "0x8000 callback *", "resolved peripheral binding"),
])
def test_guest_build_selects_firmbolt_emulator_profile(tmp_path, monkeypatch, reported_profile, rebound, error):
    image = tmp_path / "input.elf"
    image.write_bytes(b"original")
    binding = tmp_path / "binding"
    binding.mkdir()
    (binding / "firmware.sha256").write_text(hashlib.sha256(image.read_bytes()).hexdigest())
    (binding / "modifiers.txt").write_text("")
    (binding / "virtuals.txt").write_text("0x8000 callback\n")
    config = tmp_path / "input.toml"
    config.write_text('[Machine]\nplatform="STM32F427"\n[[CPU.cpu0]]\ncpu="cortex-m4"\n'
                      'binary="input.elf"\nexisting_config_path="binding"\n')
    profile = tmp_path / "profile.toml"
    profile.write_text('labeled_conf="labels"\n')
    (tmp_path / "labels").mkdir()
    checkout = tmp_path / "selected-firmbolt"
    frontend = checkout / "src"
    (frontend / "firmbolt").mkdir(parents=True)
    (frontend / "firmbolt/__main__.py").touch()
    monkeypatch.setenv("FIRMBOLT_SRC", str(checkout))
    monkeypatch.setenv("FIRMBOLT_REPO", str(tmp_path / "other"))
    monkeypatch.setattr(guest, "owners", lambda image, points: ["callback"])
    monkeypatch.setattr(guest, "instructions", lambda image, points: {0x8000: b"hook"})
    calls = []

    def run(args, *, check, **kwargs):
        calls.append(args)
        if args[1:3] == ["-m", "firmbolt"]:
            assert kwargs["cwd"] == frontend
            assert kwargs["env"]["PYTHONPATH"].split(os.pathsep)[0] == str(frontend)
            release = args[args.index("--release-dir") + 1]
            release.mkdir()
            (release / "firmware.elf").write_bytes(b"optimized")
            receipt = {"o4_profile": reported_profile,
                       "stage": {"input_sha256": hashlib.sha256(image.read_bytes()).hexdigest()},
                       "native_stage": {"output_sha256": hashlib.sha256(b"optimized").hexdigest()}}
            (release / "firmware.elf.rtos.json").write_text(json.dumps(receipt))
        else:
            resolved = out / "resolved"
            resolved.mkdir()
            (resolved / "modifiers.txt").write_text("# no modifiers\n")
            (resolved / "virtuals.txt").write_text(rebound + "  # rebound\n")

    monkeypatch.setattr(guest.subprocess, "run", run)
    out = tmp_path / "out"
    bolt = tmp_path / "llvm-bolt"
    if error:
        with pytest.raises(ValueError, match=error):
            guest.build(config, tmp_path, profile, bolt, out)
        assert not (out / "uncached.toml").exists()
        return
    result = guest.build(config, tmp_path, profile, bolt, out)
    assert calls[0] == [sys.executable, "-m", "firmbolt", "-O4-emu", "--cpu", "cortex-m4",
                        "--bolt", bolt, "--flash", "0x08400000:0x400000", "--release-dir",
                        out / "release", image, "--", "--firmbolt-arm-target1=abs",
                        f"--skip-funcs-file={out / 'peripheral-functions.txt'}"]
    assert tomllib.loads(result.read_text())["CPU"]["cpu0"][0]["binary"] == str(out / "release/firmware.elf")
