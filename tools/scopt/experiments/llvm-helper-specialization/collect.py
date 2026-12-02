#!/usr/bin/env python3
"""Collect literal scalar arguments from trusted, unmodified scopt-imported TCG TBs.

A site carries a fact only if a fully decoded, single-entry native basic block
defines that argument using a supported integer immediate or zero idiom. Full
register copies propagate it. Unknown operations, branch targets and calls kill
facts. Captured helper signatures supply integer/pointer distinctions. Registers
holding the CPU environment and all memory contents remain unknown.

The site count is only a weight from the matching profile. Per-site rows bind the
proof to machine-code identity and offsets; aggregate rows group exact constant
maps and are suitable inputs to an offline clone generator. Neither output
proves that a clone is equivalent, can be safely installed, or improves speed.
"""

import argparse
import collections
import hashlib
import json
from pathlib import Path

import capstone as cs
from elftools.elf.elffile import ELFFile
from scopt.analysis.helper_hot_loop import load_site_counts
from scopt.analysis.host_calls import _crosscheck
from scopt.decode.symbols import Maps, load_elf
from scopt.decode.x86 import decode_one
from scopt.formats.enums import SiteKind
from scopt.formats.scm_v1 import parse_scm
from scopt.importer.compiler_ir import read_compiler_ir

ABI_REGS = ("rdi", "rsi", "rdx", "rcx", "r8", "r9")
REGS = {}
for full, dword in zip(
    ("rax", "rbx", "rcx", "rdx", "rsi", "rdi", "rbp", "rsp"),
    ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp", "esp"),
):
    REGS[full] = (full, 64)
    REGS[dword] = (full, 32)
for n in range(8, 16):
    REGS[f"r{n}"] = (f"r{n}", 64)
    REGS[f"r{n}d"] = (f"r{n}", 32)
GROUPS = {}
MD = cs.Cs(cs.CS_ARCH_X86, cs.CS_MODE_64)
DETAIL = cs.Cs(cs.CS_ARCH_X86, cs.CS_MODE_64)
DETAIL.detail = True


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def arg_types(mask):
    # QEMU dh_typemask encodes the return first. Skip complex signatures entirely.
    if (mask & 7) not in (0, 2, 3, 4, 5, 6):
        return ()
    mask >>= 3
    types = []
    while mask:
        code = mask & 7
        if code not in (2, 3, 4, 5, 6) or len(types) == len(ABI_REGS):
            return ()
        types.append(code)
        mask >>= 3
    return tuple(types)


def update(facts, mnemonic, operands, off, relocated):
    """Transfer only literal definitions, zero idioms and full-width register copies."""
    operands = operands.split(", ")
    if len(operands) != 2 or operands[0] not in REGS or relocated:
        facts.clear()
        return
    dst, width = REGS[operands[0]]
    mask = (1 << width) - 1
    src = operands[1]
    if mnemonic == "xor" and operands[0] == src:
        facts[dst] = (0, (off,))
    elif mnemonic in ("mov", "movabs") and src in REGS:
        orig, src_width = REGS[src]
        if src_width == width and orig in facts:
            value, chain = facts[orig]
            facts[dst] = (value & mask, chain + (off,))
        else:
            facts.pop(dst, None)
    elif mnemonic in ("mov", "movabs") and (
        src.startswith(("0x", "-0x")) or src.lstrip("-").isdigit()
    ):
        facts[dst] = (int(src, 0) & mask, (off,))
    elif mnemonic in ("mov", "movabs"):
        # Reading memory gives the destination an unknown value, other registers survive.
        facts.pop(dst, None)
    else:
        # Includes every unsupported explicit/implicit clobber or partial-register write.
        facts.clear()


def literal_args(facts, types):
    vals, chains = {}, {}
    for i, (ty, reg) in enumerate(zip(types, ABI_REGS)):
        if ty == 6 or reg not in facts:
            continue
        val, chain = facts[reg]
        vals[str(i)] = val & ((1 << (32 if ty in (2, 3) else 64)) - 1)
        chains[str(i)] = list(chain)
    return vals, chains


def control_group(code, addr, size, mnemonic, base):
    # Group membership is stable for the limited canonical x86 encodings we accept.
    if mnemonic not in GROUPS:
        decoded = next(DETAIL.disasm(code[addr - base : addr - base + size], addr, 1))
        groups = set(decoded.groups)
        if cs.CS_GRP_CALL in groups:
            kind = "call"
        elif cs.CS_GRP_JUMP in groups:
            kind = "jump"
        elif groups.intersection(
            (cs.CS_GRP_RET, cs.CS_GRP_IRET, cs.CS_GRP_INT, cs.CS_GRP_BRANCH_RELATIVE)
        ):
            kind = "opaque"
        else:
            kind = "ordinary"
        GROUPS[mnemonic] = kind
    return GROUPS[mnemonic]


