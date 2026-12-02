import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

LIB = Path(__file__).resolve().parents[1] / "lib"
sys.path.insert(0, str(LIB))
from freertos_board import (CPU, FASTDYN_MACHINE, INPUT_ADDRESS, PROPERTIES,
                            artifact_with_board_identity, check_prepared_board)


def test_bare_cache_uses_adjacent_execution_bundle(tmp_path):
    cache = tmp_path / "cache.sc"
    cache.touch()
    with pytest.raises(ValueError, match="no execution bundle"):
        artifact_with_board_identity(cache)
    (tmp_path / "bundle.json").touch()
    assert artifact_with_board_identity(cache) == tmp_path
    assert artifact_with_board_identity(tmp_path) == tmp_path


@pytest.mark.parametrize("cache", [True, False])
def test_generated_freertos_board_and_stale_capture(tmp_path, cache):
    nm = tmp_path / "arm-nm"
    nm.write_text("#!/bin/sh\necho '100 T vComputeWindowStart'\necho '110 T vComputeDone'\n")
    nm.chmod(0o755)
    out = tmp_path / "fw.toml"
    cmd = [sys.executable, LIB / "gen_toml.py", "fixture.elf", out, "fixture"]
    subprocess.run(cmd if cache else [*cmd, "--no-cache"], check=True,
                   env={**os.environ, "TREBUCHET_FASTDYN": "/checkout",
                        "TREBUCHET_QEMU": "/target/qemu", "ARM_PREFIX": str(tmp_path / "arm-")})
    cfg = tomllib.loads(out.read_text())
    assert cfg["Machine"]["properties"] == PROPERTIES
    assert cfg["Machine"]["qemu_path"] == "/target/qemu"
    assert ("supercache" in cfg["Machine"]) == cache
    assert int(cfg["Memory"]["input"][0]["base_address"], 0) == INPUT_ADDRESS
    settings = {"cpus": [{"machine": FASTDYN_MACHINE, "cpu": CPU}], "machine_properties": PROPERTIES}
    manifest = tmp_path / "fw.sc.fastdyn.json"
    manifest.write_text(json.dumps({"inputs": {"settings": settings}}))
    check_prepared_board(out, manifest)
    del settings["machine_properties"]
    manifest.write_text(json.dumps({"inputs": {"settings": settings}}))
    with pytest.raises(ValueError, match="regenerate the fixture capture"):
        check_prepared_board(out, manifest)
    settings["machine_properties"] = PROPERTIES
    manifest.write_text(json.dumps({"inputs": {"settings": settings}}))
    out.write_text(out.read_text().replace("num-irq = 32", "num-irq = 240"))
    with pytest.raises(ValueError, match="regenerate the fixture capture"):
        check_prepared_board(out, manifest)
