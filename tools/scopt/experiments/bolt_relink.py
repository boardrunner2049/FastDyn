"""Bind BOLT's optimized x86 TB functions back to QEMU's recovery and chaining ABI."""

import tempfile
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from elftools.elf.elffile import ELFFile
from scopt.decode.search import GETPC_ADJ, decode_search, encode_search, is_pcrel
from scopt.decode.x86 import Insn, sweep, tiles
from scopt.formats.enums import SiteKind
from scopt.formats.sc_records import read_sc, structural_findings, write_sc
from scopt.link import arena_limit, round_up

MASK = (1 << 64) - 1
NOP_PAD = (b"", b"\x90", b"\x66\x90", b"\x0f\x1f\x00")


def chain_symbol(slot, index, targets):
    dest = targets.get((slot, index))
    # A self-chain is patched by QEMU just like any other mutable transfer.
    # An external symbol keeps BOLT from folding it into an internal loop.
    if dest is None or dest == slot:
        return f"sc_chain_{slot}_{index}", True
    return f"sc_public_{dest}", False


class Unsupported(ValueError):
    """The transformed function has no verified mapping to this QEMU record."""


def require(value, reason):
    if not value:
        raise Unsupported(reason)


def nop(i):
    return i.mnemonic == "nop" or i.raw == b"\x66\x90"


def condition(i):
    prefix = i.raw[0]
    if 0x70 <= prefix <= 0x7F:
        return prefix & 15
    if prefix == 15 and 0x80 <= i.raw[1] <= 0x8F:
        return i.raw[1] & 15
    raise Unsupported("unsupported conditional transfer")


@dataclass
class NativeOp:
    source: Insn
    optimized: Insn
    taken: int | None = None
    fall: int | None = None


def correspondence(body, code, base, symbols, targets):
    """Match both successors of every conditional, including loops and inverted tests.

    Follow transparent internal jumps and alignment NOPs on either side.
    The result uses optimized instruction order/encodings with explicit CFG edges.
    """
    original = {i.address: i for i in body.insns}
    decoded = sweep(code, base)
    require(tiles(decoded, base, base + len(code)), "BOLT code does not tile")
    output = {i.address: i for i in decoded}

    def site(off):
        return body.sites[off].kind if off in body.sites else None

    def resolve(table, addr, source=False):
        seen = set()
        while addr in table:
            ins = table[addr]
            if nop(ins):
                addr = ins.end
                continue
            if (
                ins.mnemonic != "jmp"
                or ins.branch_target not in table
                or (source and site(addr) == SiteKind.GOTO_TB)
            ):
                return addr
            require(addr not in seen, "empty jump cycle")
            seen.add(addr)
            addr = ins.branch_target
        raise Unsupported("unexpected end of control flow")

    matched, reverse = {}, {}
    pending = [(0, base)]
    while pending:
        a, b = pending.pop()
        a, b = resolve(original, a, True), resolve(output, b)
        if b in matched:
            require(matched[b].source.address == a, "merged distinct QEMU states")
            continue
        require(a not in reverse, "duplicated QEMU instruction")
        x, y = original[a], output[b]
        kind = site(a)
        node = NativeOp(x, y)
        matched[b], reverse[a] = node, b
        if kind == SiteKind.GOTO_TB:
            index = body.sites[a].aux
            symbol, _ = chain_symbol(body.unit.slot, index, targets)
            require(y.mnemonic == "jmp" and y.branch_target == symbols[symbol], "chaining marker")
            continue
        elif kind == SiteKind.GOTO_PTR:
            require(x.reg_target and y.mnemonic == "ret", "indirect transfer marker")
            continue
        elif kind in (SiteKind.EXIT_TB_RET_JMP, SiteKind.EXIT_TB_EPI_JMP):
            symbol = "sc_exit_" + SiteKind(kind).name
            require(y.mnemonic == "jmp" and y.branch_target == symbols[symbol], "QEMU exit marker")
            continue
        elif x.is_jcc:
            require(y.is_jcc, "conditional transfer lost")
            cx, cy = condition(x), condition(y)
            require(cx == cy or cx == cy ^ 1, "different branch condition")
            if cx == cy:
                xt, xf = x.branch_target, x.end
            else:
                xt, xf = x.end, x.branch_target
            node.taken = resolve(output, y.branch_target)
            node.fall = resolve(output, y.end)
            pending.extend(((xt, node.taken), (xf, node.fall)))
            continue
        elif x.rip_target is not None:
            symbol = f"sc_ref_{body.unit.slot}_{a}"
            require(
                y.rip_target == symbols[symbol]
                and x.disp_size == y.disp_size == 4
                and x.raw[: x.disp_offset] == y.raw[: y.disp_offset]
                and x.raw[x.disp_offset + 4 :] == y.raw[y.disp_offset + 4 :],
                "changed RIP operand",
            )
        else:
            require(
                x.raw == y.raw
                or (x.mnemonic, x.op_str, x.op_sizes) == (y.mnemonic, y.op_str, y.op_sizes),
                "changed operation or operands",
            )
        node.fall = resolve(output, y.end)
        pending.append((x.end, node.fall))
    require(resolve(output, base) == min(matched), "entry moved inside function")
    # Chaining is a mutable nonreturning tail jump. Restore its cold reset
    # entry as a separate path, attributed to the original guest instruction.
    # The captured x86 reset ABI is lea descriptor+slot; jmp tcg_tbret_addr.
    for addr, node in list(matched.items()):
        a = node.source.address
        if site(a) != SiteKind.GOTO_TB:
            continue
        idx = body.sites[a].aux
        reset = body.unit.record.jmp_reset_offset[idx]
        first = original[reset]
        last = original[first.end]
        require(
            site(reset) == SiteKind.MOVI_EXIT_TB_PTR
            and body.sites[reset].aux == idx
            and site(first.end) == SiteKind.EXIT_TB_RET_JMP,
            "unrecognized cold reset",
        )
        require(reset not in reverse and first.end not in reverse, "shared reset stub")
        ra = base + len(code) + reset
        matched[ra] = NativeOp(first, first, fall=ra + first.size)
        matched[ra + first.size] = NativeOp(last, last)
        reverse[reset], reverse[first.end] = ra, ra + first.size
        node.fall = ra
    return matched, reverse, lambda off: resolve(original, off, True)


