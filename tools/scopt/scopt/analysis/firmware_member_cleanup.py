"""Post-inline, per-copy simplification on the trusted firmware region graph.

The public entry is unconstrained. Only 32-bit guest env constants cross a
direct internal transfer, sampled immediately before its native jump or before
the lookup tail the linker replaces. A residual transfer publishes no facts.
Predecessors meet on (source, inline context) via the region's member indices.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field

from capstone import x86

from ..formats.region_v1 import unit_exits_at
from ..link import firmware_patch_problem, lookup_tails
from ..model.firmware_region import FirmwareMemberPatch
from ..model.unit import TBUnit
from ..passes._b3util import FLAG_SET, REG32, mov_imm32, nops, xor_zero
from ..passes.branch_folding import fold_jcc
from .hcfg import HCfg, build_hcfg
from .hconst import FACT_FIELDS, build_hconst, decode_one, fact_field_names
from .hlive import HLive, build_hlive
from .hostops import REG_FAMILIES, OpKind, UnitHostOps, build_hostops, reg_family


def _entry_facts(region, transfer):
    """Meet incoming must-facts until even a loop backedge cannot weaken them."""
    edges = defaultdict(list)
    for edge in region.edges:
        if edge.target_member is not None:
            edges[edge.source_member].append(edge)
    entries = {region.entry_member: ()}
    queue = deque([region.entry_member])
    waiting = {region.entry_member}
    while queue:
        i = queue.popleft()
        waiting.remove(i)
        exits = transfer(i, entries[i])
        for edge in edges[i]:
            j = edge.target_member
            sent = exits.get(edge.exit_id, ())
            if j in entries:
                sent = tuple(sorted(set(entries[j]).intersection(sent)))
                if entries[j] == sent:
                    continue
            entries[j] = sent
            if j not in waiting:
                queue.append(j)
                waiting.add(j)
    return entries


# Use the established integer lattice for these reviewed register operations.
# Treat unknown instructions and aliasable accesses as full kills even when a
# local pass would preserve some unrelated fields.
_INTEGER_OPS = frozenset(("mov", "movzx", "movsx", "movsxd", "add", "sub",
                          "and", "or", "xor", "test", "cmp", "neg", "not", "inc", "dec"))
_XOR_FLAGS = FLAG_SET - {"DF"}
_FACT_NAME = {fact_field_names(f): f for f in FACT_FIELDS}
_REGNO = {reg_family(reg)[0]: number for reg, number in REG32.items()}


def _barrier(op, code):
    if op.ldst is not None or op.log is not None:
        return True
    if op.kind in (OpKind.JCC, OpKind.JMP, OpKind.NOP, OpKind.EXIT_JMP, OpKind.GOTO_PTR):
        return False
    if op.kind in (OpKind.ENV_LOAD, OpKind.ENV_STORE_IMM, OpKind.ENV_STORE_REG):
        if (len(op.env) != 1 or not op.env[0].exact or not op.env[0].classified
                or op.env[0].width != 4):
            return True
        ci = decode_one(code, op.off, op.size)
        if not ci or ci.mnemonic != "mov" or ci.addr_size != 8:
            return True
        memops = [a for a in ci.operands if a.type == x86.X86_OP_MEM]
        if len(memops) != 1 or memops[0].size != 4:
            return True
        mem = memops[0].mem
        return bool(mem.segment or mem.index or mem.base != x86.X86_REG_RBP
                    or mem.disp != op.env[0].disp)
    if op.kind in (OpKind.CONST, OpKind.COPY, OpKind.FLAGS, OpKind.OPAQUE):
        ci = decode_one(code, op.off, op.size)
        if ci and ci.mnemonic == "movzx" and len(ci.operands) == 2:
            dst, source = ci.operands
            return not (dst.type == source.type == x86.X86_OP_REG and dst.size == 4
                        and source.size in (1, 2)
                        and ci.reg_name(source.reg) not in ("ah", "bh", "ch", "dh"))
        if ci and ci.mnemonic == "lea":
            return not (ci.addr_size == 8 and ci.operands[0].size in (4, 8)
                        and ci.operands[1].mem.base != x86.X86_REG_RIP)
        return not (ci and ci.mnemonic in _INTEGER_OPS and all(
            arg.type in (x86.X86_OP_REG, x86.X86_OP_IMM) and arg.size in (4, 8)
            for arg in ci.operands))
    return True


@dataclass
class _Source:
    unit: TBUnit
    host: UnitHostOps
    cfg: HCfg
    live: HLive
    barriers: frozenset
    cutpoints: dict
    writable: frozenset


@dataclass
class _Result:
    exits: dict
    patches: tuple
    reason: str = ""
    diagnostics: Counter = field(default_factory=Counter)


class FirmwareMemberCleanup:
    """Caches source decoding and value analysis across copies in one build."""
    def __init__(self, units, layout, code_address):
        self.units = units
        self.layout = layout
        self.code_address = code_address
        self._sources = {}
        self._results = {}

    def _source(self, uid):
        if uid in self._sources:
            return self._sources[uid]
        unit = self.units[uid]
        self._sources[uid] = None
        if self.layout is None or unit.native_fragments or unit.splice_applied:
            return None
        h = build_hostops(unit, self.layout, self.code_address)
        if not h.ok:
            return None
        g = build_hcfg(h)
        if not g.ok:
            return None
        index = {o.off: i for i, o in enumerate(h.ops)}
        tails = lookup_tails(unit)
        by_jump = {t.off + 9: t.off for t in tails}
        cutpoints = {}
        for at, exit_ in unit_exits_at(unit):
            if exit_.kind.value == "goto_tb":
                off = at - 1  # SCM records the rel32 field, after opcode E9
            elif exit_.kind.value == "goto_ptr" and at in by_jump:
                off = by_jump[at]
            else:
                continue
            if off in index:
                cutpoints[exit_.id] = index[off]
        fixups = [(f.field_off, f.field_off + f.width) for f in unit.reloc.fixups]
        barriers = frozenset(i for i, o in enumerate(h.ops)
                             if _barrier(o, unit.code) or
                             any(o.off < end and start < o.end for start, end in fixups))
        # Hardware flags at all private transfers (including a replaced lookup)
        # and observation boundaries are live unless redefined before them.
        boundaries = barriers | frozenset(g.exits) | frozenset(cutpoints.values())
        live = build_hlive(h, g, observation_offsets=boundaries,
                           observed=frozenset(REG_FAMILIES) | FLAG_SET)
        protected = list(fixups)
        protected.extend((t.off, t.end) for t in tails)
        writable = frozenset(i for i, o in enumerate(h.ops)
                             if i not in barriers and o.block == "insn" and o.insn is not None
                             and (not o.sites or o.sites == ("LABEL_JCC",)) and o.log is None and o.ldst is None
                             and any(ins.host_start <= o.off and o.end <= ins.host_end
                                     for ins in unit.insns)
                             and not any(o.off < b and a < o.end for a, b in protected))
        src = _Source(unit, h, g, live, barriers, cutpoints, writable)
        self._sources[uid] = src
        return src

    def _result(self, uid, offset, facts):
        key = (uid, offset, facts)
        if key in self._results:
            return self._results[key]
        src = self._source(uid)
        result = _Result({}, (), "unanalysable_source")
        if src is not None:
            h, g = src.host, src.cfg
            hc = build_hconst(h, g, dict(facts), code=src.unit.code,
                              entry_offset=offset, barriers=src.barriers)
            if hc.ok:
                exits = {name: tuple(sorted(hc.env_at(i).items()))
                         for name, i in src.cutpoints.items()}
                diagnostics = Counter()
                patches = tuple(_simplifications(src, hc, offset, diagnostics))
                result = _Result(exits, patches, diagnostics=diagnostics)
        self._results[key] = result
        return result

    def analyze(self, region) -> tuple[dict[int, tuple[FirmwareMemberPatch, ...]], dict[str, int]]:
        if not region.trusted or not region.complete:
            return {}, {"unqualified_regions": 1}
        def assess(i, facts):
            return self._result(region.members[i].source_uid, region.trusted_entry_offset, facts)
        entries = _entry_facts(region, lambda i, f: assess(i, f).exits)
        changes = {}
        stats = Counter(members_seen=len(region.members))
        for i, facts in entries.items():
            result = assess(i, facts)
            if facts:
                stats["members_with_entry_facts"] += 1
            stats.update(result.diagnostics)
            if result.reason:
                stats[result.reason] += 1
            if result.patches:
                changes[i] = result.patches
                stats["members_changed"] += 1
                stats.update(p.template_id for p in result.patches)
                if facts:
                    local = set(assess(i, ()).patches)
                    stats["patches_requiring_entry_facts"] += len(set(result.patches) - local)
        return changes, dict(stats)


def _fold_load_and_extend(src, i, field_value, dst):
    """An exact env load followed by a redundant zero extension in the same guest insn."""
    h, g, unit = src.host, src.cfg, src.unit
    j = i + 1
    if (j not in src.writable or g.successors(i, atomic=False) != (j,)
            or g.predecessors(j, atomic=False) != (i,)):
        return None
    load, ext = h.ops[i], h.ops[j]
    if load.end != ext.off or load.insn != ext.insn or not ext.text.startswith("movzx "):
        return None
    ci = decode_one(unit.code, ext.off, ext.size)
    if not ci or ci.mnemonic != "movzx" or len(ci.operands) != 2:
        return None
    target, source = ci.operands
    if (target.type != x86.X86_OP_REG or source.type != x86.X86_OP_REG
            or ci.reg_name(target.reg) != dst or source.size not in (1, 2)):
        return None
    subreg = ci.reg_name(source.reg)
    if (subreg in ("ah", "bh", "ch", "dh") or reg_family(subreg)[0] != reg_family(dst)[0]
            or field_value >= 1 << (8 * source.size)):
        return None
    encoded = mov_imm32(dst, field_value)
    size = ext.end - load.off
    if encoded is None or len(encoded) > size:
        return None
    patch = FirmwareMemberPatch(load.off, unit.code[load.off:ext.end],
                                encoded + nops(size - len(encoded)), "cp_load_and_zero_extend")
    return patch if firmware_patch_problem(unit, patch) is None else None


def _simplifications(src, hc, entry_offset, diagnostics):
    h, g, live, unit = src.host, src.cfg, src.live, src.unit
    def patch(i, new, template):
        o = h.ops[i]
        return FirmwareMemberPatch(o.off, unit.code[o.off:o.end], new, template)

    extra_reads = {}
    for i, (_, value, dst) in sorted(hc.foldable.items()):
        o = h.ops[i]
        diagnostics["known_env_loads"] += 1
        if i not in src.writable or o.off < entry_offset:
            diagnostics["load_protected"] += 1
            continue
        regs = hc.regs_at(i)
        enc, kind = mov_imm32(dst, value), "cp_mov_imm"
        dst_no = REG32[dst]
        reads = None
        if regs.get(reg_family(dst)[0]) == value:
            enc, kind = b"", "cp_redundant_env_load"
            reads = reg_family(dst)[0]
        elif value == 0 and not (live.live_out[i] & _XOR_FLAGS):
            enc, kind = xor_zero(dst), "cp_xor_zero"
        else:
            # A 2/3-byte register copy fits short [rbp+disp8] loads. A
            # 32-bit destination write zero-extends even if source == dest.
            for name, v in regs.items():
                if v & 0xffffffff != value or name not in _REGNO:
                    continue
                n = _REGNO[name]
                rex = 0x40 | (4 if n >= 8 else 0) | (1 if dst_no >= 8 else 0)
                copy = bytes((rex,)) if rex != 0x40 else b""
                copy += bytes((0x89, 0xc0 | ((n & 7) << 3) | (dst_no & 7)))
                if len(copy) < len(enc):
                    enc, kind = copy, "cp_from_register"
                    reads = name
        if enc is not None and len(enc) <= o.size:
            replacement = patch(i, enc + nops(o.size - len(enc)), kind)
            if firmware_patch_problem(unit, replacement) is None:
                if reads is not None:
                    extra_reads[i] = frozenset({reads})
                yield replacement
            else:
                diagnostics["load_protected"] += 1
        else:
            pair = _fold_load_and_extend(src, i, value, dst)
            if pair is not None:
                yield pair
            else:
                diagnostics["load_encoding_does_not_fit"] += 1

    if extra_reads:
        # A folded load can introduce a new register use. Its reaching
        # definition must survive the subsequent dead-MOV sweep.
        boundaries = src.barriers | frozenset(g.exits) | frozenset(src.cutpoints.values())
        live = build_hlive(h, g, observation_offsets=boundaries,
                           observed=frozenset(REG_FAMILIES) | FLAG_SET, extra_reads=extra_reads)

    for i in sorted(hc.reachable & src.writable):
        o = h.ops[i]
        if o.off < entry_offset:
            continue
        kind = None
        if o.kind in (OpKind.ENV_STORE_IMM, OpKind.ENV_STORE_REG):
            fact = _FACT_NAME.get(o.store_field)
            before = hc.env_at(i).get(fact)
            written = o.imm
            if o.kind == OpKind.ENV_STORE_REG:
                family = reg_family(o.src_reg or "")
                written = hc.regs_at(i).get(family[0]) if family and family[1] == 4 else None
            if written is not None and before == written & 0xffffffff:
                kind = "cp_redundant_env_store"
        elif o.text.startswith(("mov ", "lea ")) and o.kind in (
                OpKind.COPY, OpKind.CONST, OpKind.OPAQUE) and live.dead_after(i):
            # Register-only MOV or address arithmetic. GPRs and flags are all
            # observable at every exit, helper, guest access and unknown op.
            kind = "dho_nop"
        if kind:
            replacement = patch(i, nops(o.size), kind)
            if firmware_patch_problem(unit, replacement) is None:
                yield replacement

    for i, taken in sorted(hc.decided.items()):
        o = h.ops[i]
        if i not in src.writable or o.off < entry_offset or len(g.successors(i)) != 2:
            continue
        fold = fold_jcc(unit.code[o.off:o.end], taken)
        if fold is None:
            continue
        replacement = patch(i, *fold)
        if firmware_patch_problem(unit, replacement) is not None:
            continue
        yield replacement
        # The folded Jcc no longer consumes its producer. Remove only an
        # adjacent register-only CMP/TEST with no successor that needs flags.
        if i == 0 or i - 1 not in src.writable or g.successors(i - 1) != (i,):
            continue
        prev = h.ops[i - 1]
        if prev.off < entry_offset or prev.end != o.off or not prev.text.startswith(("cmp ", "test ")):
            continue
        if not (live.live_out[i] & prev.flags_written):
            producer = patch(i - 1, nops(prev.size), "dho_nop")
            if firmware_patch_problem(unit, producer) is None:
                yield producer
