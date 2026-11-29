"""Profile and optimize an ordinary x86-64 SuperCache as a relocatable ELF.

Function heat is propagated over unambiguous captured static guest exits.
The host profile models TLB hits, the interrupt poll and guest backedges.
No execution samples or workload-specific addresses are inputs.
"""

import argparse
import json
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from scopt.canon import fnv1a64
from scopt.decode.x86 import Insn, sweep, tiles
from scopt.formats.enums import SiteKind
from scopt.formats.sc_records import ScUnit, read_sc
from scopt.formats.scm_v1 import ScmSite, TbChunk, read_scm
from scopt.importer.import_cache import import_snapshot

from .bolt_relink import chain_symbol, relink


@dataclass
class Body:
    unit: ScUnit
    tb: TbChunk
    insns: list[Insn]
    sites: dict[int, ScmSite]
    pinned: tuple[str, ...]

    @property
    def name(self):
        return f"sc_public_{self.unit.slot}"


def load(source, capture):
    sc = read_sc(source, strict=True)
    scm = read_scm(capture)
    if (
        sc.header.reserved
        or scm.incomplete
        or scm.rejected_chunks
        or not scm.run_info
        or scm.run_info.runtime_signature != sc.header.runtime_signature
        or scm.run_info.code_address != sc.header.code_address
    ):
        raise ValueError("requires a bound ordinary cache and complete capture")

    checked = import_snapshot(sc=str(source), scms=[str(capture)])
    eligibility = {}
    for unit in checked.snapshot.units():
        reasons = list(unit.reloc.reasons)
        if unit.meta_status != "ok" or not unit.reloc.relocatable:
            reasons.append("incomplete relocation metadata")
        if any(
            f.rule != "rel_minus_delta"
            or f.site_kind not in (SiteKind.EXIT_TB_RET_JMP, SiteKind.EXIT_TB_EPI_JMP)
            for f in unit.reloc.fixups
        ):
            reasons.append("unsupported absolute or external relocation")
        eligibility[unit.slot] = tuple(reasons)
    bodies = []
    for u in sc.units():
        t = scm.tbs[u.slot]
        if (
            t.record != u.record_bytes
            or t.code_fnv64 != fnv1a64(u.body)
            or t.code_size != len(u.code)
            or t.tb_chunk_version != 1
        ):
            raise ValueError(f"unsupported or stale TB {u.slot}")
        insns = sweep(u.code[: t.ldst_end], 0)
        if not tiles(insns, 0, t.ldst_end):
            raise ValueError(f"invalid instruction boundaries at TB {u.slot}")
        bodies.append(Body(u, t, insns, {s.insn_off: s for s in t.sites}, eligibility[u.slot]))
    return sc, bodies


def single_lookup(body):
    return (
        sum(e.slot == 0xFF for e in body.tb.static_exits) == 1
        and sum(s.kind == SiteKind.GOTO_PTR for s in body.sites.values()) == 1
    )


def guest_graph(bodies):
    by_guest = defaultdict(list)
    for b in bodies:
        r = b.unit.record
        by_guest[(b.tb.vaddr, r.cs_base, r.flags, r.cflags)].append(b.unit.slot)
    targets, edges = {}, {}
    for b in bodies:
        r = b.unit.record
        weights = {}
        known_lookup = single_lookup(b)
        for e in b.tb.static_exits:
            matches = by_guest[e.dest_vaddr, r.cs_base, r.flags, r.cflags]
            if (e.slot in (0, 1) or (e.slot == 0xFF and known_lookup)) and len(matches) == 1:
                targets[b.unit.slot, e.slot] = matches[0]
                weights[matches[0]] = weights.get(matches[0], 0) + (
                    4 if e.dest_vaddr <= b.tb.vaddr else 1
                )
        edges[b.unit.slot] = weights
    # Seed every captured TB equally. Discounting represents missing dynamic exits
    # and gives closed guest loops finite heat independent of capture order.
    heat = dict.fromkeys(edges, 1.0)
    for _ in range(48):
        nxt = dict.fromkeys(edges, 1.0)
        for slot, outgoing in edges.items():
            total = sum(outgoing.values())
            for dest, weight in outgoing.items():
                nxt[dest] += 0.9 * heat[slot] * weight / total
        heat = nxt
    return targets, heat