def verify_native(code, tc, starts, nodes, jumps, body, ends, new_ends, bindings):
    """Decode the bytes QEMU will run and check both edges and relocation operands."""
    decoded = sweep(code, tc)
    require(tiles(decoded, tc, tc + len(code)), "materialized code does not tile")
    op = {i.address: i for i in decoded}

    def after(pc):
        while pc in op and nop(op[pc]):
            pc = op[pc].end
        return pc

    for a, node in nodes.items():
        x = node.source
        emitted = op[tc + starts[a]]
        site = body.sites.get(x.address)
        kind = site.kind if site else None
        if node.taken is not None:
            require(
                emitted.is_jcc
                and condition(emitted) == condition(node.optimized)
                and emitted.branch_target == tc + starts[node.taken],
                "materialized conditional",
            )
        elif kind == SiteKind.GOTO_TB:
            require(
                emitted.raw[:1] == b"\xe9"
                and (emitted.address + 1) % 4 == 0
                and emitted.branch_target == tc + starts[node.fall],
                "materialized chaining slot",
            )
        elif kind == SiteKind.GOTO_PTR:
            require(emitted.raw == x.raw, "materialized indirect exit")
        elif kind in (SiteKind.EXIT_TB_RET_JMP, SiteKind.EXIT_TB_EPI_JMP):
            require(emitted.branch_target == site.value, "materialized runtime exit")
        elif x.rip_target is not None:
            require(emitted.rip_target == bindings[a], "materialized RIP target")
        else:
            require(emitted.raw == node.optimized.raw, "materialized operation")
        if node.fall is not None and kind != SiteKind.GOTO_TB:
            fall = emitted.end
            if a in jumps:
                bridge = op[fall]
                require(bridge.mnemonic == "jmp", "missing fall-through bridge")
                fall = bridge.branch_target
            require(after(fall) == tc + starts[node.fall], "materialized fall-through")
        require(
            bisect_right(ends, x.address) == bisect_right(new_ends, emitted.address - tc),
            "materialized instruction has different guest recovery row",
        )


