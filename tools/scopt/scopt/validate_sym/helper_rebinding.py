"""Bind an isolated scalar-leaf equivalence check to actual public TCG call instructions."""
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import subprocess

from elftools.elf.elffile import ELFFile

from ..canon import sha256_id
from ..analysis.helper_arguments import caller_argument_sources, recorded_call_entries
from ..analysis.hostops import _regs
from ..decode.x86 import Arena, decoder, extract_refs, sweep
from ..formats.enums import SiteKind
from ..formats.sc_records import ScRecord
from ..helper_spec.collect import ABI_REGS, mapped_vaddr
from ..link import LinkError, rewrite_unit, verified_whole_tb_move
from ..helper_tail import ENDBR64, TailTarget, _jump_target, _slot_edits, captured_helper_elf, has_text_relocations
from ..lookup_state_reuse import _external_arena_targets, _interior_reference, _with_native_targets
from .program import ProvedHelperCall


class LeafProofError(ValueError):
    """The proof could not establish this substitution."""


class RejectedHelperSlots(LeafProofError):
    """Per-slot refusals. The caller must still be proved after removing those edits."""

    def __init__(self, reasons):
        self.reasons = reasons
        super().__init__("; ".join(dict.fromkeys(reasons.values())))


def check_continuation(code, differing):
    """Every volatile difference must die within the straight-line caller suffix."""
    live = set(differing)
    flags_live = True
    # Restrict the scan to instructions with unconditional GPR writes and no
    # implicit use of the incoming arithmetic flags. Require even AF to be
    # fully redefined before passing any control-flow edge.
    allowed = {"nop", "mov", "movabs", "movzx", "movsx", "movsxd", "lea",
               "add", "sub", "cmp", "test", "and", "or", "xor", "shl", "shr", "sar"}
    for ins in decoder().disasm(code, 0):
        if ins.mnemonic not in allowed or any(p not in (0, 0x66) for p in ins.prefix):
            break
        reads, writes, _, other = _regs(ins)
        if other or live & reads:
            break
        live.difference_update(writes)
        if ins.mnemonic in ("add", "sub", "cmp"):
            flags_live = False
        if not live and not flags_live:
            return
    raise LeafProofError("volatile helper outputs reach a use or an unverified continuation")


