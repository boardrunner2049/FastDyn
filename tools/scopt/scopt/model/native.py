"""Immutable preview of an offline native call transplant."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..analysis.helper_jump_table import HelperJumpTable

from ..canon import canonical_json, sha256_id


UDIV_KIND = "guarded-udiv"
UDIV_29_KIND = "guarded-udiv-29"
UDIV_29_INLINE_KIND = "guarded-udiv-29-inline"
UDIV_CLEANUP_KIND = "guarded-udiv-cleanup"
FULL_UDIV_KIND = "full-udiv"
FULL_UDIV_CLEANUP_KIND = "full-udiv-cleanup"
FULL_UDIV_KINDS = frozenset((FULL_UDIV_KIND, FULL_UDIV_CLEANUP_KIND))
GUARDED_UDIV_KINDS = frozenset((UDIV_KIND, UDIV_CLEANUP_KIND, UDIV_29_KIND, UDIV_29_INLINE_KIND))
UDIV_KINDS = GUARDED_UDIV_KINDS | FULL_UDIV_KINDS
HELPER_GRAPH_KIND = "trusted-helper-graph"
SYSV_INTEGER_ARGUMENTS = ("rdi", "rsi", "rdx", "rcx", "r8", "r9")
SWITCH_SCRATCH_REGS = frozenset((*SYSV_INTEGER_ARGUMENTS, "r10", "r11"))
# QEMU TCG u32 (env, u32, u32) on the admitted x86-64 SysV host.
UDIV_TYPEMASK = 2 | (6 << 3) | (2 << 6) | (2 << 9)


def supports_tcg_integer_abi(typemask: int) -> bool:
    """An integer return and at most six integer SysV GPR arguments."""
    integer_codes = (2, 3, 4, 5)
    if type(typemask) is not int or typemask < 0 or typemask & 7 not in integer_codes:
        return False
    args = typemask >> 3
    for _ in range(6):
        if args == 0:
            return True
        if args & 7 not in integer_codes:
            return False
        args >>= 3
    return args == 0


@dataclass(frozen=True, slots=True)
class NativeOrigin:
    source_off: int
    source_size: int
    output_off: int
    output_size: int

    def to_json(self) -> dict[str, int]:
        return {key: getattr(self, key) for key in
                ("source_off", "source_size", "output_off", "output_size")}


@dataclass(frozen=True, slots=True)
class NativeFragment:
    """Island bytes with continuation relocations expressed as field offsets."""

    code: bytes
    origins: tuple[NativeOrigin, ...]
    continuation_fields: tuple[int, ...]

    def to_json(self) -> dict[str, Any]:
        return {"code": self.code.hex(), "origins": [origin.to_json() for origin in self.origins],
                "continuation_fields": list(self.continuation_fields)}


@dataclass(frozen=True, slots=True)
class NativeRelocation:
    """A signed rel32 to an external target, based at the instruction end."""

    field_off: int
    next_off: int
    target_abs: int

    def to_json(self) -> dict[str, int]:
        return {"field_off": self.field_off, "next_off": self.next_off,
                "target_abs": self.target_abs}


@dataclass(frozen=True, slots=True)
class NativeBranchRelaxation:
    """An ordinary two-byte TCG branch widened by eight aligned bytes."""

    source_off: int
    source_bytes: bytes

    @property
    def target_off(self) -> int:
        return self.source_off + 2 + int.from_bytes(self.source_bytes[1:], "little", signed=True)

    @property
    def near_opcode(self) -> bytes:
        opcode = self.source_bytes[0]
        return b"\xe9" if opcode == 0xeb else bytes((0x0f, 0x80 | (opcode & 15)))

    def to_json(self) -> dict[str, Any]:
        return {"source_off": self.source_off, "source_bytes": self.source_bytes.hex()}


BRANCH_RELAXATION_GROWTH = 8
MAX_BRANCH_RELAXATIONS = 8
# Retained as the historical safe-splice policy limit.  The trusted helper-graph
# path deliberately does not use it: exhaustive means every captured site.
MAX_INTEGER_SPLICES = 2


@dataclass(frozen=True, slots=True)
class NativeFrameBody:
    """One complete x86-64 function at its ELF virtual address."""

    address: int
    code: bytes

    def to_json(self) -> dict[str, Any]:
        return {"address": self.address, "code": self.code.hex()}


@dataclass(frozen=True, slots=True)
class HelperCallLowering:
    """Static machine-code counts collected by the emitter for the compile receipt."""

    root_transfer: str
    copied_body_instances: int
    nested_calls_eliminated: int
    nested_calls_retained: int
    wrapper_calls_introduced: int = 0
    optimization_rounds: int = 0
    folded_branches: int = 0
    growth_bytes: int = 0
    stop_reason: str = "one_shot"
    resolved_switches: int = 0
    shared_exits: int = 0
    switch_refusal: str = ""


@dataclass(frozen=True, slots=True)
class NativeSplice:
    """Fall-through replacement of a native call and any rewritten argument setup."""

    start_off: int
    prefix: bytes
    code: bytes
    kind: str = "integer"
    relocations: tuple[NativeRelocation, ...] = ()
    depth: int = 1
    compact_frame: bool = False
    branches: tuple[NativeBranchRelaxation, ...] = ()
    frame_chain: tuple[NativeFrameBody, ...] = ()
    # Explicit for deterministic emission, round trips and independent audit.
    selected_root: bool = False
    call_lowering: HelperCallLowering | None = field(default=None, compare=False)
    fixed_point_budget: int = 0
    preserve_root_frame: bool = False
    caller_arguments: tuple[tuple[str, int], ...] = ()
    helper_tables: tuple[HelperJumpTable, ...] = ()
    switch_call_frame: bool = False
    switch_direct_return: bool = False
    dead_return_clears: tuple[str, ...] = ()
    fold_zero_leaf: bool = False
    range_folding: bool = False

    @property
    def physical_start(self) -> int:
        return self.start_off + BRANCH_RELAXATION_GROWTH * sum(
            row.source_off < self.start_off for row in self.branches)

    def valid_branch_spans(self, continuation: int, original_code_size: int) -> bool:
        if not self.branches:
            return True
        previous_end = 0
        for row in self.branches:
            off = row.source_off
            raw = row.source_bytes
            if (type(off) is not int or not previous_end <= off <= original_code_size - 2
                    or len(raw) != 2 or not (raw[0] == 0xeb or 0x70 <= raw[0] <= 0x7f)
                    or off < continuation and self.start_off < off + 2
                    or not 0 <= row.target_off < original_code_size
                    or self.start_off < row.target_off < continuation
                    or any(row.target_off == other.source_off + 1 for other in self.branches)):
                return False
            previous_end = off + 2
        return True

    def to_json(self) -> dict[str, Any]:
        doc = {"start_off": self.start_off, "prefix": self.prefix.hex(), "code": self.code.hex()}
        if self.kind != "integer" or self.relocations:
            doc.update(kind=self.kind, relocations=[row.to_json() for row in self.relocations])
        if self.compact_frame:
            doc["compact_frame"] = True
        if self.depth != 1:
            doc["depth"] = self.depth
        if self.branches:
            doc["branches"] = [row.to_json() for row in self.branches]
        if self.frame_chain:
            doc["frame_chain"] = [body.to_json() for body in self.frame_chain]
        if self.selected_root:
            doc["selected_root"] = True
        if self.preserve_root_frame:
            doc["preserve_root_frame"] = True
        if self.helper_tables:
            doc["helper_tables"] = [table.to_json() for table in self.helper_tables]
        if self.switch_call_frame:
            doc["switch_call_frame"] = True
        if self.switch_direct_return:
            doc["switch_direct_return"] = True
        if self.dead_return_clears:
            doc["dead_return_clears"] = list(self.dead_return_clears)
        if self.range_folding:
            doc["range_folding"] = True
        if self.fold_zero_leaf:
            doc["fold_zero_leaf"] = True
        if self.caller_arguments:
            doc["caller_arguments"] = [list(item) for item in self.caller_arguments]
        if self.fixed_point_budget:
            doc["fixed_point_budget"] = self.fixed_point_budget
        return doc


@dataclass(frozen=True, slots=True)
class InlineCall:
    target: str
    unit_hash: str
    call_off: int
    call_bytes: bytes
    continuation_off: int
    helper_id: int
    target_abs: int
    pool_slot_off: int | None
    guest_pcs: tuple[int, ...]
    image_id: str
    elf_address: int
    image_offset: int
    symbol: str
    callee_code: bytes
    native_input_id: str
    fragment: NativeFragment
    bridge_sha256: str | None = None
    splice: NativeSplice | None = None
    tcg_typemask: int | None = None

    @property
    def callee_hash(self) -> str:
        return sha256_id(self.callee_code)

    @property
    def certificate_id(self) -> str:
        return sha256_id(canonical_json(self.to_json()))

    @property
    def growth(self) -> int:
        if self.splice is not None:
            return (len(self.splice.code) - (self.continuation_off - self.splice.start_off)
                    + BRANCH_RELAXATION_GROWTH * len(self.splice.branches))
        return len(self.fragment.code)

    def to_json(self) -> dict[str, Any]:
        doc = {"version": 1, "target": self.target, "unit_hash": self.unit_hash,
                "call_off": self.call_off, "call_bytes": self.call_bytes.hex(),
                "continuation_off": self.continuation_off, "helper_id": self.helper_id,
                "target_abs": self.target_abs, "pool_slot_off": self.pool_slot_off,
                "guest_pcs": list(self.guest_pcs), "image_id": self.image_id,
                "elf_address": self.elf_address, "image_offset": self.image_offset,
                "symbol": self.symbol, "callee_code": self.callee_code.hex(),
                "callee_hash": self.callee_hash, "native_input_id": self.native_input_id,
                "fragment": self.fragment.to_json(), "bridge_sha256": self.bridge_sha256}
        if self.splice is not None:
            doc.update(splice=self.splice.to_json(), tcg_typemask=self.tcg_typemask)
        return doc

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> InlineCall:
        if data["version"] != 1:
            raise ValueError("unsupported native fragment version")
        body = data["fragment"]
        fragment = NativeFragment(bytes.fromhex(body["code"]),
                                  tuple(NativeOrigin(**row) for row in body["origins"]),
                                  tuple(body["continuation_fields"]))
        splice_doc = data.get("splice")
        tables = ()
        if splice_doc and splice_doc.get("helper_tables"):
            from ..analysis.helper_jump_table import HelperJumpTable

            tables = tuple(HelperJumpTable.from_json(row) for row in splice_doc["helper_tables"])
            if not splice_doc.get("caller_arguments"):
                raise ValueError("helper switch tables require caller facts")
        splice = None if splice_doc is None else NativeSplice(
            splice_doc["start_off"], bytes.fromhex(splice_doc["prefix"]),
            bytes.fromhex(splice_doc["code"]), splice_doc.get("kind", "integer"),
            tuple(NativeRelocation(**row) for row in splice_doc.get("relocations", ())),
            splice_doc.get("depth", 1), splice_doc.get("compact_frame", False),
            tuple(NativeBranchRelaxation(row["source_off"], bytes.fromhex(row["source_bytes"]))
                  for row in splice_doc.get("branches", ())),
            tuple(NativeFrameBody(row["address"], bytes.fromhex(row["code"]))
                  for row in splice_doc.get("frame_chain", ())),
            splice_doc.get("selected_root", False),
            fixed_point_budget=splice_doc.get("fixed_point_budget", 0),
            preserve_root_frame=splice_doc.get("preserve_root_frame", False),
            range_folding=splice_doc.get("range_folding", False),
            helper_tables=tables, fold_zero_leaf=splice_doc.get("fold_zero_leaf", False),
            dead_return_clears=tuple(splice_doc.get("dead_return_clears", ())),
            switch_call_frame=splice_doc.get("switch_call_frame", False),
            switch_direct_return=splice_doc.get("switch_direct_return", False),
            caller_arguments=tuple(tuple(item) for item in splice_doc.get("caller_arguments", ())))
        if splice is not None and splice.dead_return_clears:
            regs = splice.dead_return_clears
            if (not splice.helper_tables or any(reg not in SWITCH_SCRATCH_REGS for reg in regs)
                    or regs != tuple(sorted(set(regs)))):
                raise ValueError("invalid helper return clear registers")
        if splice is not None and (type(splice.fold_zero_leaf) is not bool or splice.fold_zero_leaf
                                   and (not splice.selected_root or not splice.caller_arguments or splice.helper_tables)):
            raise ValueError("zero-leaf folding requires a selected root with caller arguments")
        if splice is not None and (type(splice.range_folding) is not bool or splice.range_folding
                                   and (not splice.selected_root or not splice.caller_arguments or splice.helper_tables or splice.fold_zero_leaf)):
            raise ValueError("invalid helper range folding")
        if splice is not None and splice.caller_arguments:
            facts = splice.caller_arguments
            if (not splice.fixed_point_budget
                    or any(len(item) != 2 or item[0] not in SYSV_INTEGER_ARGUMENTS
                           or type(item[1]) is not int or not 0 <= item[1] < 2**64 for item in facts)
                    or tuple(sorted(dict(facts).items())) != facts):
                raise ValueError("invalid helper caller arguments")
        if splice is not None and (type(splice.preserve_root_frame) is not bool
                or splice.preserve_root_frame and not splice.selected_root):
            raise ValueError("invalid preserved root frame")
        if splice is not None and (type(splice.switch_call_frame) is not bool
                or splice.switch_call_frame and not splice.helper_tables):
            raise ValueError("switch call frame requires a resolved helper table")
        if splice is not None and (type(splice.switch_direct_return) is not bool or
                splice.switch_direct_return and (not splice.helper_tables or splice.switch_call_frame)):
            raise ValueError("direct return requires a switch with a synthetic frame")
        if splice is not None and (type(splice.fixed_point_budget) is not int
                or splice.fixed_point_budget < 0
                or splice.fixed_point_budget and not splice.selected_root):
            raise ValueError("invalid fixed-point budget")
        if splice is not None and (type(splice.selected_root) is not bool
                                   or splice.selected_root and splice.kind != HELPER_GRAPH_KIND):
            raise ValueError("invalid selected_root lowering")
        result = cls(data["target"], data["unit_hash"], data["call_off"],
                     bytes.fromhex(data["call_bytes"]), data["continuation_off"],
                     data["helper_id"], data["target_abs"], data["pool_slot_off"],
                     tuple(data["guest_pcs"]), data["image_id"], data["elf_address"],
                     data["image_offset"], data["symbol"], bytes.fromhex(data["callee_code"]),
                     data["native_input_id"], fragment,
                     data["bridge_sha256"], splice, data.get("tcg_typemask"))
        if result.to_json() != data:
            raise ValueError("non-canonical inline fragment")
        return result
