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
import re
from contextlib import nullcontext
from functools import cache
from pathlib import Path

import capstone as cs
from elftools.elf.elffile import ELFFile
from scopt.analysis.helper_arguments import anchored_argument_definitions, recorded_call_entries
from scopt.analysis.helper_hot_loop import load_site_counts
from scopt.analysis.host_calls import _crosscheck
from scopt.decode.search import is_pcrel
from scopt.decode.symbols import Maps, load_elf
from scopt.decode.x86 import decode_one
from scopt.formats.enums import OpMarkKind, SiteKind
from scopt.formats.sc_records import ScRecord
from scopt.formats.supercache import SC7_TRUSTED_ENTRY_OFFSET
from scopt.formats.scm_v1 import parse_scm
from scopt.helper_spec import M3_REBUILD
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
    labels = {base + off for off in recorded_call_entries(unit, base) if 0 <= off < unit.ldst_end}
    if base + SC7_TRUSTED_ENTRY_OFFSET in starts:
        labels.add(base + SC7_TRUSTED_ENTRY_OFFSET)
    sites = collections.defaultdict(list)
    for site in unit.sites:
        sites[base + site.insn_off].append(site)
    for addr, size, mnemonic, ops in insns:
        kind = control_group(unit.code, addr, size, mnemonic, base)
        if kind == "ordinary":
            if mnemonic == "lea" and "rip" in ops:
                ins = next(DETAIL.disasm(unit.code[addr - base:addr - base + size], addr, 1))
                for op in ins.operands:
                    if op.type == cs.x86.X86_OP_MEM and op.mem.base == cs.x86.X86_REG_RIP:
                        target = addr + size + op.mem.disp
                        if base <= target < end:
                            labels.add(target)
            continue
        if kind == "opaque":
            return None
        if ops.startswith("0x") or ops.isdecimal():
            target = int(ops, 0)
            if base <= target < end:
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
    return labels if labels <= starts | {end} else None


def mapped_vaddr(maps, addr, path, image):
    """Require the mapping and the QEMU ELF to agree on the executable file offset."""
    mapping = maps.find(addr)
    if not mapping or mapping.path != path or not mapping.executable or "w" in mapping.perms:
        return None
    bias = maps.load_bias(path, image)
    seg = image.segment_for(addr - bias) if bias is not None else None
    if (seg and seg.flags & 3 == 1
            and mapping.offset + addr - mapping.start == seg.offset + addr - bias - seg.vaddr):
        return addr - bias
    return None


def signatures(directory, meta, runtime, image):
    result = {}
    ambiguous = set()
    process_maps = []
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
        process_maps.extend(maps)
        for info in capture.helpers.values():
            key = (info.name_str, info.func)
            # Only return signatures for functions whose observed address maps to the
            # same executable file location across every recorded process map.
            mapping_name = runtime["qemu_exe_stat"]["path"]
            map_offsets = set()
            for m in maps:
                offset = mapped_vaddr(m, info.func, mapping_name, image)
                if offset is None:
                    break
                map_offsets.add(offset)
            else:
                if len(map_offsets) != 1:
                    raise ValueError("inconsistent observed ELF symbol offsets")
                sig = (info.typemask, map_offsets.pop())
                if result.setdefault(key, sig) != sig:
                    raise ValueError("conflicting helper signature or address")
                continue
            ambiguous.add(key)
        del raw, capture
    return {key: value for key, value in result.items() if key not in ambiguous}, process_maps


def check_host_abi(stream):
    elf = ELFFile(stream)
    if (
        elf.elfclass != 64
        or not elf.little_endian
        or elf["e_machine"] != "EM_X86_64"
        or elf["e_ident"]["EI_OSABI"] not in ("ELFOSABI_SYSV", "ELFOSABI_LINUX")
    ):
        raise ValueError("expected x86-64 System V host ELF")


def symbols(path, runtime):
    if digest(path.read_bytes()) != runtime["qemu_sha256"]:
        raise ValueError("QEMU binary hash differs")
    with path.open("rb") as f:
        check_host_abi(f)
    return load_elf(str(path))


