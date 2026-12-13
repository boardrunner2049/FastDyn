"""Caller facts must survive export and agree with the original unit on audit."""

from dataclasses import replace

import pytest

from scopt.canon import sha256_id
from scopt.decode.x86 import sweep
from scopt.model.native import InlineCall, NativeFrameBody
from scopt.splice_layout import materialize_splice, prepare_splice_layout
from scopt.validate_sym.native_helper_graph import (
    prepare_helper_graph_splice, verify_helper_graph_splice, verify_helper_graph_splice_body,
)
from scopt.validate_sym.native_inline import NativeInlineError
from tests.unit.test_native_udiv import _fixture


def compile_site(arg, *, specialize=True):
    unit, req, base = _fixture()
    # Same captured CALL at +9. The other caller-specific bytes set ESI.
    setup = b"\xbe" + arg.to_bytes(4, "little")
    code = setup.ljust(req.call_off, b"\x90") + unit.code[req.call_off:]
    unit = replace(unit, code=code, content_hash=sha256_id(unit.record + code + unit.search))
    # TEST ESI; JZ zero; MOV EAX, 11; RET; zero: MOV EAX, 22; RET
    source = bytes.fromhex("85f6 7406 b80b000000 c3 b816000000 c3")
    req = replace(req, unit_hash=unit.content_hash, callee_code=source)
    graph = (NativeFrameBody(req.elf_address, source),)
    splice = prepare_helper_graph_splice(unit, req, base, graph, selected_root=True,
                                         fixed_point_budget=4096, specialize_arguments=specialize)
    req = prepare_splice_layout(unit, replace(req, splice=splice), base)
    return unit, req, base


def test_caller_fact_splice_roundtrips_and_audits_original_setup():
    _, ordinary, _ = compile_site(0, specialize=False)
    unit, zero, base = compile_site(0)
    _, one, _ = compile_site(1)
    assert ordinary.splice.caller_arguments == ()
    assert zero.splice.caller_arguments == (("rsi", 0),)
    assert one.splice.caller_arguments == (("rsi", 1),)
    assert len({ordinary.splice.code, zero.splice.code, one.splice.code}) == 3
    assert any(i.mnemonic == "je" for i in sweep(ordinary.splice.code, 0))
    for req in (zero, one):
        assert not any(i.mnemonic == "je" for i in sweep(req.splice.code, 0))
    imported = InlineCall.from_json(zero.to_json())
    verify_helper_graph_splice_body(imported)
    verify_helper_graph_splice(unit, imported, base)
    emitted = materialize_splice(unit, imported, base)
    assert emitted.code[zero.call_off:zero.call_off + len(zero.splice.code)] == zero.splice.code
    forged = replace(imported, splice=one.splice)
    with pytest.raises(NativeInlineError, match="original call site"):
        verify_helper_graph_splice(unit, forged, base)


def test_argument_study_enables_helper_context_specialization():
    from scopt.manager import load_pipeline

    host = next(e for e in load_pipeline("study-arguments").passes if e.name == "host-inline")
    assert host.params["trusted_caller_arguments"] is True
    assert not host.params.get("trusted_helper_switches", False)


@pytest.mark.parametrize("facts", [
    [["rsp", 1]], [["rsi", True]], [["rsi", -1]], [["rsi", 0], ["rsi", 1]],
])
def test_reimport_rejects_invalid_context(facts):
    _, req, _ = compile_site(1)
    doc = req.to_json()
    doc["splice"]["caller_arguments"] = facts
    with pytest.raises(ValueError, match="invalid helper caller arguments"):
        InlineCall.from_json(doc)
