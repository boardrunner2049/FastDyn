"""Symbolic fixed-width integer terms, byte-addressed memory, and x86 machine state.

Widths in term constructors are measured in bytes. Integers represent concrete
values. Tuples represent immutable expressions, compared structurally.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from copy import copy
from dataclasses import KW_ONLY, dataclass, field
from typing import Any, ClassVar, Self, Union

__all__ = [
    "Term", "REGISTER_NAMES", "mask", "is_const", "lo", "zx", "sx", "ins", "binop", "unop",
    "byte_of", "cat", "ByteMem", "State", "mentions",
]

Term = Union[int, tuple]
REGISTER_NAMES = ("rax", "rbx", "rcx", "rdx", "rsi", "rdi", "rsp", "rbp",
                  "r8", "r9", "r10", "r11", "r12", "r13", "r14", "r15")


def mask(w: int) -> int:
    return (1 << (8 * w)) - 1


def is_const(t: Any) -> bool:
    return isinstance(t, int)


def lo(w: int, t: Term) -> Term:
    """The low ``w`` bytes of ``t``."""
    if isinstance(t, int):
        return t & mask(w)
    if w == 8:
        return t
    op = t[0]
    if op == "zx" and t[1] >= w:
        return t[2] if t[1] == w else lo(w, t[2])
    if op == "ins" and t[1] >= w:
        return t[3] if t[1] == w else lo(w, t[3])
    if op == "lo" and t[1] >= w:
        return ("lo", w, t[2])
    if op == "sx" and t[1] >= w:  # sign extension from >= w bytes keeps the low w bytes
        return t[3] if t[1] == w else lo(w, t[3])
    # Displacement arithmetic is modular. Truncating before the addition or
    # subtraction yields the identical low word, including at wraparound.
    if op in ("add", "sub") and t[1] > w and isinstance(t[3], int):
        return binop(op, w, lo(w, t[2]), t[3] & mask(w))
    return ("lo", w, t)


def zx(w: int, t: Term) -> Term:
    """``t`` (a ``w``-byte value) zero-extended to 64 bits."""
    if isinstance(t, int):
        return t & mask(w)
    if w == 8:
        return t
    if t[0] == "zx" and t[1] <= w:
        return t
    return ("zx", w, t)


def sx(wf: int, wt: int, t: Term) -> Term:
    """Sign-extend the ``wf``-byte value ``t`` to ``wt`` bytes."""
    if isinstance(t, int):
        v = t & mask(wf)
        if v >> (8 * wf - 1):
            v -= 1 << (8 * wf)
        return v & mask(wt)
    if wf == wt:
        return t
    return ("sx", wf, wt, t)


def ins(w: int, old: Term, t: Term) -> Term:
    """64-bit register ``old`` with its low ``w`` (1 or 2) bytes replaced by ``t``."""
    if isinstance(old, int) and isinstance(t, int):
        return (old & ~mask(w) & mask(8)) | (t & mask(w))
    return ("ins", w, old, t & mask(w) if isinstance(t, int) else t)


_COMM = frozenset({"add", "and", "or", "xor", "mul"})


def binop(name: str, w: int, a: Term, b: Term) -> Term:
    """``w``-byte ``a <name> b`` with folding (add sub and or xor shl shr sar mul)."""
    m = mask(w)
    if isinstance(a, int) and isinstance(b, int):
        if name == "add":
            return (a + b) & m
        if name == "sub":
            return (a - b) & m
        if name == "and":
            return a & b
        if name == "or":
            return a | b
        if name == "xor":
            return a ^ b
        if name == "mul":
            return (a * b) & m
        if name == "shl":
            return (a << b) & m
        if name == "shr":
            return (a & m) >> b
        if name == "sar":
            v = a & m
            if v >> (8 * w - 1):
                v -= 1 << (8 * w)
            return (v >> b) & m
        raise ValueError(name)
    if name in ("add", "or", "xor", "sub", "shl", "shr", "sar") and b == 0:
        return a
    if name in ("add", "or", "xor") and a == 0:
        return b
    if name == "and" and (a == 0 or b == 0):
        return 0
    if name == "and" and (a == m):
        return b
    if name == "and" and (b == m):
        return a
    if name in ("and", "or") and a == b:
        return a
    if name in ("xor", "sub") and a == b:
        return 0
    if name in _COMM and not isinstance(b, int) and a is not b:
        if isinstance(a, int) or hash(a) > hash(b):
            a, b = b, a
    return (name, w, a, b)


def unop(name: str, w: int, a: Term) -> Term:
    m = mask(w)
    if isinstance(a, int):
        if name == "not":
            return ~a & m
        if name == "neg":
            return (-a) & m
        raise ValueError(name)
    if a[0] == name and a[1] == w:
        return a[2]
    return (name, w, a)


def byte_of(t: Term, i: int) -> Term:
    if isinstance(t, int):
        return (t >> (8 * i)) & 0xFF
    return ("byte", t, i)


def cat(parts: Iterable[Term]) -> Term:
    """Little-endian concatenation of byte terms."""
    ps = list(parts)
    if all(isinstance(p, int) for p in ps):
        v = 0
        for i, p in enumerate(ps):
            v |= p << (8 * i)
        return v
    return ("cat", tuple(ps))


def mentions(t: Term, leaf: tuple) -> bool:
    if isinstance(t, int):
        return False
    if t == leaf:
        return True
    return any(isinstance(x, tuple) and mentions(x, leaf) for x in t[1:])


# ---------------------------------------------------------------------------
# byte memory
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class _W:
    """One write: ``term`` of ``width`` bytes stored at ``off``."""

    term: Term
    off: int
    width: int


class ByteMem:
    """Byte-addressed little-endian symbolic memory in a named region.

    Reads from untouched bytes share initial symbols throughout the execution.
    Each written byte retains its source term and position, including partial
    overlaps. Havoc records its epoch, region, offset and previous value so
    different bytes remain distinguishable even after equal concrete stores.
    """

    __slots__ = ("bytes", "havocs", "pre", "leaf")

    def __init__(self, leaf: str, pre: Mapping[int, int] | None = None):
        self.bytes: dict[int, tuple[_W, int]] = {}
        self.havocs: tuple[tuple[Any, Callable[[int], bool] | None], ...] = ()
        self.pre: Mapping[int, int] = pre or {}  # byte offset -> concrete byte (precondition P)
        self.leaf = leaf

    def copy(self) -> "ByteMem":
        m = ByteMem(self.leaf, self.pre)
        m.bytes = dict(self.bytes)
        m.havocs = self.havocs
        return m

    def write(self, off: int, w: int, t: Term) -> None:
        wr = _W(t, off, w)
        for i in range(w):
            self.bytes[off + i] = (wr, i)

    def havoc(self, epoch: Any, keep: Callable[[int], bool] | None = None) -> None:
        """Assign a distinct symbolic value to each byte outside the preserved set."""
        for b, (wr, i) in list(self.bytes.items()):
            if keep is None or not keep(b):
                self.bytes[b] = (_W(("hv", (epoch, self.leaf, b), self._wbyte(wr, i)), b, 1), 0)
        self.havocs = self.havocs + ((epoch, keep),)

    def _wbyte(self, wr: _W, i: int) -> Term:
        t = wr.term
        if isinstance(t, tuple) and t[0] == self.leaf + "0" and t[2] == wr.width:
            return ("b0", self.leaf, t[1] + i)  # a stored initial value is the initial byte
        if wr.width == 1 and i == 0:
            return t
        return byte_of(t, i)

    def _init(self, b: int) -> Term:
        v: Term = self.pre[b] if b in self.pre else ("b0", self.leaf, b)
        for epoch, keep in self.havocs:
            if keep is None or not keep(b):
                v = ("hv", (epoch, self.leaf, b), v)
        return v

    def byte(self, b: int) -> Term:
        """Canonical term of byte ``b`` (used by the snapshot comparison)."""
        s = self.bytes.get(b)
        if s is not None:
            return self._wbyte(*s)
        return self._init(b)

    def read(self, off: int, w: int) -> Term:
        srcs = [self.bytes.get(off + i) for i in range(w)]
        s0 = srcs[0]
        if s0 is not None and s0[1] == 0 and s0[0].off == off and \
                all(s is not None and s[0] is s0[0] and s[1] == i for i, s in enumerate(srcs)):
            wr = s0[0]
            return wr.term if wr.width == w else lo(w, wr.term)
        if all(s is None for s in srcs) and not any(
                keep is None or not keep(off + i) for _, keep in self.havocs for i in range(w)):
            if all((off + i) in self.pre for i in range(w)):
                return cat(self.pre[off + i] for i in range(w))
            if not any((off + i) in self.pre for i in range(w)):
                return (self.leaf + "0", off, w)
        return cat(self.byte(off + i) for i in range(w))

    def written(self) -> set[int]:
        return set(self.bytes)


@dataclass
class State:
    """Registers, flags, memory and constraints for one x86-64 execution path."""

    regs: dict[str, Term]
    flags: dict[str, Term]
    _: KW_ONLY
    memory: ByteMem = field(default_factory=lambda: ByteMem("mem"))
    cond: list[tuple[Term, bool, int]] = field(default_factory=list)
    known: dict[Term, bool] = field(default_factory=dict)
    steps: int = 0
    uninterpreted_count: int = 0
    unsupported: tuple[str, int] | None = None
    end: tuple | None = None
    protected_registers: ClassVar[frozenset[str]] = frozenset()

    @classmethod
    def initial(cls) -> Self:
        regs = {name: ("in", name) for name in REGISTER_NAMES}
        flags = {name: ("in", name) for name in ("ZF", "SF", "CF", "OF", "PF", "AF")}
        return cls(regs, flags)

    def fork(self) -> Self:
        st = copy(self)
        st.regs = self.regs.copy()
        st.flags = self.flags.copy()
        st.memory = self.memory.copy()
        st.cond = self.cond.copy()
        st.known = self.known.copy()
        return st

    def signature(self, drop: Callable[[int], bool] | None = None) -> tuple:
        """Return the ordered path decisions, optionally excluding selected PCs."""
        return tuple((c, o) for c, o, pc in self.cond if drop is None or not drop(pc))
