from dataclasses import replace

import pytest

from scopt.validate_sym.equiv import check_equiv
from scopt.validate_sym.helper_rebinding import LeafProofError, check_continuation
from scopt.validate_sym.mutants import MINI_LAYOUT, MSR, OFF_R, SynthUnit
from scopt.validate_sym.program import ProvedHelperCall


@pytest.mark.parametrize("code", [
    "89f031f639c0",        # Read before overwrite.
    "66be000039c0c3",      # A partial write leaves the high bits live.
    "be00000000740190",    # Conditional control still consumes incoming flags.
    "be00000000d3e0c3",    # A variable shift can preserve the flags.
    "39c0ffd0",            # A second call can see the different input.
    "39c07405be00000000",  # A branch can bypass the write.
])
def test_native_continuation_requires_scratch_and_flags_dead(code):
    with pytest.raises(LeafProofError):
        check_continuation(bytes.fromhex(code), ["rsi"])


def test_native_continuation_establishes_death_before_any_edge():
    check_continuation(bytes.fromhex("488945008d730339c0c3"), ["rsi"])


def caller(read_scratch=False, read_flags=False):
    unit = SynthUnit("caller")
    a = unit.a
    unit.prefix()
    a.mov_rdi_rbp()
    a.mov_r_imm("rsi", 7)
    off = a.call_pool("p_msr")
    if read_scratch:
        a.mov_env_r(OFF_R[0], "rsi")
    if read_flags:
        a.jcc("ne", "exitreq")
    unit.goto_tb(0, 0x1234)
    original = unit.build()
    slot = a.labels["p_msr"]
    target = MSR + 32
    code = original.code[:slot] + target.to_bytes(8, "little") + original.code[slot + 8:]
    proof = ProvedHelperCall(MSR, target, slot, (("rsi", 7),), ("rsi",), True)
    return original, replace(original, code=code, proved_calls={off: proof}), off


def test_continuation_observes_the_changed_volatile_registers_and_flags():
    for scratch, flags in ((False, False), (True, False), (False, True)):
        original, candidate, _ = caller(scratch, flags)
        assert check_equiv(original, candidate, layout=MINI_LAYOUT).ok == (not scratch and not flags)


def test_changed_call_binding_or_argument_rejects_projection():
    original, candidate, off = caller()
    proof = candidate.proved_calls[off]
    for change in ({"target": proof.target + 1}, {"original": 123}, {"slot": proof.slot + 8},
                   {"arguments": (("rsi", 8),)}):
        mutated = replace(candidate, proved_calls={off: replace(proof, **change)})
        assert not check_equiv(original, mutated, layout=MINI_LAYOUT).ok
    assert not check_equiv(original, replace(candidate, proved_calls={}), layout=MINI_LAYOUT).ok
