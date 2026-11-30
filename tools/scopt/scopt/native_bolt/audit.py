"""Count pass preconditions in linked code, including guard stubs beyond the pool."""

from collections import Counter
from hashlib import sha256
from pathlib import Path

import iced_x86 as ix

from scopt.formats.sc_records import ScRecord

from .instructions import F, K, M, R, pool_constant, regions_of_code


def resolve_symbols(executable, digest, targets, lookup):
    if not executable or len(lookup) != 1:
        return {}
    from elftools.elf.elffile import ELFFile

    path = Path(executable)
    if not path.is_file():
        return {}
    with path.open("rb") as stream:
        if "sha256:" + sha256(stream.read()).hexdigest() != digest:
            return {}
        stream.seek(0)
        symbols = ELFFile(stream).get_section_by_name(".symtab")
        if symbols is None:
            return {}
        funcs = {
            s["st_value"]: s.name
            for s in symbols.iter_symbols()
            if s["st_info"]["type"] == "STT_FUNC"
        }
    anchor = next((a for a, n in funcs.items() if n == "helper_lookup_tb_ptr"), None)
    if anchor is None:
        return {}
    bias = next(iter(lookup)) - anchor
    return {hex(t): funcs.get(t - bias) for t in targets if t is not None}


def audit(link, eff, runtime=None):
    totals = Counter()
    targets = Counter()
    rawgroups = Counter()
    normalized = Counter()
    stack = Counter()
    lookup = set()
    records = {u.uid: ScRecord.from_bytes(u.record) for u in link.units}

    def one(code, unit, tc, uid, member=None):
        ip = link.header.code_address + tc
        ops, starts, prot, _ = regions_of_code(unit, member, code, ip, records[uid])
        totals["main_and_slowpath_instructions"] += len(ops)
        if unit.stub_start is not None:
            stubs = list(
                ix.Decoder(64, code[unit.stub_start :], ip=ip + unit.stub_start)
            )
            ops.extend(stubs)
            starts.update((i.ip - ip, i) for i in stubs)
            totals["guard_instructions"] += len(stubs)
        totals["scanned_bodies"] += 1
        totals["bodies_with_pool"] += bool(unit.pool)
        totals["certified_splices"] += bool(unit.native_fragments)
        rawgroups[sha256(code).digest()] += 1
        buf = bytearray(code)
        for fix in unit.reloc.fixups:
            if 0 <= fix.field_off <= len(buf) - fix.width:
                buf[fix.field_off : fix.field_off + fix.width] = bytes(fix.width)
        normalized[sha256(buf).digest()] += 1
        prior = None
        for i in ops:
            if i.flow_control in (F.CALL, F.INDIRECT_CALL):
                val = (
                    i.near_branch_target
                    if i.flow_control == F.CALL
                    else pool_constant(i, code, ip, unit)
                )
                targets[val] += 1
                totals[
                    "bound_call_targets" if val is not None else "unresolved_calls"
                ] += 1
                if val is not None and -(1 << 31) <= val - i.next_ip < (1 << 31):
                    totals["rel32_reachable_calls"] += 1
            if i.flow_control == F.INDIRECT_BRANCH:
                totals["indirect_jumps"] += 1
                if i.op0_kind == K.MEMORY:
                    totals["memory_indirect_jumps"] += 1
                if (
                    prior
                    and prior.next_ip == i.ip
                    and prior.flow_control == F.INDIRECT_CALL
                    and i.op0_register == R.RAX
                ):
                    totals["jmp_rax_after_call"] += 1
                    val = pool_constant(prior, code, ip, unit)
                    if val is not None:
                        lookup.add(val)
            totals["native_ret"] += i.flow_control == F.RETURN
            if i.mnemonic in (M.PUSH, M.POP, M.ENTER, M.LEAVE):
                totals["stack_push_pop_enter_leave"] += 1
            if i.memory_base == R.RSP:
                stack[str(i).split()[0]] += 1
            if (
                i.mnemonic in (M.ADD, M.SUB, M.LEA)
                and i.op0_kind == K.REGISTER
                and i.op0_register == R.RSP
            ):
                totals["rsp_adjustments"] += 1
            if i.is_ip_rel_memory_operand and i.mnemonic == M.MOV:
                totals["mov_load_from_registered_pool"] += (
                    pool_constant(i, code, ip, unit) is not None
                )
            if i.is_jcc_short_or_near:
                taken = starts.get(i.near_branch_target - ip)
                fall = starts.get(i.next_ip - ip)
                if (taken and taken.is_jcc_short_or_near) or (
                    fall and fall.is_jcc_short_or_near
                ):
                    totals["consecutive_jcc_shapes"] += 1
                if (
                    fall
                    and fall.mnemonic == M.MOV
                    and fall.next_ip == i.near_branch_target
                ):
                    totals["single_mov_hammocks"] += 1
                    totals["hammocks_storing_to_memory"] += fall.op0_kind == K.MEMORY
                if taken and (
                    taken.is_jmp_short_or_near
                    or taken.flow_control == F.INDIRECT_BRANCH
                ):
                    totals["conditional_to_jump"] += 1
                    if taken.ip - ip not in prot:
                        totals["conditional_to_unprotected_jump"] += 1
            totals["nop_instructions"] += i.mnemonic == M.NOP
            prior = i

    for u in link.units:
        r = records[u.uid]
        one(u.body[: r.tc_size], eff[u.uid], r.tc_offset, u.uid)
    for v in link.variants:
        one(v.code, eff[v.src_uid], v.tc_offset, v.src_uid)
    for region in link.firmware_regions:
        for m in region.members:
            one(m.code, m.effective_unit, m.tc_offset, m.source_uid, m)
    runtime = runtime or {}
    names = resolve_symbols(
        runtime.get("qemu_exe_stat", {}).get("path"),
        runtime.get("qemu_sha256"),
        targets,
        lookup,
    )
    return {
        "totals": dict(totals),
        "stack_operands": dict(stack),
        "raw_identical_extra_instances": sum(n - 1 for n in rawgroups.values()),
        "relocation_masked_extra_instances": sum(n - 1 for n in normalized.values()),
        "call_targets": {
            hex(k) if k is not None else "unknown": v for k, v in targets.items()
        },
        "resolved_host_symbols": names,
    }


