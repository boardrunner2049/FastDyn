import os
from pathlib import Path
import subprocess

import pytest

from scopt.o4 import matches_o4_receipt


DRIVER = Path(__file__).resolve().parents[1] / "trebuchet.sh"


@pytest.mark.parametrize(("target", "command"), [
    ("O4-hw", ["-m", "firmbolt", "-O4"]),
    ("O4-emu", ["-m", "scopt", "optimize", "-O4-emu"]),
])
def test_target_dispatch_preserves_arguments(tmp_path, target, command):
    python = tmp_path / "show-arguments"
    python.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    python.chmod(0o755)
    supplied = ["path with spaces", "--extra", "two words"]
    result = subprocess.run([DRIVER, target, *supplied], check=True, text=True, capture_output=True,
                            env=dict(os.environ, TREBUCHET_PYTHON=str(python)))
    assert result.stdout.splitlines() == [*command, *supplied]


@pytest.mark.parametrize(("o4", "expected"), [
    ({"pipeline": "O4-emu", "runtime_mode": "irq"}, "irq"),
    ({"pipeline": "O4-emu", "runtime_mode": "ordinary"}, "ordinary"),
    ({"pipeline": "O4-emu", "runtime_mode": "sealed"}, "sealed"),
    ({"pipeline": "O4-irq"}, "irq"),
    ({"pipeline": "O4"}, "sealed"),
    ({"pipeline": "O4", "snapshot": {"sealed": False}}, "ordinary"),
    ({"pipeline": "O4-emu"}, None),
    ({"pipeline": "O4-hw", "runtime_mode": "sealed"}, None),
    ({"pipeline": "O4-irq", "runtime_mode": "sealed"}, None),
])
def test_emulator_receipt_matches_only_its_execution_mode(o4, expected):
    matches = {mode for mode in ("sealed", "ordinary", "irq") if matches_o4_receipt(o4, mode)}
    assert matches == ({expected} if expected else set())
