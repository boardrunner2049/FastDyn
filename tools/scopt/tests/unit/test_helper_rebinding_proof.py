from dataclasses import replace

import pytest

from scopt.validate_sym.equiv import check_equiv
from scopt.validate_sym.helper_rebinding import CallerTargets, LeafProofError, check_continuation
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


def test_identical_tail_entry_retains_the_same_call_outputs():
    original, candidate, off = caller(read_scratch=True, read_flags=True)
    contract = replace(candidate.proved_calls[off], identical_tail_entry=True, differing=(), arguments=())
    assert check_equiv(original, replace(candidate, proved_calls={off: contract}), layout=MINI_LAYOUT).ok


def test_changed_call_binding_or_argument_rejects_projection():
    original, candidate, off = caller()
    proof = candidate.proved_calls[off]
    for change in ({"target": proof.target + 1}, {"original": 123}, {"slot": proof.slot + 8},
                   {"arguments": (("rsi", 8),)}):
        mutated = replace(candidate, proved_calls={off: replace(proof, **change)})
        assert not check_equiv(original, mutated, layout=MINI_LAYOUT).ok
    assert not check_equiv(original, replace(candidate, proved_calls={}), layout=MINI_LAYOUT).ok


@pytest.mark.parametrize("case", ("plain", "tail", "wrong_tail", "no_landing", "no_source_landing",
                                  "declared_edit", "missing_edit", "stale_fixup", "record",
                                  "search", "foreign_source", "foreign_destination", "source_reoccupied", "wrong_program"))
def test_project_helper_call_at_actual_linked_address(case):
    from types import SimpleNamespace

    from scopt.link import relocate_unit, rewrite_unit
    from scopt.model.unit import Fixup
    from scopt.passes.base import Patch
    from scopt.validate_sym.helper_rebinding import LeafCallVerifier
    from scopt.validate_sym.program import World, program_of
    from tests.unit.test_helper_tail import _source_with_pool_call

    source, request, base, off, slot = _source_with_pool_call()
    helper = source.bindings.helpers[0]
    target = helper.func + 64
    code = bytearray(source.code)
    code[off-5:off] = bytes.fromhex("be07000000")
    code[off+6:off+8] = bytes.fromhex("39c0")
    fix = Fixup(request.call_off+1, 4, "rel_minus_delta", 0, "ext.helper", helper.func)
    source = replace(source, code=bytes(code), reloc=replace(source.reloc, fixups=(fix,)))
    verifier = object.__new__(LeafCallVerifier)
    verifier.source = SimpleNamespace(header=SimpleNamespace(code_address=base))
    verifier.module = helper.module
    verifier.masks = {(helper.name, helper.func): (0, helper.func)}
    verifier.function = lambda addr: (addr, helper.symbol if addr == helper.func else "variant", b"\xc3")
    tail_cases = ("tail", "wrong_tail", "no_landing", "no_source_landing")
    if case in tail_cases:
        prefix = b"" if case == "no_source_landing" else bytes.fromhex("f30f1efa")
        disp = target - helper.func - len(prefix) - 5 + int(case == "wrong_tail")
        wrapper = prefix + b"\xe9" + disp.to_bytes(4, "little", signed=True)
        destination = (b"" if case == "no_landing" else bytes.fromhex("f30f1efa")) + b"\xc3"
        verifier.function = lambda addr: ((addr, helper.symbol, wrapper) if addr == helper.func
                                          else (addr, "destination", destination))

    def compare(old, new, facts):
        if case in tail_cases:
            raise LeafProofError("not an identical tail entry")
        assert (old, new) == (helper.func, target)
        assert dict(facts)["rsi"] == 7
        return {"status": "equivalent", "writes": [], "differing_registers": []}

    verifier.compare = compare
    patch = Patch(source.uid, off-7, b"\x90\x90", b"\x66\x90", "dho_nop", "test")
    patches = (patch,) if case in ("declared_edit", "missing_edit") else ()
    current = rewrite_unit(source, patches) if patches else source
    linked = relocate_unit(current, current.tb_offset + 512)
    body = bytearray(linked.body)
    body[slot:slot+8] = target.to_bytes(8, "little")
    if case == "stale_fixup":
        field = fix.field_off
        body[field:field+4] = source.code[field:field+4]
    if case == "search":
        body[-1] ^= 1
    linked = replace(linked, body=bytes(body), rebound_helper_slots=((slot, helper.func, target),))
    if case == "record":
        linked = replace(linked, record=source.record)
    foreign = CallerTargets((), ())
    if case in ("foreign_source", "foreign_destination"):
        address = base + source.tc_offset + off
        foreign = (CallerTargets((address,), ()) if case == "foreign_source"
                   else CallerTargets((), (address + linked.delta,)))
    if case == "source_reoccupied":
        foreign = CallerTargets((), (base + source.tc_offset + off,))
    program = program_of(source, World(base, None, None))
    program = replace(program, base=program.base+linked.delta, struct_base=program.struct_base+linked.delta,
                      own_end=program.own_end+linked.delta, code=bytes(body[:source.tc_size]))
    if case == "wrong_program":
        program = replace(program, base=program.base-linked.delta)
    if case in ("plain", "tail", "declared_edit", "source_reoccupied"):
        projected, reports = verifier.project(source, linked, program, foreign, patches=patches)
        assert projected.proved_calls[off].slot == slot
        assert projected.proved_calls[off].identical_tail_entry == (case == "tail")
        assert [row["offset"] for row in reports] == [off]
    else:
        with pytest.raises(LeafProofError):
            verifier.project(source, linked, program, foreign)


