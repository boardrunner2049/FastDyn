"""Bounded x86-64 symbolic execution and solver-guided path exploration."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Protocol, TypeVar

import capstone
from capstone import x86 as X

from .semantics import Unsupported, apply_cc, cond_of, execute, lea_addr, wr_reg
from .solver import check_path
from .state import ByteMem, State, Term, mask

MAX_PATHS = 256
MAX_STEPS = 4096
_S = TypeVar("_S", bound=State)


class CodeImage(Protocol):
    @property
    def code(self) -> bytes: ...

    @property
    def base(self) -> int: ...


@dataclass(frozen=True)
class _Image:
    code: bytes
    base: int


@lru_cache(maxsize=1)
def _decoder() -> capstone.Cs:
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
    md.detail = True
    return md


@lru_cache(maxsize=32768)
def _decode(data: bytes, address: int) -> Any | None:
    return next(_decoder().disasm(data, address, 1), None)


def decode(image: CodeImage, off: int) -> Any | None:
    """Decode one instruction at a byte offset, using the image's load address."""
    if off < 0 or off >= len(image.code):
        return None
    return _decode(image.code[off:off + 15], image.base + off)


def block_insns(image: CodeImage, start: int, end: int) -> list[Any] | None:
    """Decode an exact half-open range of complete instructions."""
    if not 0 <= start <= end <= len(image.code):
        return None
    out = []
    while start < end:
        ci = decode(image, start)
        if ci is None:
            return None
        out.append(ci)
        start += ci.size
    return out if start == end else None


@dataclass
class Exploration:
    uid: str
    paths: list[State] = field(default_factory=list)
    unsupported: list[tuple[str, int]] = field(default_factory=list)
    budget_exhausted: bool = False

    @property
    def complete(self) -> bool:
        return not self.unsupported and not self.budget_exhausted

    def exits(self) -> list[State]:
        return [st for st in self.paths if st.end and st.end[0] == "exit"]


class _Infeasible(Exception):
    """Z3 proved the path has no successor."""


def explore_paths(uid: str, initial: _S,
                  step: Callable[[_S, int, list[tuple[int, _S]]], int | None], *,
                  max_paths: int = MAX_PATHS, max_steps: int = MAX_STEPS,
                  fallthrough: int | None = None) -> Exploration:
    """Run a depth-first worklist. A step may enqueue forks or finish the current path."""
    if max_paths < 1 or max_steps < 1:
        raise ValueError("path and step limits must be positive")
    result = Exploration(uid)
    if initial.cond and check_path(initial.cond) == "unsat":
        return result
    work = [(0, initial)]
    while work:
        if len(result.paths) >= max_paths:
            result.budget_exhausted = True
            break
        pc, st = work.pop()
        try:
            while pc is not None and st.unsupported is None:
                if pc == fallthrough:
                    st.end = ("exit", "fallthrough", pc)
                    break
                if st.steps >= max_steps:
                    raise Unsupported("step_budget")
                st.steps += 1
                pc = step(st, pc, work)
        except _Infeasible:
            continue
        except Unsupported as e:
            st.unsupported = (e.why, pc)
        if st.unsupported is not None:
            st.end = ("unsupported", *st.unsupported)
            result.unsupported.append(st.unsupported)
        result.paths.append(st)
    return result


def conditional_branch(st: _S, ci: Any, pc: int, taken: int, fallthrough: int,
                       work: list[tuple[int, _S]], validate_taken: Callable[[int], None]) -> int:
    """Fork on a Jcc. Reject an invalid target only on an edge that could be taken."""
    t = apply_cc(st, cond_of(st, ci.mnemonic, "j"))
    if isinstance(t, int):
        if t:
            validate_taken(taken)
            return taken
        return fallthrough

    term, positive = (t[1], False) if t[0] == "bnot" else (t, True)
    yes = (term, positive, pc)
    no = (term, not positive, pc)
    can_take = check_path([*st.cond, yes]) != "unsat"
    can_fall = check_path([*st.cond, no]) != "unsat"
    if can_take:
        other = st.fork() if can_fall else st
        other.cond.append(yes)
        other.known[term] = positive
        try:
            validate_taken(taken)
        except Unsupported as e:
            other.unsupported = (e.why, pc)
        if not can_fall:
            return taken
        work.append((taken, other))
    if not can_fall:
        raise _Infeasible()
    st.cond.append(no)
    st.known[term] = not positive
    return fallthrough