class LeafCallVerifier:
    def __init__(self, snapshot, qemu, python, layout, *, capture=None):
        self.source = snapshot
        self.layout = layout
        self.python = str(Path(python).absolute())
        self.image, self.binary, self.path, self.masks, self.maps = capture or captured_helper_elf(snapshot, qemu)
        self.module = Path(self.path).name
        self.worker = str(Path(__file__).with_name("helper_leaf.py"))
        try:
            probe = subprocess.run([self.python, "-I", self.worker, "--version"], text=True,
                                   capture_output=True, timeout=30, check=True)
            if json.loads(probe.stdout) != {"schema": 1, "angr": "10.0.9"}:
                raise ValueError("unsupported helper solver version")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise ValueError("helper proofs need an isolated Python with angr==10.0.9") from exc
        if has_text_relocations(ELFFile(BytesIO(self.binary))):
            raise ValueError("cannot authenticate native code from an ELF with text relocations")
        # Keep the large ELF and caches local to this verification run.
        self.function = lru_cache(maxsize=512)(self._function)
        self.compare = lru_cache(maxsize=512)(self._compare)

    def check_edit(self, unit, before, after, foreign, *, patches=()):
        """Prove the substitution in the actual caller that the linker is editing."""
        from .equiv import check_equiv
        from .program import program_of, world_of

        captured = self.source.unit(unit.uid)
        if (unit.native_fragments or unit.inline_start is not None or unit.splice_applied
                or before.record != unit.record or before.record != after.record
                or before.body != unit.code + unit.search):
            raise LeafProofError("original caller does not match the placed input")
        original = program_of(unit, world_of(self.source, self.layout))
        candidate = replace(original, code=after.body[:unit.tc_size])
        candidate, evidence = self.project(captured, after, candidate, foreign, patches=patches)
        result = check_equiv(original, candidate, layout=self.layout)
        if not result.ok:
            raise LeafProofError(result.detail)
        return evidence

    def _function(self, address):
        offsets = {mapped_vaddr(m, address, self.path, self.image) for m in self.maps}
        if None in offsets or len(offsets) != 1:
            raise LeafProofError("helper entry is not bound to one executable mapping")
        va, = offsets
        entry = self.image.lookup(va)
        symbol = self.image.bounded_function(entry[0], va) if entry and entry[1] == 0 else None
        if symbol is None or not 0 < symbol.size <= 65536:
            raise LeafProofError("helper is not a bounded native function")
        segment = self.image.segment_for(va)
        if va + symbol.size > segment.vaddr + segment.filesz:
            raise LeafProofError("helper extends outside file-backed executable bytes")
        for maps in self.maps:
            mapping = maps.find(address)
            if address + symbol.size > mapping.end:
                raise LeafProofError("helper crosses captured mapping")
        start = segment.offset + va - segment.vaddr
        code = self.binary[start:start + symbol.size]
        if len(code) != symbol.size:
            raise LeafProofError("truncated executable section")
        return va, symbol.name, code

    def _compare(self, old, new, facts):
        _, _, a = self.function(old)
        _, _, b = self.function(new)
        if a.startswith(ENDBR64) and not b.startswith(ENDBR64):
            raise LeafProofError("specialized indirect target lacks the original landing instruction")
        data = {"original": a.hex(), "candidate": b.hex(),
                "arguments": [(ABI_REGS.index(reg), 64, value) for reg, value in facts]}
        try:
            run = subprocess.run([self.python, "-I", self.worker, "--pair"],
                                 input=json.dumps(data), text=True, capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"status": "unsupported", "reason": f"helper solver unavailable: {type(exc).__name__}"}
        if run.returncode:
            return {"status": "unsupported", "reason": "isolated helper solver failed"}
        try:
            result = json.loads(run.stdout)
            if result["status"] == "equivalent" and (result["feasible_path_pairs"] < 1 or
                    not set(result["differing_registers"]) <= {"rdi", "rsi", "rdx", "rcx", "r8", "r9", "r10", "r11"}):
                raise ValueError
            return result
        except (KeyError, TypeError, ValueError):
            return {"status": "unsupported", "reason": "invalid isolated helper result"}

    def _call_contract(self, unit, final, site, slot, old, new, base, captured_entries):
        off = site.insn_off
        old_va, old_name, old_code = self.function(old)
        new_va, new_name, new_code = self.function(new)
        helpers = [h for h in unit.bindings.helpers if h.id == site.aux and h.func == old
                   and h.module == self.module and h.symbol == old_name]
        if (len(helpers) != 1 or self.masks.get((helpers[0].name, old), (None, None))[1] != old_va):
            raise LeafProofError("original target disagrees with captured helper signature")
        same_entry = (old_code.startswith(ENDBR64) and new_code.startswith(ENDBR64)
                      and _jump_target(old_va, old_code) == new_va)
        if same_entry:
            # Both CALLs push the same return address. The authenticated
            # forwarding JMP changes no other architectural state before
            # entry to the very same implementation, including on faults.
            facts = ()
            proof = {"status": "equivalent", "kind": "identical_tail_entry",
                     "differing_registers": [], "writes": []}
        else:
            sources = set(caller_argument_sources(unit, off, base)) & set(
                caller_argument_sources(final, off, base, extra_entries=captured_entries))
            facts = tuple(sorted((reg, value) for reg, value in sources if isinstance(value, int)))
            proof = self.compare(old, new, facts)
            if proof["status"] != "equivalent":
                raise LeafProofError(f"{old_name} -> {new_name}: {proof.get('reason', proof['status'])}")
            if proof["writes"] and ("rdi", "env") not in sources:
                raise LeafProofError("store base is not established from the TCG environment on every entry")
            check_continuation(final.code[off + 6:unit.body_end], proof["differing_registers"])
        for disp, width in proof["writes"]:
            ref = self.layout.classify(disp, width)
            if ref is None or ref.region != "env":
                raise LeafProofError("native store is outside a classified guest state field")
        contract = ProvedHelperCall(old, new, slot, facts, tuple(proof["differing_registers"]),
                                    bool(proof["writes"]), same_entry)
        report = {"offset": off, "slot": slot, "original": old_name, "candidate": new_name,
                  "original_sha256": sha256_id(old_code), "candidate_sha256": sha256_id(new_code),
                  "arguments": dict(facts), **proof}
        return TailTarget(old_name, new_name, new), contract, report

    def project(self, unit, linked, program, foreign, *, patches=()):
        """Annotate only verified calls. Leave the final code and pool bytes intact."""
        if (linked.uid != unit.uid or linked.old_tb_offset != unit.tb_offset
                or unit.stub_start is not None or unit.inline_start is not None
                or unit.native_fragments or unit.pool_start is None or unit.splice_applied
                or len(linked.body) != len(unit.code) + len(unit.search)
                or linked.body[unit.tc_size:] != unit.search):
            raise LeafProofError("requires a public caller with captured layout")
        base = self.source.header.code_address
        if foreign.enters(base + unit.tc_offset, linked.delta, len(linked.body)):
            raise LeafProofError("foreign entry in public caller")
        raw = linked.body[:unit.tc_size]
        if (program.code != raw or program.base != base + unit.tc_offset + linked.delta
                or program.struct_base != base + linked.new_tb_offset
                or program.own_end != base + unit.end_offset + linked.delta):
            raise LeafProofError("helper proof program differs from the placed caller")
        normalized = bytearray(raw)
        slots = {}
        for slot, old, new in linked.rebound_helper_slots:
            if (slot in slots or not unit.pool_start <= slot <= unit.pool_end - 8 or old == new
                    or int.from_bytes(unit.code[slot:slot + 8], "little") != old
                    or int.from_bytes(raw[slot:slot + 8], "little") != new):
                raise LeafProofError("unbound helper pool edit")
            slots[slot] = old, new
            normalized[slot:slot + 8] = unit.code[slot:slot + 8]
        if linked.moved:
            try:
                source = rewrite_unit(unit, patches) if patches else unit
            except LinkError as exc:
                raise LeafProofError("declared caller rewrite does not reproduce") from exc
            ordinary = replace(linked, body=bytes(normalized) + unit.search, rebound_helper_slots=())
            placed = verified_whole_tb_move(source, ordinary)
            if placed is None:
                raise LeafProofError("helper pool edits do not reproduce a whole-TB relocation")
        elif linked.record == unit.record:
            placed = replace(unit, code=bytes(normalized))
        else:
            raise LeafProofError("helper caller record differs from the capture")
        captured_entries = recorded_call_entries(unit, base + unit.tc_offset) if linked.moved else ()
        final = replace(placed, code=raw)
        rejected = {}
        calls, contracts, reports = {}, {}, []
        for site in unit.sites:
            if site.kind != SiteKind.HELPER_CALL:
                continue
            off = site.insn_off
            slot = off + 6 + int.from_bytes(unit.code[off + 2:off + 6], "little", signed=True)
            if slot not in slots:
                continue
            old, new = slots[slot]
            if slot in rejected:
                continue
            try:
                target, contract, report = self._call_contract(
                    unit, final, site, slot, old, new, base, captured_entries)
            except LeafProofError as exc:
                rejected[slot] = str(exc)
                continue
            calls[off] = target
            contracts[off] = contract
            reports.append(report)
        if rejected:
            raise RejectedHelperSlots(rejected)
        for body in (unit, placed):
            edits = _slot_edits(body, self, Counter(), calls)
            if ({slot for slot, _, _ in edits} != set(slots)
                    or {off for _, refs, _ in edits for off in refs} != set(contracts)):
                raise LeafProofError("captured and placed pool ownership did not verify")
        return replace(program, proved_calls=contracts), reports


