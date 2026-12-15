from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from scopt.decode.thumb_sem import _md, decode_at, direct_call_target


# FreeRTOS Compute's xQueueGenericSend calls prvNotifyQueueSetContainer here.
CALL_PC = 0x1c88
BL = bytes.fromhex("0e f0 54 fe")
TARGET = 0x10934


def test_it_context_is_local_to_one_complete_decode():
    # All fifteen IT masks end prematurely when the input is a single
    # halfword. The following independent block starts with an ordinary BL.
    for mask in range(1, 16):
        assert decode_at(bytes((mask, 0xbf)), 0x8000)[0].mnemonic.startswith("it")
        insn, = decode_at(BL, CALL_PC)
        assert insn.mnemonic == "bl"
        assert direct_call_target(insn) == TARGET

    # A real IT and its instruction within a single block still share state.
    _, conditional = decode_at(bytes.fromhex("08 bf") + BL, CALL_PC - 2)
    assert conditional.mnemonic == "bleq"
    ordinary, = decode_at(BL, CALL_PC)
    assert direct_call_target(ordinary) == TARGET


def test_last_instruction_keeps_prefix_boundaries_and_it_condition():
    # A wide mov precedes IT EQ and the conditional BL. The last instruction
    # has the same bytes and ordinal in both captures below.
    code = bytes.fromhex("4f f4 80 71 08 bf") + BL
    start = CALL_PC - 6
    words = [0, 0, 8]
    full = decode_at(code, start, words1=words, lengths=[4, 2, 4])
    assert full[-1].mnemonic == "bleq" and full[-1].index == 2 and full[-1].in_it
    assert decode_at(code, start, words1=words, lengths=[4, 2, 4], last_only=True) == full[-1:]
    assert decode_at(code, start, words1=words, lengths=[2, 4, 4], last_only=True) is None
    assert decode_at(code + b"\xff", start, last_only=True) is None


def test_parallel_workers_own_distinct_thumb_handles():
    ready = Barrier(2)

    def decode():
        md = _md()
        ready.wait(timeout=10)
        ordinary, = decode_at(BL, CALL_PC)
        assert _md() is md
        assert (ordinary.mnemonic, direct_call_target(ordinary)) == ("bl", TARGET)
        return md

    with ThreadPoolExecutor(max_workers=2) as workers:
        handles = [workers.submit(decode) for _ in range(2)]
        assert handles[0].result() is not handles[1].result()
