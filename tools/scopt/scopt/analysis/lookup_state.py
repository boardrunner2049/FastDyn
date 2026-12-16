"""Certify an ARM lookup's non-PC key from its captured x86-64 public TB.

A normal TB entry establishes its ARM flags and cs_base. Inspect *every*
instruction, including the interrupt exit and both arms of internal branches.
A certified body preserves all key fields, or all except the Thumb bit.
The partial version reads that bit live at the lookup. Asynchronous interrupts
leave through the ordinary TB boundaries.
The caller must bind the layout and image to this exact capture and preserve
the original instructions when rebinding the helper.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import capstone as cs
from capstone import x86 as X

from ..decode.x86 import decode_one
from ..formats.enums import SiteKind
from ..formats.envlayout_v1 import EnvLayout, FieldRef
from ..model.unit import HelperBinding, TBUnit
from .host_calls import _crosscheck
from .hostops import reg_family
from .return_edges import CONDEXEC_SHIFT, THUMB_BIT


LOOKUP_STATE_CPUS = ("cortex-m3", "cortex-m4")


@dataclass(frozen=True, slots=True)
class LookupStateProof:
    flags: int
    cs_base: int
    live_thumb: bool = False


# Only instructions with no implicit memory effects or control transfer.
# In these encodings the first operand is the only possible memory destination.
_INTEGER = frozenset("""
    adc add and andn bswap bsf bsr bzhi clc cmp dec imul inc lea lzcnt
    mov movabs movsx movsxd movzx mul neg nop not or popcnt rcl rcr rol ror
    rorx sal sar sarx sbb shl shld shlx shr shrd shrx sub test tzcnt xor
""".split())
_CONDITIONS = frozenset("""
    a ae b be e g ge l le ne no np ns o p s