def boundaries(unit, base, insns):
    end = base + unit.ldst_end
    if not insns or insns[-1][0] + insns[-1][1] != end:
        return None
    starts = {row[0] for row in insns}
    labels = {base}
    sites = collections.defaultdict(list)
    for site in unit.sites:
        sites[base + site.insn_off].append(site)
    for addr, size, mnemonic, ops in insns:
        kind = control_group(unit.code, addr, size, mnemonic, base)
        if kind == "ordinary":
            continue
        if kind == "opaque":
            return None
        if ops.startswith("0x") or ops.isdecimal():
            target = int(ops, 0)
            if base <= target < end:
                if target not in starts:
                    return None
                labels.add(target)
        else:
            matching = sites[addr]
            if kind == "jump":
                # The producer's goto_ptr is a TB/public-entry transfer.
                if not (
                    mnemonic == "jmp"
                    and ops in REGS
                    and any(s.kind == SiteKind.GOTO_PTR for s in matching)
                ):
                    return None
            else:
                helper = [
                    s
                    for s in matching
                    if s.kind in (SiteKind.HELPER_CALL, SiteKind.LDST_HELPER_CALL)
                ]
                if len(helper) != 1 or base <= helper[0].value < base + len(unit.code):
                    return None
                decoded = decode_one(unit.code[addr - base : addr - base + size], addr)
                if not decoded or not _crosscheck(unit, helper[0], base, decoded)[0]:
                    return None
        labels.add(addr + size)
    return labels


def signatures(directory, meta, runtime, image):
    result = {}
    ambiguous = set()
    if not meta["capture"]["complete"] or meta["capture"]["problems"]:
        raise ValueError("incomplete importer capture")
    for entry in meta["capture"]["files"]:
        if Path(entry["name"]).name != entry["name"]:
            raise ValueError("invalid SCM filename")
        raw = (directory / entry["name"]).read_bytes()
        if digest(raw) != entry["sha256"]:
            raise ValueError("SCM hash differs")
        capture = parse_scm(raw)
        if not capture.clean or capture.rejected_chunks:
            raise ValueError("unclean or partially rejected capture")
        maps = [Maps.parse(m.text) for m in capture.maps if not m.truncated]
        if len(maps) != len(capture.maps) or not maps:
            raise ValueError("missing or truncated executable mapping")
        for info in capture.helpers.values():
            key = (info.name_str, info.func)
            # Only return signatures for functions whose observed address maps to the
            # same executable file location across every recorded process map.
            mapping_name = runtime["qemu_exe_stat"]["path"]
            map_offsets = set()
            for m in maps:
                row = m.find(info.func)
                if not row or row.path != mapping_name or not row.executable or "w" in row.perms:
                    break
                bias = m.load_bias(mapping_name, image)
                seg = image.segment_for(info.func - bias) if bias is not None else None
                if (
                    seg is None
                    or (seg.flags & 3) != 1
                    or row.offset + info.func - row.start
                    != seg.offset + info.func - bias - seg.vaddr
                ):
                    break
                map_offsets.add(info.func - bias)
            else:
                if len(map_offsets) != 1:
                    raise ValueError("inconsistent observed ELF symbol offsets")
                sig = (info.typemask, map_offsets.pop())
                if result.setdefault(key, sig) != sig:
                    raise ValueError("conflicting helper signature or address")
                continue
            ambiguous.add(key)
        del raw, capture
    return {key: value for key, value in result.items() if key not in ambiguous}


def symbols(path, runtime):
    if digest(path.read_bytes()) != runtime["qemu_sha256"]:
        raise ValueError("QEMU binary hash differs")
    with path.open("rb") as f:
        elf = ELFFile(f)
        if (
            elf.elfclass != 64
            or not elf.little_endian
            or elf["e_machine"] != "EM_X86_64"
            or elf["e_ident"]["EI_OSABI"] not in ("ELFOSABI_SYSV", "ELFOSABI_LINUX")
        ):
            raise ValueError("expected x86-64 System V host ELF")
    return load_elf(str(path))


