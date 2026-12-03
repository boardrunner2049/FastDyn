from types import SimpleNamespace as Namespace

import pytest

from scopt.decode.x86 import decoder
from scopt.memory_bl_contract import _DISPATCH_LAYOUT, _DISPATCH_QEMU, check_spill_frame
from scopt.tcg_spills import SpillFrame


def instruction(encoded):
    op, = decoder().disasm(bytes.fromhex(encoded), 0)
    return op


@pytest.mark.parametrize("store,load", [
    ("89842480000000", "8b842480000000"),       # First temporary, four bytes.
    ("4889842478040000", "488b842478040000"),   # Last temporary, eight bytes.
])
def test_spill_requires_dominating_matching_store(store, load):
    frame = SpillFrame()
    assert frame.classify(instruction(load)) is False
    assert frame.classify(instruction(store)) is True
    assert not frame.paired()
    assert frame.classify(instruction(load)) is True
    assert frame.paired()
    assert frame.classify(instruction("31c0")) is None


def test_reject_partial_alias():
    frame = SpillFrame()
    assert frame.classify(instruction("4889842480000000")) is True
    for encoded in ("89842484000000", "8b842480000000"):
        assert frame.classify(instruction(encoded)) is False


@pytest.mark.parametrize("encoded", [
    "8984247c000000",        # Outgoing argument area.
    "89842480040000",        # Padding below saved registers.
    "89842482000000",        # Unaligned temporary.
    "89844480000000",        # Indexed.
    "644889842480000000",    # Segment override.
    "488da42480000000",      # Move RSP.
    "488d842480000000",      # Expose a pointer to the frame.
    "488bA42480000000",      # Load RSP from the frame.
    "4889ac2480000000",      # Spill the env pointer register.
    "50", "5c", "c3",        # Implicit RSP updates.
    "c784248000000001000000",  # Immediate without a scalar source register.
])
def test_reject_unknown_or_escaping_stack_access(encoded):
    assert SpillFrame().classify(instruction(encoded)) is False


def test_bind_capture_frame_to_dispatcher_and_allocator_build():
    code = bytes.fromhex("55534154415541564157488bef4881c478fbffffffe633c0"
                         "4881c488040000c5f877415f415e415d415c5b5dc3")
    info = Namespace(prologue=code, prologue_end=len(code), epilogue_off=22, tb_ret_off=24)
    source = Namespace(run_info=info, header=Namespace(prologue_end=len(code)))
    layout = Namespace(exe_sha256=_DISPATCH_QEMU, envlayout_id=_DISPATCH_LAYOUT)
    lookup = Namespace(cpu_model="cortex-m4", source=source, layout=layout)
    check_spill_frame(lookup)
    for obj, attr, value in ((info, "prologue", code[:16] + b"\x70" + code[17:]),
                             (info, "tb_ret_off", 22), (info, "prologue_end", 40),
                             (source.header, "prologue_end", 40),
                             (layout, "exe_sha256", "unreviewed"),
                             (layout, "envlayout_id", "unreviewed")):
        original = getattr(obj, attr)
        setattr(obj, attr, value)
        with pytest.raises(ValueError, match="temporary frame"):
            check_spill_frame(lookup)
        setattr(obj, attr, original)