""".split())
_CONDITIONAL_INTEGER = {prefix + cond for prefix in ("cmov", "set") for cond in _CONDITIONS}
_KEY_FIELDS = frozenset({"thumb", "condexec_bits", "hflags.flags", "hflags.flags2"})
_GUEST_REGS = frozenset(f"regs[{n}]" for n in range(16)) | {"NF", "ZF", "CF", "VF"}
_SAFE_FIELDS = _GUEST_REGS | {"neg.can_do_io", "neg.icount_decr.u16.low"}
_STABLE_READS = _KEY_FIELDS | _GUEST_REGS


@lru_cache(maxsize=1)
def _decoder() -> cs.Cs:
    md = cs.Cs(cs.CS_ARCH_X86, cs.CS_MODE_64)
    md.detail = True
    return md


def _integer_effect(insn, layout: EnvLayout, cs_base: int, *, at_entry: bool
                    ) -> tuple[list[FieldRef], bool] | None:
    """Key stores needing proof and whether symbolic memory models the reads."""
    mnemonic = insn.mnemonic
    if mnemonic not in _INTEGER and mnemonic not in _CONDITIONAL_INTEGER:
        return None
    # Segment overrides or address-size truncation invalidate rbp/disp as an
    # env-relative address. REP/LOCK and other decorated forms stay generic.
    if insn.addr_size != 8 or any(p and p != 0x66 for p in insn.prefix):
        return None
    operands = insn.operands
    key_stores = []
    stable_reads = True
    # A one-operand MUL/IMUL reads its explicit operand and writes RDX:RAX.
    writes_first = mnemonic not in ("cmp", "test", "mul") and not (
        mnemonic == "imul" and len(operands) == 1)
    for idx, op in enumerate(operands):
        writes = (idx == 0 and writes_first) or op.access & cs.CS_AC_WRITE
        if op.type == X.X86_OP_REG:
            family = reg_family(insn.reg_name(op.reg))
            if family is None:
                return None
            if writes and family[0] in ("rbp", "rsp"):
                return None
        elif op.type == X.X86_OP_MEM:
            if mnemonic in ("lea", "nop"):
                continue
            if op.mem.base != X.X86_REG_RBP or op.mem.index or op.mem.segment:
                return None
            field = layout.classify(op.mem.disp, op.size)
            if field is None:
                return None
            # Other threads may change CPUState fields during the TB. A single
            # entry icount sample is an unconstrained input. Re-reading it (or
            # another asynchronous field) cannot reuse symbolic entry bytes.
            store_only = idx == 0 and (mnemonic == "mov" or mnemonic.startswith("set"))
            icount_entry = at_entry and mnemonic == "mov" and field.name == "neg.icount_decr.u32"
            if not store_only and field.name not in _STABLE_READS and not icount_entry:
                stable_reads = False
            if writes:
                if field.name in _SAFE_FIELDS:
                    continue
                # A repeated synchronization of exactly the entry value is safe.
                if (field.exact and mnemonic == "mov" and len(operands) == 2
                        and operands[1].type == X.X86_OP_IMM):
                    value = operands[1].imm
                    if field.name == "thumb" and value == int(bool(cs_base & THUMB_BIT)):
                        continue
                    if field.name == "condexec_bits" and value == (cs_base >> CONDEXEC_SHIFT & 0xff):
                        continue
                if field.exact and field.name in _KEY_FIELDS:
                    key_stores.append(field)
                    continue
                return None
        elif op.type != X.X86_OP_IMM:
            return None
    return key_stores, stable_reads


def lookup_environments(unit: TBUnit, base: int, helper: HelperBinding, call_off: int, layout: EnvLayout):
    """Pre-call environment on every reaching path, empty on incomplete exploration."""
    from ..validate_sym.paths import explore
    from ..validate_sym.program import HelperRef, Program

    exits = {s.kind: s.value for s in unit.sites if s.kind in
             (SiteKind.EXIT_TB_RET_JMP, SiteKind.EXIT_TB_EPI_JMP)}
    program = Program(
        uid=unit.uid, code=unit.code, base=base, struct_base=base, own_end=base + len(unit.code),
        insn0_start=0, pool_start=unit.pool_start, exec_end=unit.body_end,
        helpers={helper.func: HelperRef(helper.id, helper.name, helper.flags)},
        tb_ret=exits.get(SiteKind.EXIT_TB_RET_JMP), epilogue=exits.get(SiteKind.EXIT_TB_EPI_JMP))
    ex = explore(program, layout=layout, allow_uninterpreted=False)
    if not ex.complete:
        return []
    return [(st.cond, ev.env) for st in ex.paths for ev in st.events
            if ev.kind == "call" and ev.cls == "lookup" and ev.pc == call_off]


def _restored_key_fields(unit: TBUnit, base: int, helper: HelperBinding, call_off: int,
                         layout: EnvLayout, stores: dict[str, FieldRef]) -> set[str]:
    """Intersect whole-field preservation proofs at every path reaching the lookup.

    Other key inputs cannot be written by the admitted instructions. In
    particular, cached hflags must equal their *raw entry bytes*. The lookup
    composes other bits into the TB key, which is not a raw hflags value.
    """
    from hostsym.solver import equivalent

    from ..validate_sym.state import ByteMem

    paths = lookup_environments(unit, base, helper, call_off, layout)
    restored = set(stores)
    entry = ByteMem("env")
    decoded_key = {"thumb": int(bool(unit.key.cs_base & THUMB_BIT)),
                   "condexec_bits": unit.key.cs_base >> CONDEXEC_SHIFT & 0xff}
    for cond, env in paths:
        for name in tuple(restored):
            field = stores[name]
            old = entry.read(field.off, field.size)
            new = env.read(field.off, field.size)
            if new == old or equivalent(new, old, field.size, cond) is True:
                continue
            # Re-synchronizing a decoded uncached key component also works
            # when its raw entry representation was left unconstrained.
            expected = decoded_key.get(name)
            if expected is None or equivalent(new, expected, field.size, cond) is not True:
                restored.remove(name)
    return restored if paths else set()


def prove_lookup_state(unit: TBUnit, call_off: int, *, code_address: int,
                       layout: EnvLayout | None, cpu_model: str | None) -> LookupStateProof | None:
    """Return proven exit fields for this native call. Dynamic PC and cflags stay live."""
    if (cpu_model not in LOOKUP_STATE_CPUS or layout is None or unit.meta_status != "ok"
            or not unit.key.cs_base & THUMB_BIT or unit.splice_applied or unit.native_fragments
            or unit.inline_start is not None or unit.stub_start is not None or unit.ldst
            or not (0 <= call_off < unit.body_end == unit.ldst_end <= len(unit.code))):
        return None
    # A helper or MMIO callback can change privileged CPU state without a store
    # in the caller. A call count of zero in the training profile is immaterial.
    calls = [s for s in unit.sites if s.kind in (SiteKind.HELPER_CALL, SiteKind.LDST_HELPER_CALL)]
    if len(calls) != 1 or calls[0].kind != SiteKind.HELPER_CALL or calls[0].insn_off != call_off:
        return None
    site = calls[0]
    bindings = [h for h in unit.bindings.helpers if h.id == site.aux]
    if (len(bindings) != 1 or bindings[0].name != "lookup_tb_ptr"
            or bindings[0].symbol != "helper_lookup_tb_ptr" or bindings[0].func != site.value):
        return None
    base = code_address + unit.tc_offset
    decoded = decode_one(unit.code[call_off:call_off + 15], base + call_off)
    if not decoded or not decoded.is_call or not _crosscheck(unit, site, base, decoded)[0]:
        return None
    goto_off = call_off + decoded.size
    if (call_off < 3 or unit.code[call_off - 3:call_off] not in (b"\x48\x89\xef", b"\x48\x8b\xfd")
            or unit.code[goto_off:goto_off + 2] != b"\xff\xe0"
            or not any(s.insn_off == goto_off and s.kind == SiteKind.GOTO_PTR for s in unit.sites)):
        return None
    insns = tuple(_decoder().disasm(unit.code[:unit.body_end], base))
    starts = {insn.address - base for insn in insns}
    if (not insns or insns[-1].address + insns[-1].size != base + unit.body_end
            or not {call_off - 3, call_off, goto_off}.issubset(starts)):
        return None
    # Out-of-unit direct jumps are allowed only at captured dispatcher exits.
    exit_jumps = {s.insn_off for s in unit.sites
                  if s.kind in (SiteKind.EXIT_TB_RET_JMP, SiteKind.EXIT_TB_EPI_JMP)}
    stores = {}
    stable_reads = True
    for insn in insns:
        off = insn.address - base
        if off in (call_off, goto_off):
            continue
        if insn.mnemonic == "jmp" or (insn.mnemonic.startswith("j")
                                      and insn.mnemonic[1:] in _CONDITIONS):
            ops = insn.operands
            if len(ops) != 1 or ops[0].type != X.X86_OP_IMM:
                return None
            target = ops[0].imm - base
            if target in (call_off, goto_off):
                return None
            if target in starts or (insn.mnemonic == "jmp" and off in exit_jumps
                                    and not 0 <= target < len(unit.code)):
                continue
            return None
        effect = _integer_effect(insn, layout, unit.key.cs_base, at_entry=off == 0)
        if effect is None:
            return None
        fields, stable = effect
        stable_reads &= stable
        stores.update((f.name, f) for f in fields)
    unproved = set(stores)
    if stores and stable_reads:
        unproved -= _restored_key_fields(unit, base, bindings[0], call_off, layout, stores)
    if unproved - {"thumb"}:
        return None
    live_thumb = "thumb" in unproved
    cs_base = unit.key.cs_base & ~THUMB_BIT if live_thumb else unit.key.cs_base
    return LookupStateProof(unit.key.flags, cs_base, live_thumb)