def test_final_foreign_targets_include_emitted_public_private_and_region_code():
    from types import SimpleNamespace

    from scopt.link import relocate_unit
    from scopt.validate_sym.helper_rebinding import foreign_targets
    from tests.unit.test_helper_tail import _source_with_pool_call

    u, _, base, _, _ = _source_with_pool_call()
    p = relocate_unit(u, u.tb_offset + 512)
    # Four distinct newly introduced targets, absent from the capture.
    target = base + u.tc_offset + 512 + 17

    def target_load(address):
        return b"\x48\xb8" + address.to_bytes(8, "little")

    body = bytearray(p.body)
    # A reference from within its own block is local.
    body[:10] = target_load(target)
    body[10:20] = target_load(target+512)
    p = replace(p, body=bytes(body))
    variant = SimpleNamespace(src_uid=u.uid, tb_offset=u.tb_offset+1024, tc_offset=u.tc_offset+1024,
                              code=target_load(target+1)+u.code[10:])
    member_code = bytearray(u.code)
    member_code[:10] = target_load(target+2)
    member_code[u.pool_start:u.pool_start+8] = (target+3).to_bytes(8, "little")
    member = SimpleNamespace(source_uid=u.uid, effective_unit=u, tb_offset=u.tb_offset+2048, tc_offset=u.tc_offset+2048,
                             code=bytes(member_code))
    snap = SimpleNamespace(units=lambda: (u,), unit=lambda _: u,
                           header=SimpleNamespace(code_address=base, code_size=65536, tb_size=u.tc_offset-u.tb_offset))
    link = SimpleNamespace(units=(p,), effective={u.uid: u}, variants=(variant,),
                           firmware_regions=(SimpleNamespace(members=(member,)),))
    entries = foreign_targets(snap, link)
    refs = set(entries.placed)
    assert target+1 not in entries.captured
    assert {target+1, target+2, target+3, target+512} <= refs
    assert target not in refs


@pytest.mark.parametrize("failure", ["one slot", "all slots", "caller", "caller on retry"])
def test_only_publish_the_jointly_verified_remaining_slots(failure):
    from collections import Counter
    from types import SimpleNamespace

    from scopt.helper_tail import TailTarget, _prove_helper_edits
    from scopt.link import UnitLink
    from scopt.validate_sym.helper_rebinding import RejectedHelperSlots

    initial = bytes(range(32))
    placed = UnitLink("caller", 0, 0, 0, b"record", initial)
    # One word has two readers. It must be retained or reverted as a whole.
    edits = [(0, (50, 58), TailTarget("a", "new_a", 105)),
             (8, (70,), TailTarget("b", "new_b", 108)),
             (16, (76,), TailTarget("c", "new_c", 116))]
    proposals = []

    def check(unit, before, after, refs, *, patches):
        assert before is placed
        slots = [s for s, _, _ in after.rebound_helper_slots]
        proposals.append(slots)
        if failure == "caller" or (failure == "caller on retry" and len(proposals) == 2):
            raise LeafProofError("foreign entry")
        if len(proposals) == 1:
            rejected = slots if failure == "all slots" else [0]
            raise RejectedHelperSlots({slot: "unsupported callee" for slot in rejected})
        assert after.body[:8] == before.body[:8] and after.body[24:] == before.body[24:]
        return [{"offset": 70}, {"offset": 76}]

    reasons = Counter()
    candidate, accepted, reports = _prove_helper_edits(
        SimpleNamespace(check_edit=check), None, placed, edits, None, (), reasons)
    assert proposals == ([[0, 8, 16]] if failure in ("caller", "all slots") else [[0, 8, 16], [8, 16]])
    if failure == "one slot":
        assert accepted == edits[1:] and len(reports) == 2
        assert [after for _, _, after in candidate.rebound_helper_slots] == [108, 116]
        assert sum(reasons.values()) == 1
    else:
        assert candidate is placed and accepted == [] and reports == []
        assert sum(reasons.values()) == 3
