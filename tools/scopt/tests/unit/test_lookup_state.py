from dataclasses import replace
from types import SimpleNamespace

import pytest

from scopt.analysis.lookup_state import LookupStateProof, prove_lookup_state
from scopt.analysis.return_edges import THUMB_BIT
from scopt.formats.enums import Encoding, SiteKind
from scopt.formats.envlayout_v1 import EnvField, EnvLayout
from scopt.ids import TBKey
from scopt.model.unit import Bindings, HelperBinding, Site


BASE = 0x10000
HELPER = BASE + 0x1000
CS_BASE = THUMB_BIT | 0x400
LAYOUT = EnvLayout.build(
    exe_sha256="sha256:" + "ab" * 32, sizes={}, env_offset_in_cpu=100, neg_offset_in_cpustate=90,
    fields=[
        EnvField("cpu.interrupt_request", "cpu", -12, 4, 4),
        EnvField("regs", "env", 0, 64, 4, (16,)),
        EnvField("thumb", "env", 64, 1, 1, ()),
        EnvField("condexec_bits", "env", 68, 4, 4, ()),
        EnvField("v7m.control", "env", 72, 4, 4, ()),
        EnvField("hflags.flags2", "env", 80, 8, 8, ()),
    ],
)


def unit_with(prefix, *, cs_base=CS_BASE):
    prefix = bytes.fromhex(prefix) + bytes.fromhex("48 89 ef")
    off = len(prefix)
    disp = HELPER - (BASE + off + 5)
    code = prefix + b"\xe8" + disp.to_bytes(4, "little") + bytes.fromhex("ff e0")
    call = Site(off + 1, off, 4, Encoding.REL32, SiteKind.HELPER_CALL, 3, HELPER, 0, disp)
    goto = Site(off + 5, off + 5, 0, Encoding.NONE, SiteKind.GOTO_PTR, 0, 0, 0, 0)
    return SimpleNamespace(
        uid="unit", code=code, tc_offset=0, pool_start=None, key=TBKey(0x100, None, 16, cs_base, 0xff002000),
        body_end=len(code), ldst_end=len(code), sites=(call, goto), ldst=(),
        bindings=Bindings((HelperBinding(3, "lookup_tb_ptr", "qemu", "helper_lookup_tb_ptr",
                                        0, HELPER),)),
        meta_status="ok", inline_start=None, stub_start=None, native_fragments=(), splice_applied=False,
    )


def prove(unit, *, layout=LAYOUT, cpu="cortex-m4"):
    return prove_lookup_state(unit, unit.sites[0].insn_off, code_address=BASE,
                              layout=layout, cpu_model=cpu)


@pytest.mark.parametrize("cpu", ["cortex-m3", "cortex-m4"])
def test_dynamic_pc_and_multiple_internal_paths(cpu):
    # mov eax,[rbp+LR]; test eax,eax; jz +1; nop; mov [rbp+PC],eax
    unit = unit_with("8b 45 38 85 c0 74 01 90 89 45 3c")
    assert prove(unit, cpu=cpu) == LookupStateProof(16, CS_BASE)


def test_bx_keeps_live_thumb_even_if_the_other_arm_preserves_it():
    unit = unit_with("74 03 88 45 40")
    assert prove(unit) == LookupStateProof(16, 0x400, live_thumb=True)
    assert prove(unit_with("c6 45 40 01")) == LookupStateProof(16, CS_BASE)


def test_real_it_transition_does_not_reuse_entry_key():
    # mov dword [rbp+condexec_bits],0, as observed at a Thumb IT boundary.
    assert prove(unit_with("c7 45 44 00 00 00 00", cs_base=0x08800400)) is None
    assert prove(unit_with("c7 45 44 00 00 00 00")) == LookupStateProof(16, CS_BASE)


def test_proves_restored_key_bytes_across_all_native_paths():
    # add [condexec],1; test eax,eax; je join; nop; join: sub [condexec],1
    prefix = "83 45 44 01 85 c0 74 01 90 83 6d 44 01"
    assert prove(unit_with(prefix)) == LookupStateProof(16, CS_BASE)
    # One outcome now jumps over the restoring subtraction.
    assert prove(unit_with("83 45 44 01 85 c0 74 04 83 6d 44 01")) is None
    # The BX bit can stay live when the other key writes were proved.
    assert prove(unit_with(prefix + " 88 45 40")) == LookupStateProof(16, 0x400, True)


def test_compares_cached_hflags_with_raw_entry_and_requires_modeled_inputs():
    # add qword [hflags.flags2],1; sub qword [hflags.flags2],1
    assert prove(unit_with("48 83 45 50 01 48 83 6d 50 01")) == LookupStateProof(16, CS_BASE)
    # The packed cs_base contains transient bits not present in raw flags2.
    assert prove(unit_with("48 c7 45 50 00 04 80 00")) is None
    # An uninterpreted bswap result cannot justify reusing condexec.
    assert prove(unit_with("0f c8 89 45 44")) is None
    # Another thread can change interrupt_request between two loads. Their
    # difference cannot establish condexec == 0.
    assert prove(unit_with("8b 45 f4 8b 55 f4 29 d0 89 45 44")) is None


@pytest.mark.parametrize("prefix", [
    "c7 45 48 01 00 00 00",   # M-profile control register
    "c7 45 3e 01 00 00 00",   # straddles GPR and Thumb
    "89 03",                  # store through an unknown pointer
    "8b 85 00 f0 ff 7f",      # unbound address disguised as an env-relative load
    "48 89 dd",               # clobber TCG_AREG0 (rbp)
    "e8 00 00 00 00",         # unannotated plugin/helper call
    "f3 a4",                  # implicit memory operations
    "eb 01 48 89 dd",         # jump into a decoded instruction
    "eb 03",                  # enter tail directly at the helper
    "64 89 45 3c",            # FS override invalidates [rbp+disp] identification
])
@pytest.mark.parametrize("cpu", ["cortex-m3", "cortex-m4"])
def test_unknown_effect_fails_closed(prefix, cpu):
    assert prove(unit_with(prefix), cpu=cpu) is None


def test_capture_and_execution_binding_required():
    unit = unit_with("")
    assert prove(unit, layout=None) is None
    assert prove(unit, cpu="cortex-m33") is None
    unit.sites = (replace(unit.sites[0], value=HELPER + 1), unit.sites[1])
    assert prove(unit) is None
    unit = unit_with("")
    unit.ldst = (object(),)  # guest memory may take the MMIO slow path
    assert prove(unit) is None
    unit = unit_with("")
    unit.splice_applied = True
    assert prove(unit) is None


def test_producer_pool_indirect_encoding_and_corrupted_pool():
    unit = unit_with("")
    off = 3
    # The x86 TCG emitter uses the 8b spelling of mov rdi,rbp in this capture.
    body = bytes.fromhex("48 8b fd ff 15 07 00 00 00 ff e0")
    unit.body_end = unit.ldst_end = len(body)
    unit.pool_start, unit.pool_end = 16, 24
    unit.code = body.ljust(unit.pool_start, b"\0") + HELPER.to_bytes(8, "little")
    unit.pool = (SimpleNamespace(user_field_off=off + 2, slot_off=16, data0=HELPER),)
    unit.sites = (replace(unit.sites[0], enc=Encoding.POOL_INDIRECT, field_off=off + 2,
                          final_field=7), replace(unit.sites[1], field_off=9, insn_off=9))
    assert prove(unit) == LookupStateProof(16, CS_BASE)
    unit.code = unit.code[:16] + (HELPER + 8).to_bytes(8, "little")
    assert prove(unit) is None