def materialize(body, code, base, symbols, targets, arena, tc_off):
    u, t = body.unit, body.tb
    rec = u.record
    ins, reverse, resolve_old = correspondence(body, code, base, symbols, targets)
    rows = decode_search(u.search, rec.icount, is_pcrel(rec.cflags), pc=rec.pc)
    require(not any(u.search[rows.nbytes :]), "unrecognized search data")
    ends = [r.host_end for r in rows]
    require(ends == sorted(ends) and len(ends) > 0, "invalid source search table")
    # The QEMU ABI admits exactly one contiguous search interval per guest
    # instruction. Keep BOLT's preferred order inside each such interval.
    group = {a: bisect_right(ends, n.source.address) for a, n in ins.items()}
    order = sorted(ins, key=lambda a: (group[a], a))
    require(order[0] == min(ins), "entry outside first guest instruction")
    next_op = dict(zip(order, order[1:] + [None]))
    tc = arena + tc_off
    desc = tc - (rec.tc_offset - rec.tb_offset)
    old_tc = arena + rec.tc_offset
    long = set()

    def plan():
        pc, starts, pads, jumps = 0, {}, {}, {}
        for a in order:
            n = ins[a]
            k = body.sites.get(n.source.address)
            kind = k.kind if k else None
            pad = (-(tc + pc + 1)) % 4 if kind == SiteKind.GOTO_TB else 0
            pads[a] = pad
            pc += pad
            starts[a] = pc
            if n.taken is not None:
                pc += 6 if (a, "cc") in long else 2
            elif kind == SiteKind.GOTO_PTR:
                pc += n.source.size
            elif kind in (SiteKind.GOTO_TB, SiteKind.EXIT_TB_RET_JMP, SiteKind.EXIT_TB_EPI_JMP):
                pc += 5
            else:
                pc += n.optimized.size
            if kind != SiteKind.GOTO_TB and n.fall is not None and n.fall != next_op[a]:
                jumps[a] = pc
                pc += 5 if (a, "fall") in long else 2
        return pc, starts, pads, jumps

    while True:
        size, starts, pads, jumps = plan()
        growth = set()
        for a in order:
            n = ins[a]
            if n.taken is not None and not -128 <= starts[n.taken] - starts[a] - 2 <= 127:
                growth.add((a, "cc"))
            if a in jumps and not -128 <= starts[n.fall] - jumps[a] - 2 <= 127:
                growth.add((a, "fall"))
        if growth <= long:
            break
        long.update(growth)

    pool_start = t.pool_start_or_none
    pool_new = size
    if pool_start is not None:
        # tcg_out_pool_finalize aligns to the widest constant in host words.
        require(
            t.pool and all(p.nlong > 0 and p.nlong & (p.nlong - 1) == 0 for p in t.pool),
            "unclassified constant alignment",
        )
        alignment = 8 * max(p.nlong for p in t.pool)
        pool_new += (old_tc + pool_start - tc - size) % alignment
    code_out = bytearray()
    fields = [0xFFFF, 0xFFFF]
    resets = fields.copy()
    group_ends = [0] * (len(rows) + 1)
    ra_checks = []
    bindings = {}

    def branch(raw, dst, width):
        end = len(code_out) + len(raw) + width
        code_out.extend(raw + (dst - end).to_bytes(width, "little", signed=True))

    for a in order:
        n = ins[a]
        x, y = n.source, n.optimized
        s = body.sites.get(x.address)
        kind = s.kind if s else None
        code_out.extend(NOP_PAD[pads[a]])
        assert len(code_out) == starts[a]
        if n.taken is not None:
            cc = condition(y)
            big = (a, "cc") in long
            branch(
                bytes((15, 128 + cc)) if big else bytes((112 + cc,)), starts[n.taken], 4 if big else 1
            )
        elif kind == SiteKind.GOTO_TB:
            # The cold reset path can move; it is independently reached by QEMU.
            idx = s.aux
            require(fields[idx] == 0xFFFF, "repeated chain site")
            fields[idx], resets[idx] = starts[a] + 1, starts[n.fall]
            branch(b"\xe9", resets[idx], 4)
        elif kind == SiteKind.GOTO_PTR:
            code_out.extend(x.raw)
        elif kind in (SiteKind.EXIT_TB_RET_JMP, SiteKind.EXIT_TB_EPI_JMP):
            require((old_tc + x.branch_target) & MASK == s.value, "invalid exit relocation")
            branch(b"\xe9", s.value - tc, 4)
        elif x.rip_target is not None:
            dst = (old_tc + x.rip_target) & MASK
            if kind == SiteKind.MOVI_EXIT_TB_PTR:
                require(dst == arena + rec.tb_offset + s.aux, "invalid descriptor relocation")
                dst = desc + s.aux
            elif kind == SiteKind.MOVI_LDST_RA:
                old_ra = dst - old_tc
                dst = tc + starts[reverse[resolve_old(old_ra)]]
                ra_checks.append((old_ra, dst - tc))
            else:
                require(
                    pool_start is not None and pool_start <= dst - old_tc < len(u.code),
                    "reference outside the bound literal pool",
                )
                dst = tc + pool_new + dst - old_tc - pool_start
            bindings[a] = dst
            raw = bytearray(y.raw)
            disp = dst - (tc + starts[a] + y.size)
            raw[y.disp_offset : y.disp_offset + 4] = disp.to_bytes(4, "little", signed=True)
            code_out.extend(raw)
        else:
            code_out.extend(y.raw)
        if a in jumps:
            assert len(code_out) == jumps[a]
            big = (a, "fall") in long
            branch(b"\xe9" if big else b"\xeb", starts[n.fall], 4 if big else 1)
        group_ends[group[a]] = len(code_out)
    assert len(code_out) == size
    if pool_start is not None:
        code_out.extend(bytes(pool_new - size) + u.code[pool_start:])
    for idx, old_field in enumerate(rec.jmp_insn_offset):
        require((old_field == 0xFFFF) == (fields[idx] == 0xFFFF), "missing chaining slot")
    for idx in range(1, len(rows)):
        group_ends[idx] = max(group_ends[idx], group_ends[idx - 1])
    new_ends = group_ends[: len(rows)]
    # GETPC_ADJ is applied to helper return PCs, including explicit slow-path RAs.
    for old, new in ra_checks + [
        (n.source.end, starts[a] + n.optimized.size) for a, n in ins.items() if n.source.is_call
    ]:
        require(
            bisect_right(ends, old - GETPC_ADJ) == bisect_right(new_ends, new - GETPC_ADJ),
            "helper return changes guest recovery state",
        )
    verify_native(bytes(code_out[:size]), tc, starts, ins, jumps, body, ends, new_ends, bindings)
    search = encode_search(
        [(r.words, end) for r, end in zip(rows, new_ends, strict=True)], is_pcrel(rec.cflags), pc=rec.pc
    )
    search += bytes((-(tc_off + len(code_out) + len(search))) % 16)
    result = rec.replace(
        tc_offset=tc_off,
        tb_offset=desc - arena,
        tc_size=len(code_out),
        end_offset=tc_off + len(code_out) + len(search),
        jmp_insn_offset=tuple(fields),
        jmp_reset_offset=tuple(resets),
    )
    require(all(v == 0xFFFF or v < 0xFFFF for v in fields + resets), "chain offset overflow")
    # Exclude reset thunks that only exist in the live ABI. Compare each
    # remaining operation by provenance, independently of branch encoding.
    native_order = [a for a in order if a < base + len(code)]
    bolt_order = sorted(native_order)
    source_order = sorted(native_order, key=lambda a: ins[a].source.address)
    layout = {
        "preserved_bolt_operation_order": native_order == bolt_order,
        "bolt_reordered_operations": bolt_order != source_order,
        "deployed_reordered_operations": native_order != source_order,
    }
    return result.to_bytes(fix_checksum=True), bytes(code_out) + search, layout


