"""Captured helper IDs and memory slow-path ordinals are distinct namespaces."""
from __future__ import annotations

from dataclasses import replace

import pytest

from scopt.analysis.host_calls import build_host_calls
from scopt.analysis.hostops import build_hostops
from scopt.formats.enums import SiteKind
from scopt.model.unit import Bindings, HelperBinding, Ldst
from tests.unit.test_native_splice_scm import _two_site_fixture


def _fixture():
    _, unit, requests, ca = _two_site_fixture()
    call = requests[0]
    sites = tuple(replace(s, kind=SiteKind.LDST_HELPER_CALL, aux=0)
                  if s.insn_off == call.call_off else s for s in unit.sites)
    unrelated = HelperBinding(0, 'lookup_tb_ptr', 'qemu', 'helper_lookup_tb_ptr',
                              5, call.target_abs + 4096)
    unit = replace(unit, sites=sites,
                   bindings=Bindings(helpers=(*unit.bindings.helpers, unrelated)),
                   ldst=(Ldst((None, None), call.call_off, call.continuation_off,
                              call.continuation_off, 0, 0, True),))
    return unit, call, ca


def _calls(unit, ca):
    return build_host_calls(unit, build_hostops(unit, None, ca), ca, 10)


def test_memory_call_keeps_guest_origin_without_borrowing_dispatcher_identity():
    unit, call, ca = _fixture()
    slow, regular = _calls(unit, ca)
    assert slow.host_off == call.call_off
    assert slow.reason == 'unsupported_recovery'
    assert slow.call_role == 'memory_slow_path' and slow.ldst_index == 0
    assert slow.helper_id is None and slow.helper_name is None and slow.symbol is None
    assert slow.target_abs == call.target_abs and slow.guest_pcs == call.guest_pcs
    assert slow.binding_detail == ''
    assert regular.reason is None and regular.call_role == 'tcg_helper'
    assert regular.helper_id == call.helper_id and regular.ldst_index is None


@pytest.mark.parametrize('corruption', ['index', 'range', 'bytes'])
def test_corrupt_slow_call_metadata_still_refuses(corruption):
    unit, call, ca = _fixture()
    if corruption == 'index':
        unit = replace(unit, sites=tuple(replace(s, aux=9) if s.insn_off == call.call_off
                                        else s for s in unit.sites))
    elif corruption == 'range':
        unit = replace(unit, ldst=(replace(unit.ldst[0], slow_end=call.call_off + 1),))
    else:
        code = bytearray(unit.code)
        code[call.call_off + 1] ^= 1
        unit = replace(unit, code=bytes(code))
    row = next(c for c in _calls(unit, ca) if c.host_off == call.call_off)
    assert row.reason in ('call_binding_unknown', 'call_target_mismatch')
    assert row.binding_detail
    assert row.reason != 'unsupported_recovery'


def test_real_helper_target_mismatch_has_specific_diagnostic():
    _, unit, calls, ca = _two_site_fixture()
    unit = replace(unit, bindings=Bindings(helpers=tuple(
        replace(h, func=h.func + 1) for h in unit.bindings.helpers)))
    row = _calls(unit, ca)[0]
    assert row.reason == 'call_target_mismatch'
    assert 'helper_target_mismatch' in row.binding_detail
