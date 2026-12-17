"""Prove a placed BMI2 TLB index before applying the unchanged LDST block verifier."""
from dataclasses import replace
from functools import lru_cache

from capstone import x86 as X
import z3

from ..analysis.pc_update import recorded_targets
from ..decode.x86 import decoder, sweep
from ..formats.sc_records import ScRecord
from ..passes.fold_tlb_index import TEMPLATE, index_folds


@lru_cache(maxsize=256)
def equivalent_index_bytes(original, placed):
    """Independently decode both fragments through the first 32-bit mask read."""
    md = decoder()
    old = list(md.disasm(original, 0))
    new = list(md.disasm(placed, 0))
    if ([i.mnemonic for i in old] != ["mov", "shr", "and"]
            or [i.mnemonic for i in new] != ["rorx", "and"]):
        return False
    move, shift, mask = old
    rotate, other_mask = new
    if (mask.address != 7 or other_mask.address != 7 or mask.bytes != other_mask.bytes
            or mask.address + mask.size != len(original) or len(placed) != len(original)
            or len(move.operands) != 2 or len(shift.operands) != 2 or len(rotate.operands) != 3):
        return False
    dst, src = move.operands
    shdst, count = shift.operands
    rdst, rsrc, rot = rotate.operands
    out, field = mask.operands
    if (any(op.type != X.X86_OP_REG or op.size != 8 for op in (dst, src, shdst, rdst, rsrc))
            or (dst.reg, shdst.reg, rdst.reg) != (X.X86_REG_RDI,) * 3 or src.reg != rsrc.reg
            or count.type != X.X86_OP_IMM or rot.type != X.X86_OP_IMM
            or not 1 <= count.imm <= 32 or rot.imm != count.imm
            or out.type != X.X86_OP_REG or out.reg != X.X86_REG_EDI
            or field.type != X.X86_OP_MEM or field.size != 4 or field.mem.base != X.X86_REG_RBP
            or field.mem.index or field.mem.segment):
        return False
    # AND reads the same nonfaulting CPU field, zero-extends EDI, and replaces
    # the arithmetic flags. Its result determines every defined output flag.
    x, mask32 = z3.BitVec("input", 64), z3.BitVec("mask", 32)
    solver = z3.Solver()
    solver.add((z3.Extract(31, 0, z3.LShR(x, count.imm)) & mask32)
               != (z3.Extract(31, 0, z3.RotateRight(x, rot.imm)) & mask32))
    return solver.check() == z3.unsat


def checked_projections(snapshot, link, layout):
    """Return source and destination witnesses for declared public and inherited private edits."""
    sites = {uid: [p for p in ps if p.template_id == TEMPLATE] for uid, ps in getattr(link, "rewritten", {}).items()}
    sites = {uid: ps for uid, ps in sites.items() if ps}
    if not sites:
        return {}
    targets = recorded_targets(snapshot)
    base = snapshot.header.code_address
    # Include native destinations introduced during placement or cloning.
    bodies = []
    for lu in link.units:
        rec = ScRecord.from_bytes(lu.record)
        bodies.append((lu.uid, base + rec.tc_offset, lu.body[:rec.tc_size], link.effective[lu.uid]))
    for vl in link.variants:
        bodies.append((vl.src_uid, base + vl.tc_offset, vl.code, link.effective[vl.src_uid]))
    for uid, address, code, unit in bodies:
        for start, end in ((0, unit.pool_start if unit.pool_start is not None else len(code)),
                           (unit.pool_end, len(code))):
            if start >= end:
                continue
            for ins in sweep(code[start:end], address + start):
                targets.update(t for t in (ins.rip_target, ins.branch_target) if t is not None)
        for entry in unit.pool:
            targets.add(entry.data0)
            if entry.nlong == 1 and 0 <= entry.slot_off <= len(code) - 8:
                targets.add(int.from_bytes(code[entry.slot_off:entry.slot_off + 8], "little"))
        targets.update(f.target_abs for f in unit.reloc.fixups if f.target_abs is not None)
    approved = {}
    for uid, patches in sites.items():
        unit = snapshot.unit(uid)
        candidates = index_folds(unit, snapshot, layout, targets)
        for p in patches:
            at = p.host_off
            if candidates.get(at) != (p.old_bytes, p.new_bytes):
                continue
            old = unit.code[at:at + 13]
            new = p.new_bytes + old[7:]
            if equivalent_index_bytes(old, new):
                approved.setdefault(uid, []).append((at, old, new))
    projections = {}
    for uid, address, code, _ in bodies:
        for at, old, new in approved.get(uid, ()):
            if code[at:at + 13] == new and all(address + i not in targets for i in range(at + 1, at + 7)):
                projections.setdefault((uid, address), []).append((at, old, new))
    return projections


def project_indices(program, uid, proofs):
    """Project only the proved seven bytes. All other final bytes still reach HostSym."""
    spans = proofs.get((uid, program.base))
    if not spans:
        return program
    code = bytearray(program.code)
    for off, old, new in spans:
        if off in program.ldst and code[off:off + 13] == new:
            code[off:off + 7] = old[:7]
    return replace(program, code=bytes(code))


def missing_projections(snapshot, link, proofs):
    """Require the local proof at every placed public copy and every inheriting variant."""
    expected = {uid: {p.host_off for p in ps if p.template_id == TEMPLATE}
                for uid, ps in link.rewritten.items()}
    missing = []
    base = snapshot.header.code_address
    bodies = [(lu.uid, ScRecord.from_bytes(lu.record).tc_offset) for lu in link.units if expected.get(lu.uid)]
    bodies.extend((v.src_uid, v.tc_offset) for v in link.variants if expected.get(v.src_uid))
    for uid, offset in bodies:
        seen = {at for at, _, _ in proofs.get((uid, base + offset), ())}
        missing.extend((uid, offset, at) for at in sorted(expected[uid] - seen))
    return missing
