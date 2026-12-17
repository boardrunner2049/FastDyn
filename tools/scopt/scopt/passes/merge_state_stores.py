"""Combine consecutive full-word immediate writes to adjacent CPU-state fields."""
from __future__ import annotations

from ..analysis.api import ScopeRef
from ..analysis.hostops import OpKind
from ..analysis.obs_contract import D1_FIELDS
from ..analysis.pc_update import recorded_targets
from ..analysis.syncdead import b4_pair_anchors
from ._b3util import nops
from .base import Budgets, EditKind, Outcome, PassDescriptor, PassResult, Patch


def _immediate_word(code, op):
    if (op.kind != OpKind.ENV_STORE_IMM or len(op.env) != 1 or op.store_field not in D1_FIELDS
            or op.block != "insn" or op.insn is None or op.log is not None or op.sites):
        return None
    access, = op.env
    if not access.exact or access.width != 4 or access.rw != "w" or access.region != "env":
        return None
    raw = code[op.off:op.end]
    if not ((len(raw) == 7 and raw[:2] == b"\xc7\x45") or
            (len(raw) == 10 and raw[:2] == b"\xc7\x85")):
        return None
    if int.from_bytes(raw[2:-4], "little", signed=True) != access.disp:
        return None
    return access.disp, raw


def merged_pair(code, first, second):
    """Encode MOV r/m64, imm32 when sign extension produces both original words."""
    if first.end != second.off or first.insn != second.insn:
        return None
    a = _immediate_word(code, first)
    b = _immediate_word(code, second)
    if a is None or b is None:
        return None
    (low, word), (high, upper) = sorted((a, b))
    sign_extension = b"\xff" * 4 if word[-1] & 0x80 else bytes(4)
    if low % 8 or high != low + 4 or upper[-4:] != sign_extension:
        return None
    wide = b"\x48" + word
    return wide + nops(second.end - first.off - len(wide))


def store_pairs(unit, host, graph, code_address, targets):
    if not (host.ok and graph.ok and unit.reloc.relocatable and unit.meta_status == "ok"):
        return
    base = code_address + unit.tc_offset
    anchors = None
    end = -1
    for i, (first, second) in enumerate(zip(host.ops, host.ops[1:])):
        if first.off < end:
            continue
        new = merged_pair(unit.code, first, second)
        if (new is None or graph.successors(i, atomic=False) != (i + 1,)
                or graph.predecessors(i + 1, atomic=False) != (i,)):
            continue
        if anchors is None:
            anchors = b4_pair_anchors(unit, code_address)
        if (any(base + off in targets for off in range(first.off + 1, second.end))
                or any(first.off < anchor < second.end for anchor in anchors)
                or any(first.off < f.field_off + f.width and f.field_off < second.end for f in unit.reloc.fixups)
                or not any(insn.host_start <= first.off and second.end <= insn.host_end for insn in unit.insns)):
            continue
        yield Patch(unit.uid, first.off, unit.code[first.off:second.end], new,
                    "merge_state_words", "adjacent full-word constants fit one aligned sign-extended store")
        end = second.end


class MergeStateStores:
    descriptor = PassDescriptor(
        name="merge-state-stores", version=1, requires=(("hostops", 1), ("hcfg", 1)),
        capabilities=frozenset({EditKind.PURE_REWRITE}), budgets=Budgets(max_wall_s=120),
        preserves=frozenset({"exit-facts", "profile.counts"}), invalidates=frozenset({"code"}))

    def run(self, snap, ctx, edits):
        count = 0
        affected = []
        state = getattr(snap, "b3", None)
        targets = recorded_targets(snap)
        for uid in snap.unit_ids():
            ctx.budget()
            unit = snap.unit(uid)
            # Derive the pair and all possible interior entries from the same code.
            if state and state.unit_code.get(uid, unit.code) != unit.code:
                continue
            scope = ScopeRef("unit", uid)
            host = ctx.analysis("hostops", scope).value
            graph = ctx.analysis("hcfg", scope).value
            patches = list(store_pairs(unit, host, graph, snap.header.code_address, targets))
            if patches:
                affected.append(uid)
            for patch in patches:
                edits.pure_rewrite(patch)
                count += 1
        return PassResult(Outcome.CANDIDATE if count else Outcome.NO_CHANGE,
                          "" if count else "no_mergeable_store_pair", affected=tuple(affected), stats={"merged_pairs": count})


PASSES = (MergeStateStores,)