@dataclass(frozen=True)
class CallerTargets:
    """Keep coordinate systems separate when a different TB occupies the old address."""
    captured: tuple[int, ...]
    placed: tuple[int, ...]

    def enters(self, source, delta, size):
        return (_interior_reference(self.captured, source, size)
                or _interior_reference(self.placed, source + delta, size))


def _placed_targets(code, tc, descriptor, descriptor_size, unit, arena):
    """Foreign arena operands in final instructions and native-width pool words."""
    limit = tc + len(code)

    def foreign(value):
        return (value is not None and arena.contains(value) and not tc <= value < limit
                and not descriptor <= value < descriptor + descriptor_size)

    if unit.pool_start is None:
        ranges = [(0, len(code))]
    else:
        ranges = [(0, unit.pool_start), (unit.pool_end, len(code))]
        for off in range(unit.pool_start, min(unit.pool_end, len(code)) - 7, 8):
            value = int.from_bytes(code[off:off + 8], 'little')
            if foreign(value):
                yield value
    for start, end in ranges:
        if end > start:
            insns = sweep(code[start:end], tc + start)
            yield from (ref.value for ref in extract_refs(insns, arena) if foreign(ref.value))


def foreign_targets(snapshot, link):
    captured = _with_native_targets(_external_arena_targets(snapshot, link=link), snapshot, link)
    targets = set(captured)
    arena = Arena(snapshot.header.code_address, snapshot.header.code_size)
    for lu in link.units:
        record = ScRecord.from_bytes(lu.record)
        targets.update(_placed_targets(lu.body[:record.tc_size], arena.base + record.tc_offset,
                                       arena.base + record.tb_offset, snapshot.header.tb_size,
                                       link.effective[lu.uid], arena))
    for variant in link.variants:
        targets.update(_placed_targets(variant.code, arena.base + variant.tc_offset,
                                       arena.base + variant.tb_offset, snapshot.header.tb_size,
                                       link.effective[variant.src_uid], arena))
    for region in link.firmware_regions:
        for member in region.members:
            unit = member.effective_unit or snapshot.unit(member.source_uid)
            targets.update(_placed_targets(member.code, arena.base + member.tc_offset,
                                           arena.base + member.tb_offset, snapshot.header.tb_size, unit, arena))
    return CallerTargets(tuple(captured), tuple(sorted(targets)))
