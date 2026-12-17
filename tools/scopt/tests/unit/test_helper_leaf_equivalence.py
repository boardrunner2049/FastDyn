"""Controls for the optional final-ELF helper checker, run in its isolated environment."""
import pytest

pytest.importorskip("angr.claripy")
from tests.qemu.helper_leaf_equivalence import Unsupported, compare


def check(old, new, *, args=(), width=32):
    return compare(bytes.fromhex(old), bytes.fromhex(new), args, width)["status"]


def test_scalar_width_and_shared_inputs():
    # Return ESI versus the literal seven. The unstated high half stays symbolic.
    assert check('89f0c3', 'b807000000c3', args=[(1, 32, 7)]) == 'equivalent'
    assert check('89f0c3', 'b807000000c3') == 'different'
    assert check('4889f0c3', 'b807000000c3', args=[(1, 32, 7)], width=64) == 'different'


def test_both_control_paths_and_all_abi_observations():
    # The carry store is observable independently of the integer return.
    store = '89770431c0c3'
    assert check(store, '897704b800000000c3') == 'equivalent'
    for altered in ('89770831c0c3', '89570431c0c3', '31c0c3', '89770431c085d27402ffc0c3'):
        assert check(store, altered) == 'different'


@pytest.mark.parametrize('code', ['8b07c3', 'e800000000c3', 'eb7fc3', 'c20800', '8ed8c3'])
def test_unsupported_effects_and_control(code):
    with pytest.raises(Unsupported):
        check(code, code)

@pytest.mark.parametrize("code", ["31db31c0c3", "4883c40831c0c3"])
def test_shared_abi_violation_never_counts_as_a_proof(code):
    with pytest.raises(Unsupported, match="preserved-register"):
        check(code, code)


def test_native_outputs_cover_high_bits_volatile_registers_and_state_stores():
    original = bytes.fromhex("8977044889f0c3")
    different_scratch = bytes.fromhex("8977044889f031f6c3")
    proof = compare(original, different_scratch, [], 64, machine_outputs=True)
    assert proof["status"] == "equivalent"
    assert proof["writes"] == [(4, 4)]
    assert proof["differing_registers"] == ["rsi"]
    assert compare(original, bytes.fromhex("89770489f0c3"), [], 64)["status"] == "different"


@pytest.mark.parametrize("code", ["700131c0c3", "d3e0700289f0c3", "6467893731c0c3"])
def test_unproved_flags_or_semantic_prefix_cannot_enter_a_proof(code):
    with pytest.raises(Unsupported):
        check(code, code)


def test_known_range_setcc_and_address_arithmetic():
    # lea eax,[rdi-8]; cmp eax,3; setbe al; movzx eax,al
    predicate = '8d47f883f8030f96c00fb6c0c3'
    for value, result in [(7, 0), (8, 1), (11, 1), (12, 0)]:
        folded = 'b8' + result.to_bytes(4, 'little').hex() + 'c3'
        assert check(predicate, folded, args=[(0, 64, value)], width=64) == 'equivalent'
    for code in ['0f96c0c3', '488d0500000000c3']:
        with pytest.raises(Unsupported):
            check(code, code)
