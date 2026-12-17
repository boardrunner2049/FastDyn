"""Select a non-destructive x86-64 rotate for a truncated soft-MMU index."""
from ..analysis.syncdead import b4_pair_anchors
from ..canon import hexaddr
from ..formats.enums import OpMarkKind
from .base import Budgets, EditKind, Outcome, PassDescriptor, PassResult, Patch


# QEMU host/include/i386/host/cpuinfo.h
CPUINFO_BMI2 = 1 << 6
TEMPLATE = "tlb_index_rorx"


def target_has_bmi2(snapshot, layout):
    run = snapshot.run_info
    runtime = snapshot.runtime or {}
    return bool(run and layout and runtime.get("qemu_sha256") == layout.exe_sha256
                and run.cpuinfo & CPUINFO_BMI2 and runtime.get("cpuinfo") == hexaddr(run.cpuinfo))


def index_bytes(code, offset, mask_offset):
    """Match MOV rdi,src64 / SHR rdi,k / AND edi,[rbp+mask]. Keep the AND intact."""
    copy = code[offset:offset + 3]
    if len(copy) != 3:
        return None
    rex, opcode, modrm = copy
    if opcode == 0x89 and rex in (0x48, 0x4c) and modrm & 0xc7 == 0xc7:
        src = ((modrm >> 3) & 7) + (8 if rex == 0x4c else 0)
    elif opcode == 0x8b and rex in (0x48, 0x49) and modrm & 0xf8 == 0xf8:
        src = (modrm & 7) + (8 if rex == 0x49 else 0)
    else:
        return None
    if code[offset + 3:offset + 6] != b"\x48\xc1\xef":
        return None
    shift = code[offset + 6:offset + 7]
    if not shift or not 1 <= shift[0] <= 32:
        return None
    mask = code[offset + 7:offset + 13]
    if len(mask) != 6 or mask[:2] != b"\x23\xbd" or int.from_bytes(mask[2:], "little", signed=True) != mask_offset:
        return None
    # A register-only instruction ignores address-size override. One seven-byte
    # instruction preserves the next IP without executing a padding NOP.
    return bytes((0x67, 0xc4, 0xc3 if src >= 8 else 0xe3, 0xfb, 0xf0, 0xf8 | (src & 7), shift[0]))


def index_folds(unit, snapshot, layout, targets):
    if (not target_has_bmi2(snapshot, layout) or unit.meta_status != "ok" or not unit.reloc.relocatable
            or unit.native_fragments or unit.splice_applied):
        return {}
    marks = sorted((m for m in unit.opmarks if m.kind in (OpMarkKind.QEMU_LD, OpMarkKind.QEMU_ST)),
                   key=lambda m: m.host_off)
    if sorted(ld.op_ordinal for ld in unit.ldst) != list(range(len(marks))):
        return {}
    base = snapshot.header.code_address + unit.tc_offset
    anchors = None
    folds = {}
    for ld in unit.ldst:
        mark = marks[ld.op_ordinal]
        off = mark.host_off
        name = f"neg.tlb.f[{ld.oi & 15}].mask"
        if ((mark.kind == OpMarkKind.QEMU_LD) != ld.is_ld or not layout.has_field(name)
                or not (0 <= off and off + 13 < ld.raddr_off <= unit.body_end)
                or not any(i.index == mark.insn_idx and i.host_start <= off
                           and ld.raddr_off <= i.host_end for i in unit.insns)):
            continue
        field = layout.field(name)
        if field.region != "neg" or field.size < 4:
            continue
        new = index_bytes(unit.code, off, field.off)
        if new is None:
            continue
        if anchors is None:
            anchors = set(b4_pair_anchors(unit, snapshot.header.code_address))
            for other in unit.ldst:
                anchors.update((other.raddr_off, other.slow_start, other.slow_end))
        if any(i in anchors or base + i in targets for i in range(off + 1, off + 7)):
            continue
        if any(f.field_off < off + 13 and off < f.field_off + f.width for f in unit.reloc.fixups):
            continue
        folds[off] = (unit.code[off:off + 7], new)
    return folds


class FoldTlbIndex:
    descriptor = PassDescriptor(name="fold-tlb-index", version=1, requires=(("hostops", 1),),
                                capabilities=frozenset({EditKind.PURE_REWRITE}),
                                budgets=Budgets(max_wall_s=300), invalidates=frozenset({"code"}))

    def run(self, snap, ctx, edits):
        b3 = ctx.b3
        if b3 is None or not target_has_bmi2(b3.snapshot, b3.layout):
            return PassResult(Outcome.SKIPPED_UNSUPPORTED, "missing_capture_bmi2_or_layout")
        count = 0
        affected = []
        for uid in snap.unit_ids():
            ctx.budget()
            u = snap.unit(uid)
            if not u.ldst:
                continue
            current = ctx.b3_state.unit_code.get(uid, u.code)
            folds = b3.tlb_index_folds(uid)
            if not folds or not b3.hostops(uid).ok:
                continue
            count_before = count
            for off, (old, new) in folds.items():
                if current[off:off + 13] != u.code[off:off + 13]:
                    continue
                edits.pure_rewrite(Patch(uid, off, old, new, TEMPLATE, "rotate before low-word TLB mask"))
                count += 1
            if count != count_before:
                affected.append(uid)
        return PassResult(Outcome.CANDIDATE if count else Outcome.NO_CHANGE,
                          "folded_tlb_index" if count else "no_eligible_tlb_index",
                          affected=tuple(affected), stats={"indices": count})


PASSES = (FoldTlbIndex,)
