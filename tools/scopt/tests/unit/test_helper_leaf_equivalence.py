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
    for altered in ('89770831c0c3', '89570431c0c3', '31c0c3', '89770431db31c0c3',
                    '8977044883c40831c0c3', '89770431c085d27402ffc0c3'):
        assert check(store, altered) == 'different'


@pytest.mark.parametrize('code', ['8b07c3', 'e800000000c3', 'eb7fc3', 'c20800', '8ed8c3'])
def test_unsupported_effects_and_control(code):
    with pytest.raises(Unsupported):
        check(code, code)
