import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from firmbolt_guest import verify_emu_guest


@pytest.fixture
def guest(tmp_path):
    source, output = tmp_path / "original.elf", tmp_path / "firmware.elf"
    source.write_bytes(b"source")
    output.write_bytes(b"optimized")
    receipt = {
        "o4_profile": "emu",
        "stage": {"input_sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
        "native_stage": {"output_sha256": hashlib.sha256(output.read_bytes()).hexdigest()},
    }
    return source, output, receipt


@pytest.mark.parametrize("profile", ["emu", "hw", "generic", None])
def test_guest_profile(guest, profile):
    source, output, receipt = guest
    if profile is None:
        del receipt["o4_profile"]
    else:
        receipt["o4_profile"] = profile
    Path(f"{output}.rtos.json").write_text(json.dumps(receipt))
    if profile == "emu":
        assert verify_emu_guest(source, output) == receipt
    else:
        with pytest.raises(ValueError, match="expected a FirmBOLT -O4-emu receipt"):
            verify_emu_guest(source, output)


@pytest.mark.parametrize("changed", ["original", "optimized"])
def test_guest_elf_identity(guest, changed):
    source, output, receipt = guest
    Path(f"{output}.rtos.json").write_text(json.dumps(receipt))
    (source if changed == "original" else output).write_bytes(b"replaced")
    with pytest.raises(ValueError, match=f"{changed} firmware differs"):
        verify_emu_guest(source, output)