def collect(directory, profile, qemu, out, profile_sha256=None):
    meta = json.loads((directory / "snapshot.json").read_text())
    snap = read_compiler_ir(directory / "compiler-ir.v1")
    if snap.snapshot_id != meta["snapshot_id"] or snap.firmware_regions:
        raise ValueError("expected original imported snapshot")
    image = symbols(qemu, snap.runtime)
    masks = signatures(directory, meta, snap.runtime, image)
    expected = digest(profile.read_bytes())
    counts = load_site_counts(profile, snap, profile_sha256 or expected)
    totals = collections.Counter()
    grouped = collections.defaultdict(lambda: [0, 0])
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "site-facts.jsonl.tmp"
    with tmp.open("w") as fh:
        for unit in snap.units():
            if (
                unit.meta_status != "ok"
                or not unit.reloc.relocatable
                or unit.splice_applied
                or unit.stub_start is not None
                or unit.inline_start is not None
            ):
                totals["units_without_admitted_original_code"] += 1
                continue
            bindings = {h.id: h for h in unit.bindings.helpers}
            candidates = {}
            for s in unit.sites:
                if s.kind != SiteKind.HELPER_CALL:
                    continue
                binding = bindings.get(s.aux)
                if (
                    not binding
                    or binding.module != Path(snap.runtime["qemu_exe_stat"]["path"]).name
                    or not binding.symbol
                    or binding.func != s.value
                    or not binding.name
                ):
                    continue
                signature = masks.get((binding.name, s.value))
                sym = image.symbol(binding.symbol)
                if not signature or not sym or sym.type != "STT_FUNC" or sym.value != signature[1]:
                    continue
                types = arg_types(signature[0])
                if not any(t != 6 for t in types):
                    continue
                if s.insn_off in candidates:
                    raise ValueError("duplicate native callsite")
                candidates[s.insn_off] = (s, binding, types)
            if not candidates:
                continue
            totals["potential_scalar_callsites"] += len(candidates)
            base = snap.header.code_address + unit.tc_offset
            insns = list(MD.disasm_lite(unit.code[: unit.ldst_end], base))
            labels = boundaries(unit, base, insns)
            if labels is None:
                totals["declined_unit_control_flow_sites"] += len(candidates)
                continue
            relocated = {
                i for f in unit.reloc.fixups for i in range(f.field_off, f.field_off + f.width)
            }
            # Absolute host pointers may be fixed to one address instead of carrying an applied fixup.
            anchored = {p.site for p in unit.bindings.unchecked_host_pointers}
            # Dedicated address-generating movi encodings are never scalar literals.
            address_defs = {
                s.insn_off
                for s in unit.sites
                if s.kind in (SiteKind.MOVI_EXIT_TB_PTR, SiteKind.MOVI_LDST_RA)
            }
            facts = {}
            for addr, size, mnemonic, ops in insns:
                off = addr - base
                if addr in labels:
                    facts.clear()
                if off in candidates:
                    site, binding, types = candidates[off]
                    decoded = decode_one(unit.code[off : off + size], addr)
                    if (
                        decoded
                        and decoded.is_call
                        and _crosscheck(unit, site, base, decoded)[0]
                        and not base <= site.value < base + len(unit.code)
                    ):
                        vals, chains = literal_args(facts, types)
                        if vals:
                            g = grouped[(binding.symbol, tuple(vals.items()))]
                            n = counts[(unit.uid, off)]
                            g[0] += 1
                            g[1] += n
                            totals["sites_with_proof"] += 1
                            totals["weighted_calls_with_proof"] += n
                            row = {
                                "helper": binding.symbol,
                                "constants": vals,
                                "site_calls": n,
                                "unit": unit.uid,
                                "call_off": off,
                                "definition_offsets": chains,
                                "code_sha256": digest(unit.code),
                                "tcg_typemask": masks[(binding.name, site.value)][0],
                            }
                            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
                moved = (
                    off in address_defs
                    or off in anchored
                    or any(i in relocated or i in anchored for i in range(off, off + size))
                )
                update(facts, mnemonic, ops, off, moved)
    tmp.replace(out / "site-facts.jsonl")
    rows = [
        {"helper": s, "constants": dict(vals), "sites": n, "site_calls": c}
        for (s, vals), (n, c) in grouped.items()
    ]
    rows.sort(key=lambda r: (-r["site_calls"], r["helper"], sorted(r["constants"].items())))
    (out / "candidates.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    stats = dict(
        totals,
        unique_tuples=len(rows),
        snapshot_id=snap.snapshot_id,
        runtime_qemu_sha256=snap.runtime["qemu_sha256"],
        compiler_ir_sha256=digest((directory / "compiler-ir.v1").read_bytes()),
        capstone_version=cs.__version__,
        helper_profile_sha256=expected,
        total_profile_sites=len(counts),
        total_profile_calls=sum(counts.values()),
    )
    (out / "summary.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    for arg in ("snapshot", "profile", "qemu", "out"):
        ap.add_argument("--" + arg, type=Path, required=True)
    ap.add_argument("--profile-sha256", help="Optional sha256: digest from the optimizer receipt")
    a = ap.parse_args()
    collect(a.snapshot, a.profile, a.qemu, a.out, a.profile_sha256)