def branch_bias(body):
    """Weight guest backedges when each host arm reaches a known guest exit."""
    exits = {e.slot: e.dest_vaddr for e in body.tb.static_exits}
    outcome = {}
    known_lookup = single_lookup(body)
    for i in reversed(body.insns):
        s = body.sites.get(i.address)
        if s and s.kind == SiteKind.GOTO_TB:
            outcome[i.address] = exits.get(s.aux)
        elif s and s.kind == SiteKind.GOTO_PTR and known_lookup:
            outcome[i.address] = exits[0xFF]
        elif not i.is_jump:
            outcome[i.address] = outcome.get(i.end)
    bias = {}
    for i in body.insns:
        if i.is_jcc:
            left, right = outcome.get(i.branch_target), outcome.get(i.end)
            if left is not None and right is not None:
                a = 4 if left <= body.tb.vaddr else 1
                b = 4 if right <= body.tb.vaddr else 1
                bias[i.address] = a / (a + b)
    return bias


def bytes_asm(raw):
    return ".byte " + ",".join(map(str, raw))


def emit(bodies, work):
    targets, heat = guest_graph(bodies)
    data = set()
    extern = set()
    stats = Counter()
    profiles = {}
    incoming = defaultdict(Counter)
    with (work / "cache.S").open("w") as asm, (work / "heuristic.fdata").open("w") as profile:

        def line(s):
            print(s, file=asm)

        line(".text\n.globl _start\n.type _start,@function\n_start: ret\n.size _start,.-_start")
        for b in bodies:
            name, slot = b.name, b.unit.slot
            line(
                f'.section .text.tb{slot},"ax",@progbits\n.p2align 4\n.globl {name}\n.type {name},@function\n{name}:'
            )
            heat_count = round(1024 * heat[slot])
            chain_sites = {}
            bias = branch_bias(b)
            # A chained transfer ends the host path. QEMU enters the reset
            # stub only when the slot has no installed destination.
            branch_edges = {}
            for i in b.insns:
                off = i.address
                s = b.sites.get(off)
                kind = SiteKind(s.kind) if s else None
                line(f".L{slot}_{off}:")
                symbol = None
                raw = i.raw
                if kind == SiteKind.GOTO_TB:
                    dest = targets.get((slot, s.aux))
                    symbol, marker = chain_symbol(slot, s.aux, targets)
                    if marker:
                        extern.add(symbol)
                    else:
                        chain_sites[off] = dest
                    if raw != b"\xe9\0\0\0\0" or i.end != b.unit.record.jmp_reset_offset[s.aux]:
                        raise ValueError(f"unexpected chaining slot in {name}")
                    pos, width = 1, 4
                elif kind == SiteKind.GOTO_PTR and i.reg_target:
                    # Model this nonreturning transfer as a return of the same
                    # extent. Its provenance restores the precise register jump.
                    dest = targets.get((slot, 0xFF))
                    if dest is not None and dest != slot:
                        chain_sites[off] = dest
                    raw = b"\xc3" + bytes([0x90]) * (i.size - 1)
                elif i.branch_target is not None:
                    pos, width = i.imm_offset, i.imm_size
                    if 0 <= i.branch_target < b.tb.ldst_end:
                        symbol = f".L{slot}_{i.branch_target}"
                        if i.is_jcc:
                            if kind == SiteKind.LDST_FAST_JCC or off < b.tb.insn0_start:
                                taken = 1 / 1024
                            else:
                                taken = bias.get(off, 0.8 if i.branch_target <= off else 0.5)
                            branch_edges[off] = [(i.branch_target, taken), (i.end, 1 - taken)]
                        else:
                            branch_edges[off] = [(i.branch_target, 1)]
                    else:
                        symbol = f"sc_exit_{kind.name}" if kind else None
                        if kind not in (SiteKind.EXIT_TB_RET_JMP, SiteKind.EXIT_TB_EPI_JMP):
                            raise ValueError(f"unclassified external branch in {name}")
                        extern.add(symbol)
                elif i.rip_target is not None:
                    pos, width = i.disp_offset, i.disp_size
                    # BOLT sees symbolic references. The importer binds them to
                    # the QEMU arena, including slow-path return PCs and pools.
                    symbol = f"sc_ref_{slot}_{off}"
                    data.add(symbol)
                if symbol is None:
                    line(bytes_asm(raw))
                else:
                    if width not in (1, 4) or pos + width != len(raw):
                        raise ValueError(f"unsupported reference field in {name}")
                    line(bytes_asm(raw[:pos]))
                    directive = ".long" if width == 4 else ".byte"
                    line(f"{directive} {symbol} - . - {width}")
            line(f".size {name},.-{name}")
            leaders = {dst for arcs in branch_edges.values() for dst, _ in arcs}
            flow = {0: float(heat_count)}
            counts = Counter()
            instructions = {i.address: i for i in b.insns}
            # Most TBs are acyclic. Stop only the vanishing tail of a local
            # cycle; each run through straight-line code consumes one step.
            for _ in range(4 * len(instructions)):
                if not flow:
                    break
                nxt = defaultdict(float)
                for off, count in flow.items():
                    i = instructions[off]
                    arcs = branch_edges.get(off)
                    if arcs is None:
                        if off in chain_sites:
                            incoming[chain_sites[off]][slot, off] += count
                        if not i.is_jump:
                            nxt[i.end] += count
                            if i.end in leaders:
                                counts[off, i.end] += count
                        continue
                    for dest, p in arcs:
                        counts[off, dest] += count * p
                        nxt[dest] += count * p
                flow = {k: v for k, v in nxt.items() if v >= 0.01 and k in instructions}
            for (off, dst), count in sorted(counts.items()):
                print(f"1 {name} {off:x} 1 {name} {dst:x} 0 {round(count)}", file=profile)
            stats["internal_edges"] += len(counts)
            profiles[slot] = heat_count
        for slot, heat_count in profiles.items():
            # Balance outside entries and modeled cross-TB transfers so
            # BOLT sees each TB entry exactly once.
            arrivals = incoming[slot]
            scale = min(1, (heat_count - 1) / max(1, sum(arrivals.values())))
            modeled = 0
            for (src, off), count in arrivals.items():
                n = int(count * scale)
                if n:
                    print(f"1 sc_public_{src} {off:x} 1 sc_public_{slot} 0 0 {n}", file=profile)
                    modeled += n
            print(f"0 [unknown] 0 1 sc_public_{slot} 0 0 {heat_count - modeled}", file=profile)
        for symbol in sorted(extern):
            line(
                f".text\n.globl {symbol}\n.type {symbol},@function\n{symbol}: ret\n.size {symbol},.-{symbol}"
            )
        line(".data")
        for symbol in sorted(data):
            line(f".globl {symbol}\n{symbol}: .quad 0")
        line('.section .note.GNU-stack,"",@progbits')
    stats.update(
        public_tbs=len(bodies),
        resolved_guest_transfers=len(targets),
        static_lookup_transfers=sum(index == 0xFF for _, index in targets),
    )
    return stats


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("capture", type=Path)
    p.add_argument("work", type=Path)
    p.add_argument("--bolt", default="llvm-bolt")
    p.add_argument("--profile", choices=("heuristic", "none"), default="heuristic")
    p.add_argument("--function-order", choices=("cdsort", "capture"), default="cdsort")
    args = p.parse_args()
    sc, bodies = load(args.source, args.capture)
    w = args.work.resolve()
    w.mkdir(parents=True, exist_ok=False)
    stats = emit(bodies, w)
    subprocess.run(["as", "-o", "cache.o", "cache.S"], cwd=w, check=True)
    subprocess.run(["ld", "--emit-relocs", "-o", "cache.elf", "cache.o"], cwd=w, check=True)
    with (w / "bolt.log").open("w") as log:
        options = ["-data=heuristic.fdata"] if args.profile == "heuristic" else []
        # Holding capture order is a deployment control. Use the same profiled
        # BOLT output so that only the final inter-TB ordering differs.
        order = "cdsort" if args.profile == "heuristic" else "none"
        subprocess.run(
            [
                args.bolt,
                "cache.elf",
                "-o",
                "optimized.elf",
                *options,
                "--lite=0",
                "--reorder-blocks=ext-tsp",
                f"--reorder-functions={order}",
                "--split-functions=0",
                "--icf=none",
                "--simplify-conditional-tail-calls=0",
            ],
            cwd=w,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )

    replay = relink(
        sc,
        bodies,
        w / "optimized.elf",
        guest_graph(bodies)[0],
        w / "candidate.sc",
        order_functions=args.function_order == "cdsort",
    )
    report = dict(stats, profile=args.profile, function_order=args.function_order, **replay)
    (w / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "imported_slots"}))


if __name__ == "__main__":
    main()
