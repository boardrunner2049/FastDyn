"""Plan same-size successor rewrites conditional on taking one captured native edge."""

from collections import defaultdict
from hashlib import sha256

from capstone import x86 as X
from hostsym.solver import equivalent

from ..formats.sc_records import ScRecord
from ..graph import ONE_SHOT_CFLAGS, StaticTargets, static_edges
from ..passes._b3util import REG32, nops
from ..validate_sym.equiv import check_native_successor, native_exit_states
from ..validate_sym.program import patched, program_of, world_of
from ..validate_sym.state import State, lo
from .hconst import decode_one
from .helper_effects import effects_for_layout
from .hostops import OpKind, build_hostops, reg_family
from .obs_contract import D1_FIELDS
from .pc_update import recorded_targets
from .syncdead import b4_pair_allowed, b4_pair_anchors, nop_bytes


def _destination(snapshot, src, slot, static_targets=None):
    bits = snapshot.header.target_page_bits
    edges = static_targets.edges(src, bits) if static_targets is not None else static_edges(snapshot, src, bits)
    rows = [e for e in edges
            if e["exit"]["kind"] == "goto_tb" and e["exit"].get("slot") == slot]
    if len(rows) != 1 or rows[0]["resolution"] != "candidates_unique":
        raise ValueError("no unique captured destination for this native slot")
    row, = rows
    dst = snapshot.unit(row["candidates"][0])
    target = int(row["dest_vaddr"], 16)
    a, b = src.key, dst.key
    if (a.cflags & ONE_SHOT_CFLAGS or (a.cflags, a.flags, a.cs_base) != (b.cflags, b.flags, b.cs_base)
            or a.page_addr1 is not None or b.page_addr1 is not None
            or a.page_addr0 >> bits != b.page_addr0 >> bits
            or dst.vaddrs != (target,) or len(src.vaddrs) != 1 or src.vaddrs[0] >> bits != target >> bits):
        raise ValueError("ambiguous translation context or cross-page destination")
    if any(u.meta_status != "ok" or not u.reloc.relocatable or u.native_fragments
           or u.stub_start is not None or u.splice_applied for u in (src, dst)):
        raise ValueError("edge requires ordinary relocatable units with complete metadata")
    exits = [x for x in src.static_exits if x.slot == slot]
    if len(exits) != 1 or not exits[0].direct or exits[0].dest_vaddr != target:
        raise ValueError("static exit disagrees with destination")
    return dst


def _register_move(src, dst, size):
    s, d = REG32[src], REG32[dst]
    rex = 0x40 | ((s >> 3) << 2) | (d >> 3)
    move = (bytes([rex]) if rex != 0x40 else b"") + bytes([0x89, 0xc0 | (s & 7) << 3 | (d & 7)])
    return move + nops(size - len(move)) if len(move) <= size else None


def _proposals(unit, host, samples, code_address, targets):
    base = code_address + unit.tc_offset
    anchors = b4_pair_anchors(unit, code_address)

    def matches(off, reg, value):
        for field_value, regs, conditions in samples[off]:
            expected = value if reg is None else lo(4, regs[reg])
            current = lo(4, field_value)
            if current == expected:
                continue
            # Equality of low words can hold for all inputs even when a
            # branch predicate contains an opaque guest load.
            if equivalent(current, expected, 4, conditions) is not True:
                if not conditions or equivalent(current, expected, 4) is not True:
                    return False
        return True

    for op in host.ops:
        if (op.off not in samples or op.block != "insn"
                or op.log is not None or op.sites or len(op.env) != 1
                or not b4_pair_allowed(unit, op.off, op.end, anchors)
                or any(base + off in targets for off in range(op.off, op.end))
                or any(op.off < f.field_off + f.width and f.field_off < op.end for f in unit.reloc.fixups)):
            continue
        field, = op.env
        if field.region != "env" or not field.exact or field.width != 4:
            continue
        ci = decode_one(unit.code, op.off, op.size)
        if (ci is None or ci.size != op.size or ci.mnemonic != "mov" or any(ci.prefix)
                or ci.addr_size != 8 or len(ci.operands) != 2):
            continue
        store = op.kind != OpKind.ENV_LOAD
        mem, operand = ci.operands if store else reversed(ci.operands)
        if (mem.type != X.X86_OP_MEM or mem.size != 4 or mem.mem.base != X.X86_REG_RBP
                or mem.mem.index or mem.mem.segment or mem.mem.disp != field.disp):
            continue
        if store:
            if field.field not in D1_FIELDS:
                continue
            if operand.type == X.X86_OP_IMM and matches(op.off, None, operand.imm & 0xffffffff):
                yield op, "redundant-store", None, nop_bytes(op.size)
            if operand.type == X.X86_OP_REG and ci.reg_name(operand.reg) in REG32:
                reg = ci.reg_name(operand.reg)
                if reg not in ("esp", "ebp") and matches(op.off, reg_family(reg)[0], None):
                    yield op, "redundant-store", reg, nop_bytes(op.size)
        elif field.field in (*D1_FIELDS, "regs[15]") and operand.type == X.X86_OP_REG:
            dst = ci.reg_name(operand.reg)
            if dst not in REG32 or dst in ("ebp", "esp"):
                continue
            for src in REG32:
                if src in ("esp", "ebp"):
                    continue
                move = _register_move(src, dst, op.size)
                if move is not None and matches(op.off, reg_family(src)[0], None):
                    if src == dst:
                        # The original 32-bit load also clears the upper half.
                        # Deleting it is a separate trial with a full live-out proof.
                        yield op, "redundant-load", src, nop_bytes(op.size)
                    yield op, "forward-register", src, move


