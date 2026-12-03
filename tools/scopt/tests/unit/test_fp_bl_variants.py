from struct import pack

import pytest
from capstone import x86 as X

from scopt.fp_bl import _status_register
from scopt.fp_bl_variants import _same_target, variant_base


END = bytes.fromhex("f30f1efa")
ENTRY = 0x1000
BASE = 0x3000
TARGET = 0x2400
ONE = 0x3f800000


def tail(address, prefix, target=TARGET):
    return address, prefix + b"\xe9" + pack("<i", target - address - len(prefix) - 5)


@pytest.mark.parametrize("arg,mov", [(0, b"\xbf"), (1, b"\xbe")])
def test_status_inherited_from_verified_tail(arg, mov):
    name = f"scopt_spec_helper_vfp_divs_a{arg}_i32_3f800000"
    specialized = tail(ENTRY, END + mov + pack("<I", ONE))
    ordinary = tail(BASE, END)
    assert variant_base(name) == "helper_vfp_divs"
    assert _status_register(name) == X.X86_REG_RDX
    assert _same_target(specialized, ordinary, TARGET, arg, ONE)
    assert not _same_target(specialized, ordinary, TARGET, 1 - arg, ONE)
    assert not _same_target(specialized, ordinary, TARGET, arg, ONE + 1)
    assert not _same_target(specialized, tail(BASE, END, TARGET + 4), TARGET, arg, ONE)
    assert not _same_target(tail(ENTRY, END + mov + pack("<I", ONE), TARGET - 1), ordinary, TARGET, arg, ONE)


@pytest.mark.parametrize("offset,new", [(0, 0x90), (4, 0xba), (9, 0xe8)])
def test_changed_entry_status_or_return_address_rejected(offset, new):
    entry, canonical = tail(ENTRY, END + b"\xbf" + pack("<I", ONE))
    wrong = canonical[:offset] + bytes([new]) + canonical[offset + 1:]
    assert not _same_target((entry, wrong), tail(BASE, END), TARGET, 0, ONE)


@pytest.mark.parametrize("name", [None, "scopt_spec_helper_vfp_divs_a2_i32_3f800000",
                        "scopt_spec_helper_vfp_muladds_a0_i32_0", "scopt_spec_helper_vfp_adds_a0_i64_0",
                        "scopt_spec_helper_vfp_adds_a1_i32_0001", "scopt_spec_helper_vfp_sitos_a0_i32_1"])
def test_unreviewed_specialization_has_no_status_contract(name):
    assert variant_base(name) is None
    assert _status_register(name) is None
