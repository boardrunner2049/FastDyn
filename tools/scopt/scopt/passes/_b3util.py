"""Shared helpers of the B3 passes (WP21). Not a pass module (``_`` prefix: not discovered)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from ..analysis.return_edges import continuation_guard_supported
from ..passes.base import B3Reason, Outcome, PassResult

__all__ = ["nops", "xor_zero", "mov_imm32", "mov_reg32", "REG32", "refusal_result", "FLAG_SET",
           "NO_MEM_DHO", "has_mem_operand", "factref_of_row", "certified_facts", "unsupported_guard_result"]

#: 32-bit register name -> number (x86-64 encoding)
REG32 = {"eax": 0, "ecx": 1, "edx": 2, "ebx": 3, "esp": 4, "ebp": 5, "esi": 6, "edi": 7,
         **{f"r{i}d": i for i in range(8, 16)}}
FLAG_SET = frozenset({"CF", "PF", "AF", "ZF", "SF", "OF", "DF"})
#: register-only mnemonics DHO may delete (no memory operand, no fault, no side effect)
NO_MEM_DHO = frozenset({
    "mov", "movzx", "movsx", "movsxd", "xor", "and", "or", "add", "sub", "test", "cmp",
    "inc", "dec", "neg", "not", "shl", "sal", "shr", "sar", "rol", "ror", "bswap",
    "seto", "setno", "setb", "setae", "sete", "setne", "setbe", "seta", "sets", "setns",
    "setp", "setnp", "setl", "setge", "setle", "setg",
    "cmovo", "cmovno", "cmovb", "cmovae", "cmove", "cmovne", "cmovbe", "cmova", "cmovs",
    "cmovns", "cmovp", "cmovnp", "cmovl", "cmovge", "cmovle", "cmovg",
    "andn", "imul",
})


def nops(n: int) -> bytes:
    """Fill one rewrite's existing byte range with native x86 NOPs."""
    from ..analysis.syncdead import nop_bytes

    if n < 0:
        raise ValueError(n)
    chunks, remainder = divmod(n, 9)
    return chunks * nop_bytes(9) + (nop_bytes(remainder) if remainder else b"")


def mov_reg32(src: str, dst: str, size: int) -> bytes | None:
    """A whole 32-bit register copy padded to the original footprint."""
    s, d = REG32[src], REG32[dst]
    rex = 0x40 | ((s >> 3) << 2) | (d >> 3)
    move = (bytes([rex]) if rex != 0x40 else b"") + bytes([0x89, 0xc0 | (s & 7) << 3 | (d & 7)])
    return move + nops(size - len(move)) if len(move) <= size else None


def xor_zero(reg32: str) -> bytes | None:
    r = REG32.get(reg32)
    if r is None:
        return None
    modrm = 0xC0 | ((r & 7) << 3) | (r & 7)
    if r >= 8:
        return bytes((0x45, 0x31, modrm))
    return bytes((0x31, modrm))


def mov_imm32(reg32: str, value: int) -> bytes | None:
    r = REG32.get(reg32)
    if r is None:
        return None
    imm = (value & 0xFFFFFFFF).to_bytes(4, "little")
    if r >= 8:
        return bytes((0x41, 0xB8 + (r & 7))) + imm
    return bytes((0xB8 + r,)) + imm


def has_mem_operand(ci: Any) -> bool:
    from capstone import x86 as X

    return any(o.type == X.X86_OP_MEM for o in ci.operands)


def unsupported_guard_result(bundle: Mapping[str, Any] | None) -> PassResult | None:
    """A known unsupported CPU rules out every guarded site before scanning TBs."""
    cpu = (bundle or {}).get("target", {}).get("cpu")
    if continuation_guard_supported(cpu):
        return None
    return PassResult(Outcome.SKIPPED_UNSUPPORTED, B3Reason.UNSUPPORTED_GUEST,
                      f"continuation guard for {cpu} lacks live M-profile FP-state checks",
                      stats={"no_applicable_sites": 1})


def refusal_result(refused: Counter, *, nothing: str, stats: Mapping[str, float] | None = None,
                   detail: str = "") -> PassResult:
    """The PassResult of a pass that proposed nothing: the most frequent §3.8 refusal
    (``skipped_unsupported`` / ``skipped_unknown`` per :meth:`B3Reason.outcome`; a
    ``failed`` class code keeps ``failed``), or ``no_change`` with ``nothing``."""
    st = dict(stats or {})
    st.update({f"refused:{k}": v for k, v in refused.items()})
    if not refused:
        return PassResult(Outcome.NO_CHANGE, nothing, detail, stats=st)
    code, _n = sorted(refused.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    st["no_applicable_sites"] = 1
    return PassResult(B3Reason.outcome(code), code,
                      detail or ", ".join(f"{k}={v}" for k, v in sorted(refused.items())),
                      stats=st)


def factref_of_row(row: Mapping[str, Any], f: Mapping[str, Any]) -> Any:
    from .base import FactRef

    v = f["value"]
    return FactRef(f["fact_id"], f["field"], int(v, 0) if isinstance(v, str) else int(v),
                   int(f["def_insn"]), f["source"], f["cert_hash"], row["row_hash"])


def certified_facts(row: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    if row is None:
        return []
    return [f for f in row.get("facts", ()) if f.get("cert_hash") and
            ((f.get("status") == "certified" and f.get("source") in ("patch", "guest_code"))
             or (f.get("status") == "guarded" and f.get("source") == "guard"))]