def plan_native_edge(snapshot, uid, slot, layout, contract, max_trials=64, *, observed=None, targets=None, static_targets=None):
    """A conditional proof and byte edits at capture placement. Never installs a link."""
    doc = {"snapshot_id": snapshot.snapshot_id, "source": uid, "slot": slot,
           "envlayout_id": layout.envlayout_id, "contract_id": contract.contract_id,
           "helper_effect_table_id": effects_for_layout(layout).table_id,
           "entry_offset": 0, "accepted": [], "rejected": [], "truncated": False}
    if slot not in (0, 1) or max_trials < 1:
        raise ValueError("expected slot 0 or 1 and a positive trial limit")
    try:
        src = snapshot.unit(uid)
        dst = _destination(snapshot, src, slot, static_targets)
    except (KeyError, ValueError) as exc:
        return dict(doc, status="ineligible", detail=str(exc))
    if observed is not None and dst.uid != observed:
        return dict(doc, status="ineligible", detail="observed and captured destinations disagree")
    world = world_of(snapshot, layout)
    source, general = program_of(src, world), program_of(dst, world)
    record = ScRecord.from_bytes(src.record)
    field = record.jmp_insn_offset[slot]
    if (field < 1 or (source.base + field) % 4 or record.jmp_reset_offset[slot] != field + 4
            or source.goto_tb.get(field - 1) != slot or source.code[field - 1:field + 4] != b"\xe9" + bytes(4)):
        return dict(doc, status="ineligible", detail="source has no matching resettable native jump")
    doc.update(destination=dst.uid, source_hash=src.content_hash, destination_hash=dst.content_hash)
    states, failure = native_exit_states(source, slot, layout)
    if failure is not None:
        return dict(doc, status="unproved", proof=failure.to_json())
    host = build_hostops(dst, layout, world.code_address)
    if not host.ok:
        return dict(doc, status="ineligible", detail="successor host operations are pinned")
    words = {op.off: op.env[0].disp for op in host.ops
             if op.block == "insn" and len(op.env) == 1 and op.env[0].width == 4
             and op.kind in (OpKind.ENV_LOAD, OpKind.ENV_STORE_IMM, OpKind.ENV_STORE_REG)}
    samples = defaultdict(list)

    def observe(off, state):
        if off in words:
            samples[off].append((state.env.read(words[off], 4), state.regs.copy(), tuple(state.cond)))

    candidate = general
    proof = check_native_successor(states, general, candidate, contract, layout=layout, observe_general=observe)
    if not proof.ok:
        return dict(doc, status="unproved", proof=proof.to_json())
    done = set()
    if targets is None:
        targets = recorded_targets(snapshot)
    for op, kind, reg, data in _proposals(dst, host, samples, world.code_address, targets):
        if op.off in done:
            continue
        if len(doc["accepted"]) + len(doc["rejected"]) >= max_trials:
            doc["truncated"] = True
            break
        trial = patched(candidate, [(op.off, data)])
        result = check_native_successor(states, general, trial, contract, layout=layout)
        row = {"offset": op.off, "kind": kind, "field": op.env[0].field, "register": reg,
               "original": general.code[op.off:op.end].hex(), "replacement": data.hex()}
        if result.ok:
            proof, candidate = result, trial
            doc["accepted"].append(row)
            done.add(op.off)
        else:
            doc["rejected"].append(dict(row, proof=result.to_json()))
    if done:
        # Classify the cumulative edits independently. A full-entry proof can
        # identify in-place candidates without charging a clone to this edge.
        doc["arbitrary_entry"] = check_native_successor((State.initial(),), general, candidate,
                                                        contract, layout=layout).to_json()
    return dict(doc, status="checked", incoming_paths=len(states), proof=proof.to_json(),
                candidate_sha256=sha256(candidate.code).hexdigest())


def ranked_native_slots(edges, phase_id):
    """Rank ordinary dispatches. Flagged transitions (e.g. IRQ arrivals) are outside the native edge."""
    groups = {}
    for edge in edges:
        if (edge["phase"] != phase_id or edge["kind"] not in ("chain0", "chain1")
                or edge["src"] is None or edge.get("flags")):
            continue
        key = edge["src"], int(edge["kind"][-1])
        groups.setdefault(key, []).append(edge)
    ranked = []
    for (uid, slot), rows in groups.items():
        dst = rows[0]["dst"]
        if dst is None or any(row["status"] != "exact" or row["dst"] != dst for row in rows):
            continue
        count = sum(row["count"] for row in rows)
        if count:
            ranked.append((count, uid, slot, dst))
    return sorted(ranked, key=lambda row: (-row[0], *row[1:]))


def plan_profile_edges(snapshot, profile, phase, limit, layout, contract, max_trials):
    from ..formats.profile_v1 import ProfileView

    view = ProfileView.open(profile, snapshot, phase=phase)
    if not view.same_snapshot:
        raise ValueError("native edge planning requires a profile of this snapshot")
    phase_id = profile.phase_id(phase)
    if phase_id is None or not profile.phase_reached(phase_id):
        raise ValueError(f"profile phase {phase!r} was not reached")
    ranked = ranked_native_slots(profile.edges, phase_id)
    targets = recorded_targets(snapshot)
    static_targets = StaticTargets(snapshot.units())
    reports = []
    for count, uid, slot, observed in ranked[:limit]:
        report = plan_native_edge(snapshot, uid, slot, layout, contract, max_trials, observed=observed,
                                  targets=targets, static_targets=static_targets)
        reports.append(dict(report, entries=count, observed=observed))
    return {"snapshot_id": snapshot.snapshot_id, "profile_id": profile.profile_id, "phase": phase,
            "ranked_slots": len(ranked), "ranked_entries": sum(row[0] for row in ranked),
            "examined_entries": sum(row["entries"] for row in reports), "edges": reports}
