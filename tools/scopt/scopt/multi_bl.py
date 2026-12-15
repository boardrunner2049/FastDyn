"""Publish proved multi-instruction Thumb calls as ordinary QEMU direct-BL slots."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, replace
from functools import partial
from struct import pack

from capstone import x86 as X

from .analysis.b3_inputs import resolve_for_snapshot
from .analysis.firmware_calls import firmware_compatibility_index
from .analysis.lookup_state import _integer_effect, lookup_environments
from .analysis.return_edges import CONDEXEC_SHIFT, HANDLER_BIT, THUMB_BIT
from .canon import canonical_json, sha256_id
from .decode.guest_symbols import GuestImage, unit_guest_bytes
from .decode.search import CF_PCREL
from .decode.thumb_sem import classify_last, conditional_branch_target, decode_unit, direct_branch_target, direct_call_target, fallthrough_target
from .decode.x86 import decoder
from .formats.enums import STATIC_EXIT_OFFPAGE_SLOT, OpMarkKind, SiteKind
from .formats.sc_records import ScRecord
from .link import CF_USE_ICOUNT, TB_ALIGN, LinkError, _artifact_id8, arena_limit, lookup_tails, relocate_unit, round_up
from .lookup_state_reuse import LookupStateBindings, _external_arena_targets, _private_sources, _unit_edits

# fw-direct-bl.h. The loader includes "public-direct-bl-1" in the cache
# signature only when direct-BL support is active.
RESET_NOP = bytes.fromhex("0f 1f 84 00 42 4c 46 44")
NO_JUMP = 0xffff


def _pure_static_target(insn):
    target = direct_branch_target(insn)
    return fallthrough_target(insn) if target is None else target


_TRANSFER_TARGETS = {
    "pure_static": _pure_static_target, "call": direct_call_target, "fp_call": direct_call_target,
    "branch": direct_branch_target, "conditional": conditional_branch_target, "fallthrough": fallthrough_target,
}


@dataclass(frozen=True)
class MultiBL:
    lookup: LookupStateBindings
    image: GuestImage
    pc_modifiers: frozenset[int]
    witness: str | None
    tb_ret: int
    append_packed: bool = False

    @property
    def source(self):
        return self.lookup.source


def _guest_call(unit, image, page_bits, *, single, branch=False):
    return _guest_transfer(unit, image, page_bits, single=single, kind="branch" if branch else "call")


def _guest_transfer(unit, image, page_bits, *, single, kind):
    is_return = kind in ("ram_return", "multi_ram_return")
    is_call = kind in ("call", "fp_call")
    conditional = kind == "conditional"
    if (unit.origin != "elf_verified" or unit.meta_status != "ok" or not unit.key.cs_base & THUMB_BIT
            or len(unit.vaddrs) != 1 or unit.key.page_addr1 is not None
            or unit.key.cs_base >> CONDEXEC_SHIFT & 0xff or len(unit.insns) != unit.icount
            or (unit.key.cflags & ~(0xff000000 | CF_PCREL)) not in (0, CF_USE_ICOUNT)
            or not unit.icount or unit.insns[-1].words[1] != 0
            or (is_call and single and unit.icount != 1)):
        return None
    if is_return:
        if not unit.ldst or not all(load.is_ld for load in unit.ldst) or unit.static_exits:
            return None
        if (len(unit.ldst) > 1) != (kind == "multi_ram_return"):
            return None
        if kind == "multi_ram_return" and (unit.key.cs_base & HANDLER_BIT or unit.key.cflags & CF_PCREL):
            return None
    else:
        if len(unit.static_exits) != (2 if conditional else 1):
            return None
        exit_ = unit.static_exits[0]
        if ((exit_.slot, exit_.direct) != ((0, True) if single else (STATIC_EXIT_OFFPAGE_SLOT, False))
                or exit_.insn_idx != unit.icount - 1):
            return None
    code = unit_guest_bytes(unit, image)
    if is_call:
        # Thumb BL immediate ends in 11110... 11.1... (two little-endian
        # halfwords). Only a possible match needs the full block and IT proof.
        if not code or len(code) < 4 or code[-3] & 0xf8 != 0xf0 or code[-1] & 0xd0 != 0xd0:
            return None
    guest = decode_unit(unit, code, page_bits, last_only=True)
    if not guest or guest[-1].index + 1 != unit.icount:
        return None
    last = guest[-1]
    if is_return:
        forms = ("pop_pc", "ldm_sp_pc") if kind == "multi_ram_return" else ("pop_pc", "ldm_sp_pc", "ldr_pc_sp")
        if last.in_it or last.conditional or last.cc not in (0, 15) or classify_last(last)[1] not in forms:
            return None
        return last
    target = _TRANSFER_TARGETS[kind](last)
    if (last.in_it or last.conditional or (is_call and last.size != 4) or (not conditional and last.cc not in (0, 15))
            or target != exit_.dest_vaddr
            or (last.vaddr >> page_bits) == (exit_.dest_vaddr >> page_bits)):
        return None
    if conditional:
        other = unit.static_exits[1]
        if (other.slot != 1 or not other.direct or other.insn_idx != last.index
                or other.dest_vaddr != last.vaddr + last.size or other.dest_vaddr >> page_bits != last.vaddr >> page_bits):
            return None
    return last


def _cold_exit(tc, tb_address, tb_ret, reset):
    start = tc + reset + len(RESET_NOP)
    lea, jmp = tb_address - (start + 7), tb_ret - (start + 12)
    if not all(-(1 << 31) <= disp < 1 << 31 for disp in (lea, jmp)):
        return None
    return RESET_NOP + b"\x48\x8d\x05" + pack("<i", lea) + b"\xe9" + pack("<i", jmp)


def _has_runtime_marker(unit, image, page_bits, code_address, tb_ret):
    if RESET_NOP not in unit.code or _guest_call(unit, image, page_bits, single=True) is None:
        return False
    rec = ScRecord.from_bytes(unit.record)
    field = rec.jmp_insn_offset[0]
    reset = rec.jmp_reset_offset[0]
    tc = code_address + unit.tc_offset
    if not (0 < field < NO_JUMP and (tc + field) % 4 == 0 and reset == field + 4
            and unit.code[field - 1:reset] == b"\xe9\0\0\0\0"):
        return False
    cold = _cold_exit(tc, code_address + unit.tb_offset, tb_ret, reset)
    return cold is not None and unit.code[reset:reset + len(cold)] == cold and any(
        s.kind == SiteKind.GOTO_TB and s.field_off == field and s.insn_idx == 0 and s.aux == 0
        for s in unit.sites)


def prepare_multi_bl(lookup, *, elf=None, prep=None, option="--chain-multi-bl"):
    src = lookup.source
    image, plan = resolve_for_snapshot(src, elf=elf, prep=prep)
    if image is None or not plan.modifiers_known or plan.virtuals_status not in {"absent", "empty", "verified"}:
        raise ValueError(f"{option} requires the hash-matched firmware ELF and patch plan")
    ri = src.run_info
    if (not ri or not 0 < ri.tb_ret_off < src.header.prologue_end or ri.code_address != src.header.code_address
            or ri.runtime_signature != src.header.runtime_signature):
        raise ValueError(f"{option} needs a capture-matched TCG dispatcher")
    tb_ret = ri.code_address + ri.tb_ret_off
    return MultiBL(lookup, image, frozenset(e.vaddr for e in plan.entries if _may_redirect(e)), None, tb_ret)


def _may_redirect(entry):
    if entry.kind == "modifier":
        return entry.form in ("pc", "other")
    # core_register_virtual_rule uses the first character of the argument
    # field. A returning callback still has to pass the native effect proof.
    fields = entry.text.split(maxsplit=2)
    return len(fields) == 3 and fields[2].startswith("*")


def _literal_exit_values(ops, tail, layout, expected):
    """Prove the required final stores in the straight-line suffix ending at the lookup.

    The caller has already proved all native memory and control effects with
    prove_lookup_state. A direct edge into the suffix shortens it to that
    entry. Any overlap after a witnessed store must itself establish the value.
    """
    expected = dict(expected)
    starts = {0}
    for op in ops:
        if op.mnemonic.startswith("j"):
            operand = op.operands[0]
            if operand.type == X.X86_OP_IMM:
                starts.add(operand.imm)
            starts.add(op.address + op.size)
    block = max(address for address in starts if address <= tail.off)
    for op in reversed(ops):
        if op.address >= tail.off:
            continue
        if op.address < block:
            return False
        operands = op.operands
        for idx, operand in enumerate(operands):
            if operand.type != X.X86_OP_MEM or op.mnemonic in ("lea", "nop"):
                continue
            # Treat every memory operand as a possible write. The state proof
            # allows only env-relative addressed memory in this basic block.
            ref = layout.classify(operand.mem.disp, operand.size)
            if ref is None or ref.name not in expected:
                continue
            if (not ref.exact or idx != 0 or op.mnemonic != "mov" or len(operands) != 2
                    or operands[1].type != X.X86_OP_IMM or operands[1].imm != expected[ref.name]):
                return False
            del expected[ref.name]
        if not expected:
            return True
    return False


def _prove_exit_values(unit, tail, binding, target, return_pc, *, entry_relative=False):
    from hostsym.solver import equivalent
    from hostsym.state import ByteMem, binop

    layout = binding.lookup.layout
    expected = {"regs[15]": target, "neg.can_do_io": 1}
    if return_pc is not None:
        expected["regs[14]"] = return_pc
    if not all(layout.has_field(name) for name in expected):
        return False
    ops = list(decoder().disasm(unit.code[:unit.body_end], 0))
    # No fallthrough or materialized pointer may enter the retired padding,
    # pool or lookup sequence. The unique call is its sole permitted reader.
    if not ops or ops[-1].mnemonic != "jmp":
        return False
    for op in ops:
        if op.address == tail.off + 3:
            continue
        for arg in op.operands:
            if arg.type == X.X86_OP_MEM and arg.mem.base == X.X86_REG_RIP:
                address = op.address + op.size + arg.mem.disp
                if (tail.off < address < tail.end or unit.ldst_end <= address < len(unit.code) + len(unit.search)):
                    return False
    if _literal_exit_values(ops, tail, layout, expected):
        return True
    # Do not model asynchronously mutable CPU fields as a stable entry value.
    # The single initial icount load is an unconstrained input.
    for op in ops:
        if op.mnemonic.startswith("j") or op.address == tail.off + 3:
            continue
        effect = _integer_effect(op, layout, unit.key.cs_base, at_entry=op.address == 0)
        if effect is None or not effect[1]:
            return False
    base = binding.source.header.code_address + unit.tc_offset
    helper = next(h for h in unit.bindings.helpers if h.id == tail.helper_id)
    paths = lookup_environments(unit, base, helper, tail.off + 3, layout)
    relative = {}
    if entry_relative and unit.key.cflags & CF_PCREL and len(unit.vaddrs) == 1:
        # A PC-relative TB receives its actual guest PC at entry. Prove the
        # decoded transfer for every halfword-aligned Thumb entry, including
        # 32-bit address wraparound. QEMU owns the source slot and only arms
        # it for a matching live key in the unique, identity-mapped ROM span.
        pc = layout.field("regs[15]")
        if pc.size != 4 or (return_pc is not None and layout.field("regs[14]").size != 4):
            return False
        entry = ByteMem("env").read(pc.off, 4)
        aligned = (("Z", 4, binop("and", 4, entry, 1)), True)
        start = unit.vaddrs[0]
        relative["regs[15]"] = binop("add", 4, entry, (target - start) & 0xffffffff)
        if return_pc is not None:
            successor = binop("add", 4, entry, ((return_pc & ~1) - start) & 0xffffffff)
            relative["regs[14]"] = binop("or", 4, successor, 1)
    for cond, env in paths:
        for name, value in expected.items():
            ref = layout.field(name)
            expression = env.read(ref.off, ref.size)
            if expression == value:
                continue
            # A PC-relative TB normally computes PC and LR from its entry.
            # Check that form before asking the solver to prove a fixed address.
            if name in relative:
                entry_value = relative[name]
                if (expression == entry_value or
                        equivalent(expression, entry_value, ref.size, (*cond, aligned)) is True):
                    continue
            if equivalent(expression, value, ref.size, cond) is not True:
                return False
    return bool(paths)


def emit_exit(unit, tail, *, code_address, tb_ret, limit):
    """Replace the 11-byte lookup with one aligned public slot, at the same TB address.

    The marked reset path returns slot zero and the original TB descriptor to
    QEMU. All other instructions (including the expired-icount exit) and every
    guest unwind row retain their offsets. The caller proves exclusive ownership
    of the retired lookup pool and bounds the output against all occupied spans.
    """
    rec = ScRecord.from_bytes(unit.record)
    if (rec.jmp_insn_offset != (NO_JUMP, NO_JUMP) or rec.jmp_reset_offset != (NO_JUMP, NO_JUMP)
            or len(unit.pool) != 1 or unit.pool_start != tail.pool_slot_off
            or unit.pool_start + 8 != len(unit.code) or unit.code[tail.off:tail.end] != tail.raw
            or not 0 <= tail.off < tail.end <= unit.body_end == unit.ldst_end <= unit.pool_start):
        return None
    tc = code_address + unit.tc_offset
    reset = unit.ldst_end
    pad = (-(tc + tail.off + 1)) % 4
    field = tail.off + pad + 1
    if max(field, reset) >= NO_JUMP:
        return None
    # This public record belongs to no v6 guard or v7 private member. The
    # ordinary loader resets the branch field to the independently stored
    # jmp_reset_offset, including after invalidation.
    code = bytearray(unit.code[:reset])
    code[tail.off:tail.end] = (b"\x90" * pad + b"\xe9" + pack("<i", reset - field - 4)
                               + b"\xcc" * (len(tail.raw) - pad - 5))
    cold = _cold_exit(tc, code_address + unit.tb_offset, tb_ret, reset)
    if cold is None:
        return None
    code.extend(cold)
    end = unit.tc_offset + len(code) + len(unit.search)
    if end > limit:
        return None
    record = rec.replace(tc_size=len(code), end_offset=end, jmp_insn_offset=(field, NO_JUMP),
                         jmp_reset_offset=(reset, NO_JUMP)).to_bytes(fix_checksum=True)
    return record, bytes(code) + unit.search


def _public_target(unit, target, binding, destinations, published):
    # QEMU requires an identity-mapped span of one ROM RAMBlock. RAMBlock
    # addresses need not equal guest VAs, but both must have the same delta.
    ids = destinations.get((target, unit.key.flags, unit.key.cs_base, unit.key.cflags), ())
    if len(ids) != 1 or ids[0] not in published:
        return False
    dest = binding.source.unit(ids[0])
    rec = published[dest.uid]
    return (len(dest.vaddrs) == 1 and dest.key.page_addr1 is None
            and dest.key.page_addr0 - unit.key.page_addr0 == target - unit.vaddrs[0]
            and rec.key == dest.key and rec.guest_hash == dest.guest_hash
            and rec.guest_size == dest.guest_size and rec.icount == dest.icount
            and (dest.key.cflags & CF_PCREL or rec.pc == target)
            and unit_guest_bytes(dest, binding.image) is not None)


def _emit_proved_call(unit, tail, binding, last, limit, reasons, *, new_tb=None, link_register=True,
                      entry_relative=False):
    target = unit.static_exits[0].dest_vaddr
    return_pc = ((last.vaddr + last.size) | 1) if link_register else None
    if not _prove_exit_values(unit, tail, binding, target, return_pc, entry_relative=entry_relative):
        reasons["unproved_exit_stores"] += 1
        return None
    if new_tb is not None:
        moved = relocate_unit(unit, new_tb)
        rec = ScRecord.from_bytes(moved.record)
        unit = replace(unit, tb_offset=rec.tb_offset, tc_offset=rec.tc_offset, end_offset=rec.end_offset,
                       code=moved.body[:rec.tc_size], record=moved.record)
    emitted = emit_exit(unit, tail, code_address=binding.source.header.code_address,
                        tb_ret=binding.tb_ret, limit=limit)
    if emitted is None:
        reasons["slot_or_space_unavailable"] += 1
    return emitted


def chain_public(link, binding):
    return _chain_public(link, binding, partial(_emit_proved_call, entry_relative=True),
                         slot_attr="multi_bl_slots", with_memory=False)


def chain_pure_static_public(link, binding):
    """Keep single-page, side-effect-proved public branch sources in place."""
    emit = partial(_emit_proved_call, link_register=False, entry_relative=True)
    return _chain_public(link, binding, emit, slot_attr="pure_static_slots",
                         with_memory=False, kind="pure_static")


def _chain_public(link, binding, emit, *, slot_attr, with_memory, kind="call",
                  preflight_frontier=frozenset()):
    """Check source and destination ownership in the final public layout before applying an exit rewrite."""
    src = binding.source
    ca = src.header.code_address
    reasons = Counter()
    private = _private_sources(link) - preflight_frontier
    is_return = kind in ("ram_return", "multi_ram_return")
    destinations = {} if is_return else firmware_compatibility_index(src.units())
    published = {}
    for output in link.units:
        record = ScRecord.from_bytes(output.record)
        if record.tb_offset == output.new_tb_offset:
            published[output.uid] = record
    ceiling = arena_limit(src.header) - 1
    if src.run_info is not None:
        ceiling = min(ceiling, src.run_info.highwater_off - 1)
    # Region directories and semantic variants have fixed addresses by the time
    # the public passes run. Move a growing source beyond every occupied span.
    # Also retain the original capture high-water extent if other passes moved TBs.
    append_packed = with_memory or binding.append_packed
    if append_packed:
        original_end = max((u.end_offset for u in src.units()), default=0)
        cursor = round_up(max(link.max_end, original_end), TB_ALIGN)
        # References to an original source must be completely accounted for before
        # moving it. An unclassified public body can contain an unrecorded address.
        can_move = not link.rewritten and all(u.meta_status == "ok" and u.reloc.relocatable for u in src.units())
    occupied = sorted({u.new_tb_offset for u in link.units}
                      | {v.tb_offset for v in link.variants}
                      | {r.start_offset for r in link.firmware_regions}
                      | ({cursor} if append_packed else set())
                      | {link.firmware_table_offset, ceiling})
    # Retain any captured cross-unit reference added by native optimization.
    # Relocating a unit keeps its external targets, and private region edges
    # enter member copies within that region's separate occupied span.
    external = _external_arena_targets(src, link=link)
    if append_packed and link.ext is not None:
        # Descriptor offsets are also recorded in the semantic extension tables.
        protected = {slot.src_tb_offset for slot in link.ext.slots}
        protected.update(v.general_tb_offset for v in link.ext.variants)
    else:
        protected = set()
    outputs = []
    rows = []
    moved_sites = 0
    for linked in link.units:
        outputs.append(linked)
        u = src.unit(linked.uid)
        if with_memory and not u.ldst and kind == "call":
            continue
        if kind == "fp_call" and not any(h.func in (binding.fp_helpers or {}) for h in u.bindings.helpers):
            continue
        if kind == "spill_call" and not (
                binding.chain_calls and u.ldst or any(h.func in (binding.fp_helpers or {}) for h in u.bindings.helpers)):
            continue
        guest_kind = "call" if kind == "spill_call" else kind
        last = _guest_transfer(u, binding.image, src.header.target_page_bits, single=False, kind=guest_kind)
        if last is None:
            continue
        if (u.uid in private or linked.moved or linked.record != u.record
                or linked.body != u.code + u.search):
            reasons["changed_or_private_source"] += 1
            continue
        if any(u.vaddrs[0] <= pc < u.vaddrs[0] + u.guest_size for pc in binding.pc_modifiers):
            reasons["pc_modifier_exit"] += 1
            continue
        tails = lookup_tails(u)
        if (len(tails) != 1 or tails[0].insn_idx != last.index
                or u.sites[tails[0].goto_ptr_site].insn_idx != last.index
                or not u.insns[-1].host_start <= tails[0].off < tails[0].end <= u.insns[-1].host_end
                or not any(m.kind == OpMarkKind.GOTO_PTR and m.host_off == tails[0].off + 9
                           and m.insn_idx == last.index for m in u.opmarks)):
            reasons["unmatched_lookup"] += 1
            continue
        tail = tails[0]
        if kind not in ("conditional", "fp_call") and (not with_memory or not u.ldst) and not _unit_edits(
                u, binding.lookup, reasons, full_key_only=True):
            continue
        target = None if is_return else u.static_exits[0].dest_vaddr
        if target is not None and not _public_target(u, target, binding, destinations, published):
            reasons["no_compatible_public_target"] += 1
            continue
        if u.end_offset > ceiling:
            reasons["slot_or_space_unavailable"] += 1
            continue
        limit = occupied[bisect_right(occupied, u.tb_offset)]
        idx = bisect_right(external, ca + u.tb_offset)
        if idx < len(external) and external[idx] < ca + u.tc_offset:
            reasons["external_descriptor_reference"] += 1
            continue
        idx = bisect_right(external, ca + u.tc_offset)
        if is_return and idx < len(external) and external[idx] < ca + u.end_offset:
            reasons["external_interior_reference"] += 1
            continue
        if idx < len(external):
            limit = min(limit, external[idx] - ca)
        space_refusals = reasons["slot_or_space_unavailable"]
        emitted = emit(u, tail, binding, last, limit, reasons)
        placement = u.tb_offset
        patched = linked.patched
        if emitted is None:
            if not append_packed or reasons["slot_or_space_unavailable"] == space_refusals:
                continue
            reasons.subtract({"slot_or_space_unavailable": 1})
            index = bisect_left(external, ca + u.tb_offset)
            if (not can_move or u.tb_offset in protected
                    or (index < len(external) and external[index] < ca + u.end_offset)):
                reasons["referenced_or_pinned_source"] += 1
                continue
            placement = cursor
            index = bisect_left(external, ca + placement)
            append_limit = ceiling if index == len(external) else min(ceiling, external[index] - ca)
            if placement >= append_limit:
                reasons["slot_or_space_unavailable"] += 1
                continue
            try:
                emitted = emit(u, tail, binding, last, append_limit, reasons, new_tb=placement)
            except LinkError:
                reasons["relocation_unavailable"] += 1
                continue
            if emitted is None:
                continue
            record, body = emitted
            moved = ScRecord.from_bytes(record)
            if (moved.tb_offset != placement or moved.tc_offset - placement != u.tc_offset - u.tb_offset
                    or moved.end_offset > append_limit or moved.end_offset != moved.tc_offset + len(body)):
                raise ValueError(f"invalid relocated call placement for {u.uid}")
            cursor = round_up(moved.end_offset, TB_ALIGN)
            patched = tuple((fix.field_off, fix.width) for fix in u.reloc.fixups)
            moved_sites += 1
        record, body = emitted
        outputs[-1] = replace(linked, record=record, body=body, new_tb_offset=placement, patched=patched)
        rows.append((u.uid, last.vaddr, target, tail.off, sha256_id(record + body)))
    link.units = tuple(outputs)
    setattr(link, slot_attr, len(rows))
    if rows and link.ext is not None:
        link.ext = replace(link.ext, checksum=None, artifact_id8=_artifact_id8(link.ext, link.units, link.variants))
    return {**({"relocated_public_sites": moved_sites} if append_packed else {}),
            "affected": sorted(r[0] for r in rows), "public_sites": len(rows),
            "runtime_witness": binding.witness, "refusals": dict(sorted((+reasons).items())),
            "edit_digest": sha256_id(canonical_json(rows))}


def _guarded_source_reason(u, tail, binding, insn, kind, target, refusals):
    memory = getattr(binding, "specialization", None)
    if memory and (u.ldst or kind in ("fp_call", "conditional", "spill_call")):
        from .memory_bl import _io_entry, _refusal
        fp = any(h.func in (binding.fp_helpers or {}) for h in u.bindings.helpers)
        if kind == "fp_call" and not fp:
            return "unproved_fp_helper"
        if kind == "ram_call" and (len(u.ldst) != 1 or not u.ldst[0].is_ld):
            return "not_single_load"
        if not u.key.cflags & CF_USE_ICOUNT:
            entry = _io_entry(u, binding.lookup.layout)
            if entry is None or u.code[entry + 3] != 0:
                return "io_recovery_needs_closed_entry"
        return _refusal(u, tail, binding, insn,
                        link_register=kind in ("memory_call", "ram_call", "fp_call", "spill_call"),
                        conditional=kind == "conditional", fp=kind in ("fp_call", "spill_call") and fp,
                        spills=kind == "spill_call")
    if kind in ("memory_call", "ram_call", "fp_call", "spill_call"):
        return "no_matching_helper_or_memory_access"
    if not _unit_edits(u, binding.lookup, refusals, full_key_only=True):
        return "unproved_source_key"
    lr = (insn.vaddr + insn.size) | 1 if kind == "call" else None
    if not _prove_exit_values(u, tail, binding, target, lr, entry_relative=True):
        return "unproved_exit_stores"
    return None


class GuardedStaticIndex:
    """Immutable layout facts shared by guarded passes until the next link."""

    def __init__(self, source, linked):
        self.source = source
        self.linked = linked
        self.destinations = firmware_compatibility_index(source.units())
        self.records = {row.uid: ScRecord.from_bytes(row.record) for row in linked.units}
        self.private = _private_sources(linked)
        self.external = _external_arena_targets(source, link=linked)


def _free_guarded_slots(plan, linked):
    from .formats.layouts import SC_CODE_OFFSET
    from .formats.sc_semantic import COMPOSED_DIR_OFFSET, ext_slot_capacity

    pending = sum(len(spec.targets) for exits in plan.grow.values() for spec in exits)
    limit = COMPOSED_DIR_OFFSET if linked.firmware_regions else SC_CODE_OFFSET
    links = len(linked.ext.links) if linked.ext else 0
    return max(0, ext_slot_capacity(len(linked.variants), links, limit=limit) - pending)


def _guarded_lookup_hits(candidates, plan, index, profile):
    hits = {}
    for uid in candidates:
        u = index.source.unit(uid)
        exit_spec, = plan.grow[uid]
        target, = exit_spec.targets
        dest, = index.destinations[target.vaddr, u.key.flags, u.key.cs_base, u.key.cflags]
        count = profile.edge_count(uid, dest, "steady", ("lookup_hit",))
        if not count.exact:
            return {}
        hits[uid] = count.value
    return hits


def rank_guarded_slots(initial, plan, index, profile, pass_rows):
    """Spend the remaining table slots across all newly proved GENERAL exits."""
    available = _free_guarded_slots(initial, index.linked)
    candidates = [uid for stats, _ in pass_rows.values() for uid in stats["affected"]]
    if len(candidates) <= available:
        return plan, False

    hits = _guarded_lookup_hits(candidates, plan, index, profile) if available else {}
    ranked = bool(hits)
    order = sorted(candidates, key=hits.__getitem__, reverse=True) if ranked else candidates
    kept = set(order[:available])
    grow = dict(plan.grow)
    for stats, _ in pass_rows.values():
        edits = []
        for uid in stats["affected"]:
            spec, = grow[uid]
            if uid in kept:
                edits.append((uid, spec.targets[0].vaddr, spec.tail_off))
            else:
                del grow[uid]
        refused = len(stats["affected"]) - len(edits)
        if refused:
            stats["refusals"]["extension_slot_capacity"] = refused
        stats.update(affected=[e[0] for e in edits], public_sites=len(edits),
                     edit_digest=sha256_id(canonical_json(edits)))
        if ranked:
            stats.update(slot_profile_id=profile.profile.profile_id,
                         selected_steady_lookup_hits=sum(hits[e[0]] for e in edits))
    return replace(plan, grow=grow), ranked


def plan_guarded_static(plan, linked, binding, *, kind="call", index=None, defer_capacity=False):
    """Choose GENERAL slots in SCOPT. The existing cache loader owns invalidation."""
    from .guard import CS_M_FP_BITS, GuardError, GuardTarget, guard_key
    from .link import GuardedExitSpec, free_slots, tail_problem

    src = binding.source
    contract = getattr(binding, "specialization", None)
    if contract is not None and (contract.snapshot_id != src.snapshot_id or
                                 contract.runtime_signature != src.header.runtime_signature):
        raise ValueError("memory chaining requires a specialization for this SuperCache")
    if index is None:
        index = GuardedStaticIndex(src, linked)
    elif index.source is not src or index.linked is not linked:
        raise ValueError("guarded index belongs to a different snapshot or link")
    grow = dict(plan.grow)
    # Several passes can add exits before the next link. Count their pending
    # slots as well as the variants and links already in the fixed-size table.
    available = _free_guarded_slots(plan, linked)
    refusals = Counter()
    selected = []
    guest_kind = "call" if kind in ("ram_call", "memory_call", "spill_call") else kind
    for row in linked.units:
        u = src.unit(row.uid)
        insn = _guest_transfer(u, binding.image, src.header.target_page_bits, single=False, kind=guest_kind)
        if insn is None:
            continue
        if (u.uid in index.private or u.uid in grow or u.uid in plan.rewrites or row.moved or row.record != u.record
                or row.body != u.code + u.search):
            refusals["changed_or_private_source"] += 1
            continue
        pc = u.vaddrs[0]
        start = src.header.code_address + u.tc_offset
        idx = bisect_right(index.external, start)
        if (any(pc <= modifier < pc + u.guest_size for modifier in binding.pc_modifiers) or
                (idx < len(index.external) and index.external[idx] < start + len(row.body))):
            refusals["alternate_entry_or_modifier"] += 1
            continue
        tails = lookup_tails(u)
        if (len(tails) != 1 or tails[0].insn_idx != insn.index or not free_slots(u)
                or tail_problem(u, tails[0], src.header.code_address)):
            refusals["unmatched_lookup"] += 1
            continue
        tail = tails[0]
        target = u.static_exits[0].dest_vaddr
        if not _public_target(u, target, binding, index.destinations, index.records):
            refusals["no_compatible_public_target"] += 1
            continue
        problem = _guarded_source_reason(u, tail, binding, insn, kind, target, refusals)
        if problem:
            refusals[problem] += 1
            continue
        try:
            guard_key(u.key.flags, u.key.cs_base & ~CS_M_FP_BITS)
        except GuardError as exc:
            refusals[exc.reason] += 1
            continue
        if plan.register_slots and not defer_capacity and len(selected) >= available:
            refusals["extension_slot_capacity"] += 1
            continue
        slot = GuardTarget(target, free_slots(u)[0], "GENERAL", compact=True)
        grow[u.uid] = (GuardedExitSpec(tail.off, "static", (slot,), u.key.flags, u.key.cs_base,
                                       source_preserves_fp=True),)
        selected.append((u.uid, target, tail.off))
    return replace(plan, grow=grow), {
        "affected": [uid for uid, _, _ in selected], "public_sites": len(selected),
        "refusals": dict(refusals), "edit_digest": sha256_id(canonical_json(selected)),
        "mechanism": "registered_general_slot",
    }