def read_elf(path, bodies):
    with Path(path).open("rb") as stream:
        binary = ELFFile(stream)
        syms = {s.name: s for s in binary.get_section_by_name(".symtab").iter_symbols()}
        out = {}
        for b in bodies:
            s = syms[b.name]
            sec = binary.get_section(s["st_shndx"])
            base = s["st_value"]
            stream.seek(sec["sh_offset"] + base - sec["sh_addr"])
            out[b.unit.slot] = (stream.read(s["st_size"]), base)
        return out, {k: v["st_value"] for k, v in syms.items()}


def relink(sc, bodies, elf, targets, destination, *, order_functions=True):
    optimized, symbols = read_elf(elf, bodies)
    arena = sc.header.code_address
    pinned, reasons = [], Counter()
    eligible = []
    layout_counts = Counter()
    for b in bodies:
        slot = b.unit.slot
        try:
            require(not b.pinned, "source relocation refused: " + ", ".join(b.pinned))
            materialize(b, *optimized[slot], symbols, targets, arena, b.unit.record.tc_offset)
        except Unsupported as exc:
            reasons[str(exc)] += 1
            pinned.append(b)
        else:
            eligible.append(b)
    holes = sorted((b.unit.record.tb_offset, b.unit.record.end_offset) for b in pinned)
    parts = {b.unit.slot: (b.unit.record_bytes, b.unit.body) for b in pinned}
    order = sorted(eligible, key=lambda b: optimized[b.unit.slot][1]) if order_functions else eligible
    cursor = round_up(sc.header.prologue_end, 64)
    for b in order:
        old = b.unit.record
        while True:
            tc = cursor + old.tc_offset - old.tb_offset
            record, body, layout = materialize(b, *optimized[b.unit.slot], symbols, targets, arena, tc)
            end = tc + len(body)
            if holes and holes[0][0] < end:
                cursor = max(cursor, round_up(holes.pop(0)[1], 64))
                continue
            break
        require(end < arena_limit(sc.header), "output arena overflow")
        parts[b.unit.slot] = (record, body)
        layout_counts.update(layout)
        cursor = round_up(end, 64)
    if destination.exists():
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        candidate = Path(temp) / "candidate.sc"
        write_sc(candidate, sc.header, (parts[b.unit.slot] for b in bodies))
        checked = read_sc(candidate, strict=True)
        if structural_findings(checked) or any(
            (u.record_bytes, u.body) != parts[u.slot] for u in checked.units()
        ):
            raise ValueError("cache failed structural or byte-for-byte readback")
        destination.hardlink_to(candidate)
    return {
        "imported": len(eligible),
        "fallback": dict(reasons),
        "layout_counts": dict(layout_counts),
        "imported_slots": [b.unit.slot for b in eligible],
    }
