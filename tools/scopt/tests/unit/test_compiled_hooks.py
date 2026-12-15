import ctypes
import hashlib
import json

import pytest

from scopt.commands.compile_hooks import compile_hooks, mmio


def test_mmio_catalog_compiles_and_evaluates_live_state(tmp_path):
    request = {"kind": "mmio", "state_size": 4, "expr": [[3, 1, 0], [1, 0, 1], [5, 0, 0]]}
    record = json.dumps(request, separators=(",", ":"))
    manifest = tmp_path / "requests.jsonl"
    manifest.write_text((record + "\n") * 2)
    library = tmp_path / "hooks.so"
    assert compile_hooks(manifest, library) == 1
    read = getattr(ctypes.CDLL(str(library)), "scopt_hook_" + hashlib.sha256(record.encode()).hexdigest())
    read.argtypes = [ctypes.POINTER(ctypes.c_uint8)]
    read.restype = ctypes.c_uint32
    state = (ctypes.c_uint8 * 4)(0, 0xff, 0xff, 0)
    assert read(state) == 65536
    state[2] = 0
    assert read(state) == 256


@pytest.mark.parametrize("expr", [[[4, 2, 0]], [[5, 0, 0]], [[1, 0, 1], [1, 0, 2]]])
def test_mmio_rejects_invalid_state_or_stack(expr):
    with pytest.raises(ValueError):
        mmio({"state_size": 4, "expr": expr})


def test_thumb_add_sets_nzcv_and_preserves_other_status_bits(tmp_path):
    pytest.importorskip("pypcode")
    from scopt.hook_fragments import lower_fragment
    import subprocess

    lines, masks = lower_fragment("thumb", bytes.fromhex("0130"))  # adds r0, #1
    assert masks == [0x10001, 0x10001, 1]
    source = "#include <stdint.h>\nuint32_t add(uint64_t *regs) {\n" + "\n".join(lines) + "\n}"
    library = tmp_path / "add.so"
    subprocess.run(["cc", "-fPIC", "-shared", "-x", "c", "-", "-o", library], input=source,
                   text=True, check=True)
    add = ctypes.CDLL(str(library)).add
    add.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    for value, expected, nzcv in ((0xffffffff, 0, 6), (0x7fffffff, 0x80000000, 9), (12, 13, 0)):
        regs = (ctypes.c_uint64 * 17)()
        regs[0], regs[16] = value, 0xf1000000
        add(regs)
        assert (regs[0], regs[16]) == (expected, (nzcv << 28) | 0x01000000)