def tail_wrapper_targets(runtime, symbols):
    """Bind exact ENDBR64; JMP rel32 helper wrappers to IBT-valid function entries."""
    from elftools.elf.elffile import ELFFile

    path = Path(runtime.get("qemu_exe_stat", {}).get("path", ""))
    if not path.is_file():
        return {}
    with path.open("rb") as stream:
        if "sha256:" + sha256(stream.read()).hexdigest() != runtime.get("qemu_sha256"):
            return {}
        stream.seek(0)
        elf = ELFFile(stream)
        section = elf.get_section_by_name(".text")
        table = elf.get_section_by_name(".symtab")
        if section is None or table is None:
            return {}
        text = section.data()
        base = section["sh_addr"]
        funcs = {s.name: (s["st_value"], s["st_size"]) for s in table.iter_symbols()
                 if s["st_info"]["type"] == "STT_FUNC"}
        entries = {v for v, size in funcs.values() if size > 0}
        anchors = [int(k, 16) - funcs[name][0] for k, name in symbols.items()
                   if name == "helper_lookup_tb_ptr" and name in funcs]
        if len(anchors) != 1:
            return {}
        bias, = anchors
        bound = {}
        endbr = bytes.fromhex("f30f1efa")
        for addr, name in symbols.items():
            if not name or not name.startswith("helper_") or name not in funcs:
                continue
            v, size = funcs[name]
            i = v - base
            if (v + bias != int(addr, 16) or size != 9 or i < 0 or i + 9 > len(text)
                    or text[i:i + 5] != endbr + b"\xe9"):
                continue
            dest = v + 9 + int.from_bytes(text[i + 5:i + 9], "little", signed=True)
            off = dest - base
            if dest in entries and 0 <= off <= len(text) - 4 and text[off:off + 4] == endbr:
                bound[v + bias] = dest + bias
        return bound
