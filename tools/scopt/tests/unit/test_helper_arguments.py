"""Call-site facts for the native selected-root compiler."""

from dataclasses import replace

import pytest

from scopt.analysis.helper_arguments import caller_argument_facts, caller_argument_sources
from scopt.formats.enums import Encoding, SiteKind
from scopt.model.unit import AnchoredPointer, Fixup, Insn, Site
from tests.unit.test_native_udiv import _fixture


@pytest.mark.parametrize("setup,target,extra,expected", [
    ("be07000000", 100, "", True),             # mov esi,7
    ("be0700000049b8ffffffffffffffff", 100, "", True),  # also movabs r8,-1
    ("ba11000000", 100, "", True),             # mov edx,17 materializes the 64-bit binding
    ("41b8ffffffff", 100, "", False),          # zero-extension would lose the high half
    ("41baffffffff", 100, "", False),          # R10 is outside the argument registers
    ("be07000000", 104, "", False),            # different implementation
    ("be07000000", 100, "90", False),          # unrecognized trailing code
    ("be08000000", 100, "", False),            # different immediate
    ("bf07000000", 100, "", False),            # different ABI argument
    ("be070000008907", 100, "", False),        # store through RDI
    ("be0700000083c201", 100, "", False),      # arithmetic work
])
def test_specialization_that_only_reloads_tail_arguments(setup, target, extra, expected):
    from scopt.decode.symbols import ElfImage, ElfSegment, ElfSymbol
    from scopt.helper_spec.offline import _only_reloads_tail_arguments
    from scopt.helper_tail import ENDBR64

    def wrapper(start, prefix, dest):
        return prefix + b"\xe9" + (dest - start - len(prefix) - 5).to_bytes(4, "little", signed=True)

    original = wrapper(0, ENDBR64, 100)
    clone = wrapper(32, ENDBR64 + bytes.fromhex(setup), target) + bytes.fromhex(extra)
    data = original.ljust(32, b"\0") + clone
    funcs = (ElfSymbol(0, len(original), "original", "STT_FUNC"),
             ElfSymbol(32, len(clone), "candidate", "STT_FUNC"))
    image = ElfImage("qemu", (ElfSegment(0, len(data), 0, len(data), 5),), funcs, True)
    assert _only_reloads_tail_arguments(image, data, "original", "candidate",
                                        [(1, 32, 7), (2, 64, 17), (4, 64, (1 << 64) - 1)]) == expected


@pytest.mark.parametrize("exact,landing", [(False, True), (False, False), (True, True)])
def test_catalog_ranks_useful_clone_before_forwarding_and_honors_exact_sites(monkeypatch, exact, landing):
    import json
    from types import SimpleNamespace
    from scopt.decode.symbols import ElfImage, ElfSegment, ElfSymbol, Maps
    from scopt.helper_spec import offline
    from scopt.helper_tail import ENDBR64

    helper = "helper_op"
    real = "scopt_spec_helper_op_a1_i32_7"
    reload = real + "_a2_i32_1"
    rows = [{"helper": helper, "symbol": real, "constants": {"1": 7}},
            {"helper": helper, "symbol": reload, "constants": {"1": 7, "2": 1}}]
    catalog = {"version": 1, "variants": rows}
    if exact:
        catalog["selected_sites"] = []
    section = SimpleNamespace(data=lambda: json.dumps(catalog).encode())
    elf = SimpleNamespace(get_section_by_name=lambda _: section, iter_segments=lambda **kw: ())
    monkeypatch.setattr(offline, "ELFFile", lambda stream: elf)
    functions = [(0x1020, helper, ENDBR64 + b"\xeb\x5a"), (0x1040, real, b"\x31\xc0\xc3"),
                 (0x1060, reload, bytes.fromhex("be07000000eb19")),
                 (0x1080, "shared", (ENDBR64 if landing else b"") + b"\xc3")]
    binary = bytearray(4096)
    for va, _, body in functions:
        binary[va-4096:va-4096+len(body)] = body
    syms = tuple(ElfSymbol(va, len(body), name, "STT_FUNC") for va, name, body in functions)
    image = ElfImage("/qemu", (ElfSegment(4096, 4096, 0, 4096, 5),), syms, True)
    maps = Maps.parse("1000-2000 r-xp 00000000 00:00 0 /qemu\n")
    capture = image, binary, "/qemu", {("op", 0x1020): (0, 0x1020)}, [maps]
    monkeypatch.setattr(offline, "captured_helper_elf", lambda *args: capture)
    selected = offline.prepare_offline_helpers(SimpleNamespace(units=lambda: ()), "/qemu")
    names = [target.destination for _, target in selected.variants[helper]]
    assert names == ([reload, real] if exact else [real, "shared"] if landing else [real])


