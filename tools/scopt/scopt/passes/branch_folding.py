"""``branch-folding@1``: fold hconst-decided conditional jumps in a variant (design §3.5). WP21.

Region scope. For every reachable ``jcc`` in an ``insn`` block (never the
prefix entry check, never an LDST fast-path ``jne``) whose condition
``hconst@1`` decides under the variant's facts:

* taken -> ``jmp`` to the same target, same length (template ``bf_jcc_to_jmp``:
  ``7x rel8`` -> ``eb rel8``; ``0f 8x rel32`` -> ``e9 rel32+1`` + ``nop``);
* not taken -> nops of the same length (``bf_jcc_to_nop``).

The pass also threads direct taken edges through chains of local unconditional
jumps and NOPs in the current private body. This includes chains exposed by
dead-host-op elimination on a preceding fixed-point round.

The compare/test feeding the jump is left to DHO (disjoint effects). A
variant where no branch is decided gets ``fact_unused`` (§3.8; T-B3-41's
"BF no decided branch"). Profitability: decided branches × C' entries > 0.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, ClassVar

from ..analysis.hconst import jcc_condition
from ..analysis.hostops import OpKind
from ..analysis.profitability import simplification_saving
from .base import Outcome, PassDescriptor, PassResult, Patch
from ._b3util import nops, refusal_result
from .constant_propagation import region_descriptor

__all__ = ["BranchFolding", "PASSES", "fold_jcc"]


def fold_jcc(old: bytes, taken: bool) -> tuple[bytes, str] | None:
    """Same-length replacement of a ``jcc`` (rel8 or rel32) decided ``taken``."""
    if len(old) == 2 and 0x70 <= old[0] <= 0x7F:
        return (b"\xeb" + old[1:2], "bf_jcc_to_jmp") if taken else (nops(2), "bf_jcc_to_nop")
    if len(old) == 6 and old[0] == 0x0F and 0x80 <= old[1] <= 0x8F:
        if not taken:
            return nops(6), "bf_jcc_to_nop"
        rel = int.from_bytes(old[2:6], "little", signed=True) + 1
        if not -(1 << 31) <= rel < (1 << 31):
            return None
        return b"\xe9" + rel.to_bytes(4, "little", signed=True) + b"\x90", "bf_jcc_to_jmp"
    return None


def fold_conditional_value(raw: bytes, taken: bool) -> bytes | None:
    """Specialize register SETcc or CMOVcc, preserving flags and upper lanes."""
    rex = raw[:1] if raw and 0x40 <= raw[0] <= 0x4f else b""
    body = raw[len(rex):]
    if len(body) != 3 or body[0] != 0x0f or body[2] < 0xc0:
        return None
    opcode, modrm = body[1:]
    if 0x90 <= opcode <= 0x9f:
        # Keep REX, including an otherwise empty prefix selecting SPL over AH.
        return rex + bytes((0xc6, 0xc0 | (modrm & 7), int(taken)))
    if not 0x40 <= opcode <= 0x4f:
        return None
    if taken:
        move = rex + bytes((0x8b, modrm))
    elif rex and rex[0] & 8:
        return nops(len(raw))
    else:
        # A false 32-bit CMOV still clears the upper half of its destination.
        low = (modrm >> 3) & 7
        prefix = b"\x45" if rex and rex[0] & 4 else b""
        move = prefix + bytes((0x8b, 0xc0 | (low << 3) | low))
    return move + nops(len(raw) - len(move))


def _local_branch(code, op):
    """Match the captured label against the current native displacement."""
    raw = code[op.off:op.end]
    if op.kind == OpKind.JMP and op.sites == ("LABEL_JMP",):
        if len(raw) == 2 and raw[0] == 0xeb:
            width = 1
        elif len(raw) == 5 and raw[0] == 0xe9:
            width = 4
        else:
            return None
    elif op.kind == OpKind.JCC and op.sites == ("LABEL_JCC",):
        if len(raw) == 2 and 0x70 <= raw[0] <= 0x7f:
            width = 1
        elif len(raw) == 6 and raw[0] == 0x0f and 0x80 <= raw[1] <= 0x8f:
            width = 4
        else:
            return None
    else:
        return None
    if op.end + int.from_bytes(raw[-width:], "little", signed=True) != op.target:
        return None
    return width


def thread_jumps(vv, host, reachable, excluded, limit):
    """Shorten taken edges through local jumps and padding in the private body."""
    if limit <= 0 or not any(op.kind == OpKind.JMP and op.target is not None for op in host.ops):
        return []
    protected = {m.host_off for m in vv.src.opmarks} | {r.host_return_offset for r in vv.src.recovery}
    for f in vv.src.reloc.fixups:
        protected.update(range(f.field_off, f.field_off + f.width))
    body = {op.off: op for op in host.ops if op.block == "insn" and op.insn is not None
            and op.log is None and op.ldst is None and op.exit is None}
    transitions = {}
    branches = {}
    for off, op in body.items():
        if any(b in protected for b in range(off, op.end)):
            continue
        if op.kind == OpKind.NOP and not op.sites:
            transitions[off] = (op.end, 0)
        elif op.kind in (OpKind.JMP, OpKind.JCC):
            width = _local_branch(vv.code, op)
            if width is not None:
                branches[off] = width
                if op.kind == OpKind.JMP:
                    transitions[off] = (op.target, 1)

    # Cache complete paths. Cycles and transfers outside the ordinary body
    # have no admissible landing, even when a prefix of the walk is acyclic.
    landings = {}

    def resolve(off):
        path = {}
        while off in transitions and off not in path and off not in landings:
            following, count = transitions[off]
            path[off] = count
            off = following
        dest, jumps = landings.get(off, (off if off in body and off not in path else None, 0))
        for start, count in reversed(path.items()):
            jumps += count
            landings[start] = (dest, jumps)
        return dest, jumps

    out = []
    for i in sorted(reachable):
        op = host.ops[i]
        width = branches.get(op.off)
        if width is None or op.off in excluded:
            continue
        target, jumps = resolve(op.target)
        if target is None or not jumps or target == op.off:
            continue
        delta = target - op.end
        if not -(1 << (8 * width - 1)) <= delta < (1 << (8 * width - 1)):
            continue
        old = vv.code[op.off:op.end]
        new = old[:-width] + delta.to_bytes(width, "little", signed=True)
        out.append(Patch(vv.variant_id, op.off, old, new, "bf_thread_jump",
                         f"bypass {jumps} local jumps to +{target:#x}"))
        if len(out) == limit:
            break
    return out


class BranchFolding:
    descriptor: ClassVar[PassDescriptor] = region_descriptor(
        "branch-folding", (("hconst", 1), ("hostops", 1), ("hcfg", 1)))

    def run(self, vv: Any, ctx: Any, edits: Any) -> PassResult:
        from ..analysis.api import ScopeRef

        for a in ("hostops", "hcfg", "hconst"):
            ctx.analysis(a, ScopeRef("unit", vv.src.uid))
        h, g, lv, hc = vv.analyses()
        if not hc.ok:
            return PassResult(Outcome.SKIPPED_UNKNOWN, "validation_inconclusive",
                              f"variant analyses not available: {hc.reasons}")
        refused: Counter[str] = Counter()
        refusal_sites = {}
        out = []
        for i, taken in sorted(hc.decided.items()):
            o = h.ops[i]
            if o.log is not None:
                continue  # never the coverage LOG_REG spin (hconst never decides it; close-out)
            old = bytes(vv.code[o.off:o.end])
            f = fold_jcc(old, taken)
            if f is None:
                refused["no_same_length_encoding"] += 1
                if ctx.params.get("record_encoding_sites"):
                    pred, slot = vv.plan.pred
                    refusal_sites[f"encoding_site|{pred}|{slot}|{vv.src.uid}|{o.off}|{old.hex()}"] = 1
                continue
            new, tmpl = f
            out.append(Patch(vv.variant_id, o.off, old, new, tmpl,
                             f"{'taken' if taken else 'not taken'} under "
                             + ", ".join(f"{k}={v:#x}" for k, v in sorted(vv.facts.items()))))
        cap = int(ctx.params.get("max_patches", 64))
        out = out[:cap]
        folded = len(out)
        selections = 0
        for i in sorted(hc.reachable):
            if len(out) >= cap:
                break
            op = h.ops[i]
            if (op.block != "insn" or op.log is not None or op.sites or op.ldst is not None
                    or not op.text.startswith(("set", "cmov"))):
                continue
            condition = jcc_condition(op.text.split()[0], hc.flags_at(i))
            if condition is None:
                continue
            old = bytes(vv.code[op.off:op.end])
            new = fold_conditional_value(old, condition)
            if new is not None:
                out.append(Patch(vv.variant_id, op.off, old, new, "bf_conditional_value",
                                 f"{op.text} has known condition {condition}"))
                selections += 1
        threaded = thread_jumps(vv, h, hc.reachable, {p.host_off for p in out}, cap - len(out))
        out.extend(threaded)
        if out:
            _s, ok = simplification_saving(len(out), vv.weight)
            if not ok:
                refused["not_profitable"] += 1
                out = []
        elif not refused:
            refused["fact_unused"] += 1  # no decided branch
        deps = tuple(f"fact:{f.fact_id}" for f in vv.factrefs) + (f"variant:{vv.variant_id}",)
        for p in out:
            edits.pure_rewrite(p, dependency_additions=deps)
        stats = {"decided_branches": folded, "threaded_jumps": len(threaded), "conditional_values": selections, "removed_work": len(out) * vv.weight}
        stats.update(refusal_sites)
        if out:
            return PassResult(Outcome.CANDIDATE, "", f"{folded} branches folded, {selections} conditional values folded, {len(threaded)} jumps threaded",
                              affected=(vv.src.uid,), stats=stats)
        return refusal_result(refused, nothing="no_decided_branch", stats=stats,
                              detail="no decided branch" if refused.get("fact_unused") else "")


PASSES = (BranchFolding,)