def scalar_signature(site, binding, module, masks, image, helper_model=None):
    if not binding or not binding.name or not binding.symbol:
        return None, (), "missing_helper_binding"
    if binding.module != module or binding.func != site.value:
        return None, (), "helper_target_mismatch"
    signature = masks.get((binding.name, site.value))
    if not signature:
        return None, (), "unverified_helper_signature"
    symbol = image.symbol(binding.symbol)
    if not symbol or symbol.type != "STT_FUNC" or symbol.value != signature[1]:
        return None, (), "unverified_elf_symbol"
    mask = signature[0]
    if binding.symbol.startswith("scopt_spec_helper_"):
        return mask, (), "already_specialized"
    if not re.fullmatch(r"helper_[A-Za-z_0-9]+", binding.symbol):
        return mask, (), "non_qemu_helper_symbol"
    types = arg_types(mask)
    if not types and (mask >> 3 or (mask & 7) not in (0, 2, 3, 4, 5, 6)):
        return mask, (), "unsupported_helper_signature"
    if helper_model == "cortex-m3" and binding.symbol == M3_REBUILD and mask == 6 << 3:
        return mask, types, None  # void(CPUARMState *), without scalar operands
    if not any(t != 6 for t in types):
        return mask, (), "no_scalar_integer_arguments"
    return mask, types, None


def prove_literals(unit, base, candidates, totals):
    """Populate only the validated scalar sites with local constant evidence."""
    model_sites = sum("model" in row for _, _, row in candidates.values())
    totals["potential_scalar_callsites"] += len(candidates) - model_sites
    if model_sites:
        totals["potential_model_callsites"] += model_sites
    insns = list(MD.disasm_lite(unit.code[:unit.ldst_end], base))
    labels = boundaries(unit, base, insns)
    anchored = anchored_argument_definitions(unit)
    if labels is None or anchored is None:
        totals["declined_unit_control_flow_sites"] += len(candidates)
        for _, _, row in candidates.values():
            row["reason"] = "unverified_unit_control_flow"
        return
    relocated = {i for f in unit.reloc.fixups for i in range(f.field_off, f.field_off + f.width)}
    address_defs = {s.insn_off for s in unit.sites
                    if s.kind in (SiteKind.MOVI_EXIT_TB_PTR, SiteKind.MOVI_LDST_RA)}
    # Every label starts with unknown registers. Only the instructions from
    # the last such boundary to a candidate can establish its argument values.
    block_start = 0
    for index, (addr, size, _, _) in enumerate(insns):
        if addr in labels:
            block_start = index
        off = addr - base
        if off not in candidates:
            continue
        site, types, row = candidates[off]
        decoded = decode_one(unit.code[off:off + size], addr)
        if (not decoded or not decoded.is_call or not _crosscheck(unit, site, base, decoded)[0]
                or base <= site.value < base + len(unit.code)):
            continue
        facts = {}
        for pc, width, mnemonic, ops in insns[block_start:index]:
            pos = pc - base
            moved = (pos in address_defs or pos in anchored
                     or any(i in relocated for i in range(pos, pos + width)))
            update(facts, mnemonic, ops, pos, moved)
        vals, chains = literal_args(facts, types)
        row["constants"] = vals
        row["definition_offsets"] = chains
        row["reason"] = None if vals or "model" in row else "no_proven_scalar_constant"


def unit_sites(unit, base, module, masks, image, inventory, symbol_for_address, totals, helper_model=None):
    """Enumerate annotated native call instructions, including ineligible sites in inventory mode."""
    unit_reason = None
    if unit.meta_status != "ok":
        unit_reason = "unit_metadata_unavailable"
    elif not unit.reloc.relocatable:
        unit_reason = "unit_not_relocatable"
    elif unit.splice_applied or unit.stub_start is not None or unit.inline_start is not None:
        unit_reason = "unit_has_transformed_code"
    if unit_reason:
        totals["units_without_admitted_original_code"] += 1
        if not inventory:
            return []

    helpers = {h.id: h for h in unit.bindings.helpers}
    annotated_offsets = collections.Counter(
        s.insn_off for s in unit.sites if s.kind in (SiteKind.HELPER_CALL, SiteKind.LDST_HELPER_CALL)
    ) if inventory else {}
    rows, candidates = [], {}
    for site in unit.sites:
        types, mask = (), None
        if site.kind == SiteKind.HELPER_CALL:
            kind = "helper_call"
            binding = helpers.get(site.aux)
            name = (binding.symbol or binding.name) if binding else None
            reason = unit_reason
            if reason is None:
                mask, types, reason = scalar_signature(site, binding, module, masks, image, helper_model)
        elif inventory and site.kind == SiteKind.LDST_HELPER_CALL:
            # The backend's slow path uses the LD/ST record index in aux, not a helper ID.
            kind, name, reason = "ldst_helper_call", None, "backend_ldst_slow_path"
        else:
            continue
        if annotated_offsets.get(site.insn_off, 0) > 1:
            reason, types = "ambiguous_callsite", ()
        if reason and not inventory:
            continue
        if inventory and not name:
            name = symbol_for_address(site.value)
        row = {"kind": kind, "helper": name, "call_off": site.insn_off,
               "constants": {}, "reason": reason, "tcg_typemask": mask}
        rows.append(row)
        if types:
            if site.insn_off in candidates:
                raise ValueError("duplicate native callsite")
            if helper_model == "cortex-m3" and name == M3_REBUILD and mask == 6 << 3:
                row["model"] = helper_model
            row["reason"] = "call_encoding_unverified"
            candidates[site.insn_off] = site, types, row
    if candidates:
        prove_literals(unit, base, candidates, totals)
    return sorted(rows, key=lambda row: row["call_off"])