def _caller(setup, tail="", *, fixups=()):
    unit, _, base = _fixture(slot=128)
    prefix = bytes.fromhex(setup)
    call = bytes.fromhex("ff1500000000")
    body = prefix + call + bytes.fromhex(tail)
    off = len(prefix)
    guest = Insn(0, unit.insns[0].words, 0, len(body))
    site = replace(unit.sites[0], insn_off=off, field_off=off + 2)
    return replace(unit, code=body, sites=(site,), tc_size=len(body), body_end=len(body),
                   ldst_end=len(body), pool_start=None, insns=(guest,), recovery=(), opmarks=(),
                   reloc=replace(unit.reloc, fixups=fixups)), off, base


@pytest.mark.parametrize("setup,expected", [
    ("befeffffff 4889f2", (("rdx", 0xfffffffe), ("rsi", 0xfffffffe))),
    ("48c7c6ffffffff 89f2", (("rdx", 0xffffffff), ("rsi", 0xffffffffffffffff))),
    ("4531c0 4889ef", (("r8", 0),)),
    ("be20000000 66be3300", ()),
    ("be20000000 8b7500", ()),
    ("be20000000 e800000000", ()),
    ("be20000000 89d6", ()),
    ("be20000000 89d7", (("rsi", 32),)),
    ("be20000000 897500", (("rsi", 32),)),
    ("be20000000 01ce", ()),
    ("be20000000 31d2 80f601", (("rsi", 32),)),
    # The taken edge can bypass MOV ESI. The definition of EDX is common.
    ("7405 be20000000 ba05000000", (("rdx", 5),)),
    ("be20000000 ba05000000", (("rdx", 5), ("rsi", 32))),
])
def test_constant_argument_setup(setup, expected):
    assert caller_argument_facts(*_caller(setup)) == expected


def test_later_branches_and_indirect_entries_are_accounted_for():
    assert caller_argument_facts(*_caller("be20000000", "ebf8")) == ()
    assert caller_argument_facts(*_caller("be20000000", "ffe0")) == ()
    assert caller_argument_facts(*_caller("be20000000", "ffd0")) == ()
    assert caller_argument_facts(*_caller("eb01 be20000000")) == ()
    unit, off, base = _caller("be20000000")
    guest = replace(unit.insns[0], host_start=off)
    assert caller_argument_facts(replace(unit, insns=(guest,)), off, base) == ()


def test_relocated_immediate_and_address_taken_entry_are_not_argument_facts():
    fx = Fixup(2, 2, "abs_plus_delta", int(SiteKind.MOVI_CONST), "arena.abs", None)
    assert caller_argument_facts(*_caller("be20000000", fixups=(fx,))) == ()
    unit, off, base = _caller("be20000000")
    site = Site(1, 0, 4, Encoding.IMM32_ZX, SiteKind.MOVI_CONST, 0, 32, 0, 32)
    assert caller_argument_facts(replace(unit, sites=(*unit.sites, site)), off, base) == ()
    fx = replace(fx, field_off=off + 1, target_abs=base + unit.tc_offset + off)
    assert caller_argument_facts(replace(unit, reloc=replace(unit.reloc, fixups=(fx,))), off, base) == ()


def test_classified_dispatch_exits_do_not_invalidate_a_setup():
    unit, off, base = _caller("41b909000000", "ffe0")
    dispatch = Site(off + 6, off + 6, 0, Encoding.NONE, SiteKind.GOTO_PTR, 0, 0, 0, 0)
    assert caller_argument_facts(replace(unit, sites=(*unit.sites, dispatch)), off, base) == (("r9", 9),)


def test_trusted_alternate_entry_and_false_const_after_guest_boundary():
    unit, off, base = _caller("90" * 10 + "be20000000 ba05000000")
    # The trusted copy can enter at +15, bypassing the ESI definition.
    assert caller_argument_facts(unit, off, base) == (("rdx", 5),)
    late = replace(unit.insns[0], host_start=off)
    assert caller_argument_facts(replace(unit, insns=(*unit.insns, late)), off, base) == ()


