"""The linker, sidecar and optional audit agree on a private helper switch."""

from dataclasses import replace
import struct

import pytest

from scopt.analysis.helper_jump_table import _read_tables
from scopt.canon import sha256_id
from scopt.model.native import InlineCall, NativeFrameBody
from scopt.splice_layout import materialize_splice, prepare_splice_layout
from scopt.validate_sym.native_helper_graph import (
    prepare_helper_graph_splice, verify_helper_graph_splice, verify_helper_graph_splice_body,
)
from scopt.validate_sym.native_inline import NativeInlineError
from tests.unit.test_helper_argument_splice import compile_site


@pytest.mark.parametrize("call_frame,direct_return,trim", (
    (False, False, False), (True, False, False), (False, True, False), (False, False, True),
))
def test_splice_serializes_switch_and_audit_rederives_caller_context(call_frame, direct_return, trim):
    unit, req, base = compile_site(1)
    addr = req.elf_address
    # cmp esi,1; ja default; lea rdx,[rip+disp]; movsxd rax,[rdx+rsi*4];
    # add rax,rdx; jmp rax; case0, case1 and default return distinct ints.
    # The fixture's setup uses MOV ESI,1, which zero extends RSI.
    source = bytes.fromhex("83fe01 7720 488d1500000000 486304b2 4801d0 ffe0 "
                           "b811000000 c3 b822000000 31d2 31c9 c3 b833000000 c3")
    # The continuation defines EDX before any use. Only the first XOR in
    # case 1 is eligible, since the second establishes the return flags.
    off = req.continuation_off
    code = unit.code[:off] + bytes.fromhex("ba01000000") + unit.code[off + 5:]
    unit = replace(unit, code=code, content_hash=sha256_id(unit.record + code + unit.search))
    table = addr + 0x3000
    source = source[:8] + struct.pack("<i", table - (addr + 12)) + source[12:]
    targets = (addr + 21, addr + 27)
    data = struct.pack("<ii", *(t - table for t in targets))
    tables = _read_tables(source, addr, lambda va, size: data if (va, size) == (table, 8) else None)
    assert len(tables) == 1
    req = replace(req, callee_code=source, splice=None, unit_hash=unit.content_hash)
    graph = (NativeFrameBody(addr, source),)
    splice = prepare_helper_graph_splice(unit, req, base, graph, selected_root=True,
                                         fixed_point_budget=4096, specialize_arguments=True,
                                         helper_tables=tables, switch_call_frame=call_frame,
                                         switch_direct_return=direct_return, trim_return_clears=trim)
    assert splice.call_lowering.resolved_switches == 1
    req = prepare_splice_layout(unit, replace(req, splice=splice), base)
    imported = InlineCall.from_json(req.to_json())
    assert imported.splice.helper_tables == tables
    assert imported.splice.switch_call_frame == call_frame
    assert imported.splice.switch_direct_return == direct_return
    assert imported.splice.dead_return_clears == (("rdx",) if trim else ())
    verify_helper_graph_splice_body(imported)
    verify_helper_graph_splice(unit, imported, base)
    output = materialize_splice(unit, imported, base)
    assert output.code[req.call_off:req.call_off + len(splice.code)] == splice.code
    wrong_table = replace(tables[0], index_reg="rdx")
    with pytest.raises(NativeInlineError, match="table descriptor"):
        verify_helper_graph_splice_body(replace(imported, splice=replace(imported.splice, helper_tables=(wrong_table,))))
    wrong = replace(imported, splice=replace(imported.splice, caller_arguments=(("rsi", 0),)))
    with pytest.raises(NativeInlineError):
        verify_helper_graph_splice(unit, wrong, base)
    if trim:
        malformed = imported.to_json()
        malformed["splice"]["dead_return_clears"] = ["rax"]
        with pytest.raises(ValueError):
            InlineCall.from_json(malformed)


def test_packaged_switch_policy_only_enables_switch_resolution():
    from scopt.commands.optimize import is_o4_pipeline
    from scopt.manager import PIPELINES_DIR, load_pipeline

    control, candidate = (load_pipeline(PIPELINES_DIR / f"{name}.toml")
                          for name in ("O4-arguments", "O4-switches"))
    assert is_o4_pipeline(candidate)
    assert candidate.allowed_capabilities == control.allowed_capabilities
    for old, new in zip(control.passes, candidate.passes, strict=True):
        extra = {"trusted_helper_switches": True} if old.name == "host-inline" else {}
        assert new == replace(old, params={**old.params, **extra})