def tb_context(unit):
    record = ScRecord.from_bytes(unit.record)
    return record.pc, record.cs_base, record.flags, record.cflags


def exact_selectors(unit, context, context_count):
    """Pair the emitted native call with its ordinal in the TCG call operation stream."""
    if unit.meta_status != "ok" or unit.splice_applied or unit.inline_start is not None or unit.stub_start is not None:
        return {}, "unit_lacks_original_call_metadata"
    if is_pcrel(context[3]):
        return {}, "pc_relative_tb"
    if context_count != 1:
        return {}, "ambiguous_tb_context"
    calls = sorted((s for s in unit.sites if s.kind == SiteKind.HELPER_CALL), key=lambda s: s.insn_off)
    call_offsets = {s.insn_off for s in calls}
    if len(call_offsets) != len(calls) or any(s.kind == SiteKind.LDST_HELPER_CALL and s.insn_off in call_offsets
                                             for s in unit.sites):
        return {}, "ambiguous_callsite"
    marks = [mark for mark in unit.opmarks if mark.kind == OpMarkKind.CALL]
    if len(calls) != len(marks):
        return {}, "call_opmark_count_mismatch"
    selectors = {}
    for ordinal, (site, mark) in enumerate(zip(calls, marks)):
        guest_insn = None if mark.insn_idx == 0xffffffff else mark.insn_idx
        if (mark.helper_id != site.aux or guest_insn != site.insn_idx or mark.host_off > site.insn_off
                or (ordinal + 1 < len(marks) and marks[ordinal + 1].host_off <= site.insn_off)):
            return {}, "call_opmark_mismatch"
        selectors[site.insn_off] = dict(pc=context[0], cs_base=context[1], flags=context[2],
                                        cflags=context[3], ordinal=ordinal)
    return selectors, None