def test_address_taken_inside_instruction_refuses_entire_setup():
    unit, off, base = _caller("be20000000 ba05000000")
    target = base + unit.tc_offset + 1
    fx = Fixup(0, 4, "abs_plus_delta", int(SiteKind.MOVI_CONST), "arena.abs", target)
    assert caller_argument_facts(replace(unit, reloc=replace(unit.reloc, fixups=(fx,))), off, base) == ()


@pytest.mark.parametrize("index", [1, -1, 2])
def test_pointer_binding_is_a_site_index(index):
    unit, off, base = _caller("bf07000000 be20000000")
    site = Site(6, 5, 4, Encoding.IMM32_ZX, SiteKind.MOVI_CONST, 0, 32, 0, 32)
    bindings = replace(unit.bindings, unchecked_host_pointers=(AnchoredPointer("heap", "captured", index),))
    unit = replace(unit, sites=(*unit.sites, site), bindings=bindings)
    assert caller_argument_facts(unit, off, base) == ((("rdi", 7),) if index == 1 else ())


@pytest.mark.parametrize("entry", ["ordinary", "guest_boundary", "moved_address_taken"])
def test_offline_binding_rechecks_the_selected_argument(monkeypatch, entry):
    from collections import Counter
    from types import SimpleNamespace

    from scopt.helper_spec import offline
    from scopt.helper_tail import TailTarget

    unit, off, base = _caller("be20000000 be20000000")
    if entry == "guest_boundary":
        unit = replace(unit, insns=(*unit.insns, replace(unit.insns[0], host_start=off)))
    captured = unit
    if entry == "moved_address_taken":
        # The second definition is valid from the independently address-taken
        # entry. After placement and its deletion only the older definition remains.
        target = base + unit.tc_offset + 5
        site = Site(off + 8, off + 6, 8, Encoding.IMM64, SiteKind.MOVI_CONST,
                    0, target, 0, target & 0xffffffff)
        unit, _, _ = _caller("be20000000 be20000000", "48b8" + target.to_bytes(8, "little").hex())
        captured = replace(unit, sites=(*unit.sites, site))
        moved_code = captured.code[:5] + b"\x90" * 5 + captured.code[10:-8] + (target + 512).to_bytes(8, "little")
        unit = replace(captured, tc_offset=captured.tc_offset + 512, code=moved_code)
        assert caller_argument_facts(captured, off, base) == (("rsi", 32),)
        assert caller_argument_facts(unit, off, base) == ()
    helper = unit.bindings.helpers[0].symbol
    target = TailTarget(helper, "candidate", 0x1000)
    bindings = offline.OfflineHelpers(SimpleNamespace(header=SimpleNamespace(code_address=base), unit=lambda uid: captured),
                                     "qemu", {}, None, {helper: [([(1, 32, 32)], target)]}, None, Counter())
    # Model a selector that proposed the same constant for both entry shapes.
    row = {"call_off": off, "helper": helper, "tcg_typemask": (6 << 3) | (2 << 6),
           "constants": {"1": 32}, "reason": None}
    monkeypatch.setattr(offline, "unit_sites", lambda *args, **kwargs: [row])
    monkeypatch.setattr(offline, "rebind_helper_slots", lambda link, b, choose: choose(unit))
    assert offline.specialize_helper_calls(None, bindings) == ({off: target} if entry == "ordinary" else {})


def test_caller_establishes_the_full_env_pointer_after_every_entry():
    assert caller_argument_sources(*_caller("4889ef")) == (("rdi", "env"),)
    assert caller_argument_sources(*_caller("89ef")) == ()
    assert caller_argument_sources(*_caller("4889ef 89fe")) == (("rdi", "env"),)
    assert caller_argument_sources(*_caller("4889ef 4889fe")) == (("rdi", "env"), ("rsi", "env"))
    assert caller_argument_sources(*_caller("4889c5 4889ef")) == ()
    assert caller_argument_sources(*_caller("7403 4889ef")) == ()


def test_relocated_caller_keeps_capture_relative_entry_points():
    unit, call, base = _caller("be07000000 bf09000000")
    assert caller_argument_sources(unit, call, base, extra_entries={call-5}) == (("rdi", 9),)
    assert caller_argument_sources(unit, call, base, extra_entries={call-4}) == ()
