import importlib.util
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest


GENERATOR = Path(__file__).resolve().parents[1] / "experiments/firmware_index/fixture.py"
BINUTILS = ["arm-none-eabi-" + name for name in ("as", "ld", "nm", "objcopy")]


@pytest.mark.skipif(any(shutil.which(tool) is None for tool in BINUTILS), reason="requires Arm binutils")
@pytest.mark.parametrize(("layout", "count", "stride"), [
    ("alternating-2", 2, 8), ("table-16x32", 16, 32),
    ("table-128x64", 128, 64), ("table-128x1024", 128, 1024),
])
def test_target_layout_and_guest_checks(tmp_path, layout, count, stride):
    elf = tmp_path / "guest.elf"
    subprocess.run([sys.executable, GENERATOR, elf, "--layout", layout, "--iterations", "512"],
                   check=True)
    syms = {}
    for line in subprocess.check_output(["arm-none-eabi-nm", elf], text=True).splitlines():
        addr, _, name = line.split()
        syms[name] = int(addr, 16)
    assert syms["iter"] == 512
    if layout == "alternating-2":
        assert syms["target2"] - syms["target"] == stride
        return

    text = tmp_path / "guest.text"
    subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", "-j", ".text", elf, text], check=True)
    code = text.read_bytes()
    first = syms["jump0"]
    for i in range(count):
        pc = syms[f"jump{i}"]
        assert pc == first + stride * i
        entry, = struct.unpack_from("<I", code, syms["targets"] - 0x08004000 + 4 * i)
        assert entry == pc | 1
        start = pc - 0x08004000
        assert struct.unpack_from("<H", code, start)[0] == 0x2800 | i  # cmp r0, #i
        assert code[start + 6:start + 10] == bytes.fromhex("01 35 70 47")  # adds r5,#1; bx lr


def test_sealed_replays_belong_to_their_runtime_and_firmware_index(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(GENERATOR.parent))
    spec = importlib.util.spec_from_file_location("firmware_index_compare", GENERATOR.with_name("compare.py"))
    compare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compare)

    invoked = []
    monkeypatch.setattr(compare.subprocess, "check_output", lambda *a, **kw:
                        "08004400 t source\n08004800 t jump0\n")

    def run_guest(qemu, elf, index, *, cache, replay):
        invoked.append((qemu, index, cache, replay.copy()))
        if "QEMU_SC_V7_STATS" in replay:
            Path(replay["QEMU_SC_V7_STATS"]).write_text('{"sealed_runtime":"icount"}')

    monkeypatch.setattr(compare, "sample", run_guest)
    replays = compare.prepare_replays("qemu-a", "qemu-b", tmp_path / "fixture", "sealed-icount")
    assert len(replays) == 4
    assert len({args["cache"] for args in replays.values()}) == 4
    for arm, qemu in (("control", "qemu-a"), ("candidate", "qemu-b")):
        for index in ("on", "off"):
            entry = replays[arm, index]
            producer, validated = [row for row in invoked if row[:2] == (qemu, index)]
            assert producer[2] == validated[2] == entry["cache"]
            assert producer[3]["QEMU_SCOPT_SEALED_RANGES"] == "8004400-8004402,8004800-8004802"
            assert "QEMU_SCOPT_SEALED_RANGES" not in validated[3]
            assert entry["replay"] == {"QEMU_SC_SEALED": "icount", "QEMU_SC_IMMUTABLE_FIRMWARE": "1"}