def collect(directory, profile, qemu, out, profile_sha256=None, *, inventory=False, quiet=False, helper_model=None):
    if profile is None and (profile_sha256 or not inventory):
        raise ValueError("collection without a profile requires inventory mode and no profile hash")
    meta = json.loads((directory / "snapshot.json").read_text())
    snap = read_compiler_ir(directory / "compiler-ir.v1")
    if snap.snapshot_id != meta["snapshot_id"] or snap.firmware_regions:
        raise ValueError("expected original imported snapshot")
    if not snap.runtime or not snap.runtime.get("qemu_sha256") or not (
            snap.runtime.get("qemu_exe_stat") or {}).get("path"):
        raise ValueError("helper analysis requires an original snapshot imported with --runtime-identity")
    image = symbols(qemu, snap.runtime)
    masks, process_maps = signatures(directory, meta, snap.runtime, image)
    module_path = snap.runtime["qemu_exe_stat"]["path"]
    module = Path(module_path).name
    expected = digest(profile.read_bytes()) if profile is not None else None
    counts = load_site_counts(profile, snap, profile_sha256 or expected) if profile is not None else None

    @cache
    def symbol_for_address(address):
        offsets = {mapped_vaddr(m, address, module_path, image) for m in process_maps}
        if len(offsets) == 1 and None not in offsets:
            offset = offsets.pop()
            match = image.lookup(offset)
            if match and match[1] == 0:
                symbol = image.symbol(match[0])
                if symbol and symbol.type == "STT_FUNC" and symbol.value == offset:
                    return symbol.name
        return None

    totals = collections.Counter()
    grouped = collections.defaultdict(lambda: [0, 0])
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "site-facts.jsonl.tmp"
    inventory_tmp = out / "all-sites.jsonl.tmp"
    context_counts = collections.Counter(tb_context(unit) for unit in snap.units()) if inventory else None
    with tmp.open("w") as facts, (inventory_tmp.open("w") if inventory else nullcontext()) as sites:
        for unit in snap.units():
            rows = unit_sites(unit, snap.header.code_address + unit.tc_offset, module, masks, image,
                              inventory, symbol_for_address, totals, helper_model)
            if not rows:
                continue
            code_sha = digest(unit.code)
            if inventory:
                context = tb_context(unit)
                selectors, selector_reason = exact_selectors(unit, context, context_counts[context])
            for row in rows:
                off, helper, vals = row["call_off"], row["helper"], row["constants"]
                n = counts[(unit.uid, off)] if counts is not None and row["reason"] != "ambiguous_callsite" else None
                if inventory:
                    backend = row["kind"] == "ldst_helper_call"
                    item = {"snapshot_id": snap.snapshot_id, "unit": unit.uid, "call_off": off,
                            "kind": row["kind"], "helper": helper, "site_calls": n,
                            "code_sha256": code_sha, "constants": vals, "reason": row["reason"],
                            "selector": None if backend else selectors.get(off),
                            "selector_reason": "backend_ldst_slow_path" if backend else selector_reason}
                    if "model" in row:
                        item["model"] = row["model"]
                    if not backend and item["selector"] is None:
                        item["tb_context"] = dict(zip(("pc", "cs_base", "flags", "cflags"), context))
                    sites.write(json.dumps(item, separators=(",", ":")) + "\n")
                if vals or ("model" in row and row["reason"] is None):
                    g = grouped[(helper, tuple(vals.items()))]
                    g[0] += 1
                    totals["sites_with_proof"] += 1
                    fact = {"helper": helper, "constants": vals}
                    if "model" in row:
                        fact["model"] = row["model"]
                    if n is not None:
                        g[1] += n
                        totals["weighted_calls_with_proof"] += n
                        fact["site_calls"] = n
                    fact.update(unit=unit.uid, call_off=off, definition_offsets=row["definition_offsets"],
                                code_sha256=code_sha, tcg_typemask=row["tcg_typemask"])
                    facts.write(json.dumps(fact, separators=(",", ":")) + "\n")
    tmp.replace(out / "site-facts.jsonl")
    if inventory:
        inventory_tmp.replace(out / "all-sites.jsonl")
    rows = [
        {"helper": s, "constants": dict(vals), "sites": n,
         **({"model": helper_model} if not vals else {}), **({"site_calls": c} if counts is not None else {})}
        for (s, vals), (n, c) in grouped.items()
    ]
    rows.sort(key=lambda r: (-r.get("site_calls", 0), r["helper"], sorted(r["constants"].items())))
    (out / "candidates.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    stats = dict(
        totals,
        unique_tuples=len(rows),
        snapshot_id=snap.snapshot_id,
        runtime_qemu_sha256=snap.runtime["qemu_sha256"],
        compiler_ir_sha256=digest((directory / "compiler-ir.v1").read_bytes()),
        capstone_version=cs.__version__,
        helper_profile_sha256=expected,
        total_profile_sites=len(counts) if counts is not None else None,
        total_profile_calls=sum(counts.values()) if counts is not None else None,
    )
    (out / "summary.json").write_text(json.dumps(stats, indent=2) + "\n")
    if not quiet:
        print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    for arg in ("snapshot", "qemu", "out"):
        ap.add_argument("--" + arg, type=Path, required=True)
    ap.add_argument("--profile", type=Path, help="exact helper-site profile (optional with --inventory)")
    ap.add_argument("--inventory", action="store_true", help="include all annotated helper calls in all-sites.jsonl")
    ap.add_argument("--profile-sha256", help="Optional sha256: digest from the optimizer receipt")
    a = ap.parse_args()
    collect(a.snapshot, a.profile, a.qemu, a.out, a.profile_sha256, inventory=a.inventory)