class _Memory:
    """Flat byte-addressed memory for raw fragments with immutable instruction bytes."""

    def __init__(self, image: CodeImage):
        self.image = image

    def rip_addr(self, st: State, ci: Any, op: Any) -> int:
        return (ci.address + ci.size + op.mem.disp) & mask(8)

    def _address(self, st: State, ci: Any, op: Any, w: int) -> int:
        if op.mem.segment != 0:
            raise Unsupported("segment")
        addr = (self.rip_addr(st, ci, op) if op.mem.base == X.X86_REG_RIP
                else lea_addr(st, ci, op))
        if not isinstance(addr, int):
            raise Unsupported("symbolic_memory_address")
        if addr + w > 1 << 64:
            raise Unsupported("memory_address_wrap")
        return addr

    def read(self, st: State, ci: Any, op: Any, w: int) -> Term:
        return st.memory.read(self._address(st, ci, op, w), w)

    def write(self, st: State, ci: Any, op: Any, w: int, value: Term) -> None:
        addr = self._address(st, ci, op, w)
        if addr < self.image.base + len(self.image.code) and self.image.base < addr + w:
            raise Unsupported("write_to_code")
        st.memory.write(addr, w, value)


def execute_bytes(code: bytes, *, registers: Mapping[str, Term] | None = None,
                  conditions: Iterable[tuple[Term, bool]] = (),
                  memory: Mapping[int, int] | None = None, base: int = 0,
                  max_paths: int = MAX_PATHS, max_steps: int = MAX_STEPS) -> Exploration:
    """Execute a raw x86-64 fragment from offset zero.

    Unspecified registers, flags and RAM bytes are symbolic. Register inputs
    may use the supported integer register aliases. Memory inputs map absolute
    addresses to concrete bytes. A plain near RET or reaching the end yields
    a successful endpoint before control leaves the fragment. Calls, external
    jumps, unsupported instructions and symbolic memory addresses end a path
    with a diagnostic. A backward jump runs within the per-path step limit.
    """
    if not isinstance(code, bytes):
        raise TypeError("code must be bytes")
    if not 0 <= base <= mask(8) or base + len(code) > 1 << 64:
        raise ValueError("code address lies outside the 64-bit address space")
    image = _Image(code, base)
    initial = State.initial()
    for reg, value in (registers or {}).items():
        try:
            wr_reg(initial, reg, value & mask(8) if isinstance(value, int) else value)
        except Unsupported as exc:
            raise ValueError(f"unsupported input register {reg!r}") from exc
    pre = dict(memory or {})
    for address, byte in pre.items():
        if not isinstance(address, int) or not 0 <= address <= mask(8):
            raise ValueError("memory addresses must be unsigned 64-bit integers")
        if not isinstance(byte, int) or not 0 <= byte <= 255:
            raise ValueError("memory initializers must be bytes")
        if base <= address < base + len(code) and code[address - base] != byte:
            raise ValueError("memory initializer conflicts with code")
    pre.update((base + off, byte) for off, byte in enumerate(code))
    initial.memory = ByteMem("mem", pre)
    for term, value in conditions:
        if not isinstance(value, bool):
            raise ValueError("path condition outcomes must be booleans")
        initial.cond.append((term, value, -1))
    mem = _Memory(image)

    def target(off: int) -> None:
        if not 0 <= off <= len(code):
            raise Unsupported("jump_outside_code")

    def step(st: State, pc: int, work: list[tuple[int, State]]) -> int | None:
        ci = decode(image, pc)
        if ci is None:
            raise Unsupported("undecodable")
        nxt = pc + ci.size
        if ci.mnemonic == "ret":
            st.end = ("exit", "ret", pc)
            return None
        if ci.group(capstone.CS_GRP_JUMP):
            op = ci.operands[0]
            if op.type != X.X86_OP_IMM:
                raise Unsupported("indirect_branch")
            off = (op.imm & mask(8)) - base
            if ci.mnemonic == "jmp":
                target(off)
                return off
            return conditional_branch(st, ci, pc, off, nxt, work, target)
        execute(st, ci, mem, allow_uninterpreted=False)
        return nxt

    return explore_paths("raw", initial, step, max_paths=max_paths, max_steps=max_steps,
                         fallthrough=len(code))
