"""Z3 queries over hostsym's fixed-width terms and path conditions.

Widths in the public API and in terms are bytes. Initial registers, flags and
memory bytes share symbols within a query. Dynamic results (including host reads,
helper effects, undefined flags and uninterpreted instructions) lack a general
identity across executions. Queries involving them return unknown.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
from functools import reduce
from operator import add, and_, mul, or_, sub, xor
from threading import local
from typing import Literal

import z3

from .state import Term

__all__ = ["check_path", "constant_value", "unique_value", "equivalent"]

Condition = tuple[Term, bool] | tuple[Term, bool, int]
PathStatus = Literal["sat", "unsat", "unknown"]
ValueStatus = Literal["constant", "varying", "unsat", "unknown"]

_FLAGS = {"CF", "PF", "AF", "ZF", "SF", "OF"}
_PREDICATES = {"Z", "S", "P", "C", "O", "A", "bor", "bne", "bnot"}
_BINARY = {"add": add, "sub": sub, "and": and_, "or": or_, "xor": xor, "mul": mul}
_LOCAL = local()


def _bits(width: int) -> int:
    if type(width) is not int or width <= 0:
        raise ValueError("expected a positive byte width")
    return width * 8


def _resize(value: z3.BitVecRef, bits: int) -> z3.BitVecRef:
    if value.size() > bits:
        return z3.Extract(bits - 1, 0, value)
    if value.size() < bits:
        return z3.ZeroExt(bits - value.size(), value)
    return value


def _concat_le(parts: list[z3.BitVecRef]) -> z3.BitVecRef:
    if not parts:
        raise ValueError("empty concatenation")
    return parts[0] if len(parts) == 1 else z3.Concat(*reversed(parts))


class _Query:
    def __init__(self, conditions: Iterable[Condition], timeout_ms: int, *, single_trace: bool = False):
        if type(timeout_ms) is not int or timeout_ms <= 0:
            raise ValueError("a positive solver timeout is required")
        # Z3 contexts must not be shared between concurrent threads.
        if not hasattr(_LOCAL, "context"):
            _LOCAL.context = z3.Context()
            _LOCAL.proofs = OrderedDict()
        self.single_trace = single_trace
        self.abstract_effects = False
        self.context = _LOCAL.context
        self.solver = z3.SolverFor("QF_BV", ctx=self.context)
        self.solver.set(timeout=timeout_ms)
        self.inputs: dict[tuple, z3.BitVecRef] = {}
        # Cache by identity to traverse shared term DAGs once per requested width.
        self.terms: dict[tuple[int, int], tuple[Term, z3.BitVecRef]] = {}
        for condition in conditions:
            if len(condition) not in (2, 3) or type(condition[1]) is not bool:
                raise ValueError("expected (condition, outcome[, pc])")
            test = self.predicate(condition[0])
            self.solver.add(test == int(condition[1]))

    def literal(self, value: int, bits: int) -> z3.BitVecNumRef:
        return z3.BitVecVal(value, bits, ctx=self.context)

    def symbol(self, key: tuple, bits: int) -> z3.BitVecRef:
        if key not in self.inputs:
            self.inputs[key] = z3.BitVec(f"x{len(self.inputs)}", bits, ctx=self.context)
        return self.inputs[key]

    def bit(self, test: z3.BoolRef) -> z3.BitVecRef:
        return z3.If(test, self.literal(1, 1), self.literal(0, 1))

    def predicate(self, term: Term) -> z3.BitVecRef:
        if type(term) is int and term in (0, 1):
            return self.literal(term, 1)
        if isinstance(term, tuple) and len(term) == 4 and term[0] == "ite":
            _, cond, yes, no = term
            return z3.If(self.predicate(cond) == 1, self.predicate(yes), self.predicate(no))
        if isinstance(term, tuple) and term and (term[0] in _PREDICATES or
                (len(term) == 2 and term[0] == "in" and term[1] in _FLAGS)):
            return self.value(term, 1)
        raise ValueError("unsupported predicate")

    def value(self, term: Term, bits: int) -> z3.BitVecRef:
        if type(term) is int:
            return self.literal(term, bits)
        if not isinstance(term, tuple):
            raise ValueError("unsupported term")
        key = id(term), bits
        if key not in self.terms:
            self.terms[key] = term, _resize(self.translate(term, bits), bits)
        return self.terms[key][1]

    def translate(self, term: tuple, bits: int) -> z3.BitVecRef:
        match term:
            case ("in", str(name)):
                return self.symbol(term, 1 if name in _FLAGS else 64)
            case ("ENV",) | ("FRAME",):
                return self.symbol(term, 64)
            case ("b0", str(region), int(offset)):
                return self.symbol(("b0", region, offset), 8)
            case ("env0" | "frame0" | "mem0" as tag, int(offset), width):
                _bits(width)
                return _concat_le([self.symbol(("b0", tag[:-1], offset + i), 8)
                                   for i in range(width)])
            case ("hv", (_, str(region), int(_)), previous) if self.single_trace and region in ("env", "mem", "frame"):
                # Within this execution ByteMem emits a fresh epoch per effect.
                # A read of the same byte after the same effect sees the same
                # value. Its previous contents impose no constraint on it.
                self.value(previous, 8)
                self.abstract_effects = True
                return self.symbol(term, 8)
            case ("cat", tuple(parts)):
                return _concat_le([self.value(p, 8) for p in parts])
            case ("byte", child, int(i)) if i >= 0:
                high = 8 * i + 7
                return z3.Extract(high, 8 * i, self.value(child, high + 1))
            case ("lo" | "zx", width, child):
                return self.value(child, _bits(width))
            case ("sx", src, dst, child):
                source, dest = _bits(src), _bits(dst)
                if dest < source:
                    raise ValueError("invalid sign extension")
                return z3.SignExt(dest - source, self.value(child, source))
            case ("ins", width, old, new) if width in (1, 2):
                n = _bits(width)
                return z3.Concat(z3.Extract(63, n, self.value(old, 64)), self.value(new, n))
            case ("not" | "neg" as op, width, child):
                val = self.value(child, _bits(width))
                return ~val if op == "not" else -val
            case ("shl" | "shr" | "sar" as op, width, lhs, count):
                n = _bits(width)
                left = self.value(lhs, n)
                # Native count masking belongs to the decoder. The bitvector
                # shift saturates at the operand width, including for narrow
                # operands with a count wider than the operand itself.
                if type(count) is int and count >= 0:
                    amount = min(count, n)
                elif isinstance(count, tuple):
                    raw = self.value(count, max(n, 64))
                    amount = _resize(z3.If(z3.UGT(raw, n), self.literal(n, raw.size()), raw), n)
                else:
                    raise ValueError("invalid shift count")
                if op == "shl":
                    return left << amount
                return z3.LShR(left, amount) if op == "shr" else left >> amount
            case (str(op), width, lhs, rhs) if op in _BINARY:
                n = _bits(width)
                return _BINARY[op](self.value(lhs, n), self.value(rhs, n))
            case ("ite", cond, yes, no):
                return z3.If(self.predicate(cond) == 1, self.value(yes, bits), self.value(no, bits))
            case ("b2i", cond):
                return self.predicate(cond)
            case ("bnot", cond):
                return ~self.predicate(cond)
            case ("bor" | "bne" as op, a, b):
                x, y = self.predicate(a), self.predicate(b)
                return (x | y) if op == "bor" else (x ^ y)
            case ("Z" | "S" as op, width, child):
                n = _bits(width)
                val = self.value(child, n)
                return self.bit(val == 0) if op == "Z" else z3.Extract(n - 1, n - 1, val)
            case ("P", child):
                low = self.value(child, 8)
                return ~reduce(xor, (z3.Extract(i, i, low) for i in range(8)))
            case ("C" | "O" as flag, "neg", width, child):
                n = _bits(width)
                val = self.value(child, n)
                return self.bit(val != 0 if flag == "C" else val == 1 << (n - 1))
            case ("C" | "O" | "A" as flag, "sbb", width, a, b, carry):
                n = _bits(width)
                x, y = self.value(a, n), self.value(b, n)
                c = self.predicate(carry)
                if flag == "C":
                    return self.bit(z3.Or(z3.ULT(x, y), z3.And(x == y, c == 1)))
                r = x - y - z3.ZeroExt(n - 1, c)
                if flag == "A":
                    return z3.Extract(4, 4, x ^ y ^ r)
                return z3.Extract(n - 1, n - 1, (x ^ y) & (x ^ r))
            case ("O", "imul", width, a, b):
                n = _bits(width)
                x, y = self.value(a, n), self.value(b, n)
                product = z3.SignExt(n, x) * z3.SignExt(n, y)
                return self.bit(product != z3.SignExt(n, z3.Extract(n - 1, 0, product)))
            case ("C" | "O" | "A" as flag, "add" | "sub" as op, width, a, b):
                n = _bits(width)
                x, y = self.value(a, n), self.value(b, n)
                r = x + y if op == "add" else x - y
                if flag == "C":
                    return self.bit(z3.ULT(r, x) if op == "add" else z3.ULT(x, y))
                if flag == "A":
                    return z3.Extract(4, 4, x ^ y ^ r)
                overflow = (~(x ^ y) if op == "add" else x ^ y) & (x ^ r)
                return z3.Extract(n - 1, n - 1, overflow)
            case ("C" | "O" as flag, "shl" | "shr" | "sar" as op, width, a, int(c)):
                n = _bits(width)
                if not 0 < c < n or (flag == "O" and c != 1):
                    raise ValueError("undefined or preserved shift flag")
                x = self.value(a, n)
                if flag == "C":
                    i = n - c if op == "shl" else c - 1
                    return z3.Extract(i, i, x)
                sign = z3.Extract(n - 1, n - 1, x)
                if op == "shl":
                    return sign ^ z3.Extract(n - 2, n - 2, x)
                return sign if op == "shr" else self.literal(0, 1)
        raise ValueError("unsupported term")


_FAILURES = (ValueError, TypeError, OverflowError, RecursionError, z3.Z3Exception)


def check_path(conditions: Iterable[Condition], *, timeout_ms: int = 1000) -> PathStatus:
    """Check a conjunction of (predicate, outcome) pairs or State.cond triples."""
    try:
        if type(timeout_ms) is int and timeout_ms > 0 and isinstance(conditions, (list, tuple)) \
                and not conditions:
            return "sat"
        q = _Query(conditions, timeout_ms)
        # Cache only decisive checks of validated formulas. Z3 ASTs include
        # sorts and compare structurally; branch PCs have no logical meaning.
        assertions = tuple(q.solver.assertions())
        proofs = _LOCAL.proofs
        if assertions in proofs:
            proofs.move_to_end(assertions)
            return proofs[assertions]
        result = q.solver.check()
        if result == z3.unknown:
            return "unknown"
        status = "sat" if result == z3.sat else "unsat"
        proofs[assertions] = status
        if len(proofs) > 256:
            proofs.popitem(last=False)
        return status
    except _FAILURES:
        return "unknown"


def constant_value(term: Term, width: int, conditions: Iterable[Condition] = (), *,
                   timeout_ms: int = 1000, single_trace: bool = False) -> tuple[ValueStatus, int | None]:
    """Prove a unique unsigned value on a feasible abstract path.

    Use single_trace only for values and conditions from one exploration path
    whose memory effects have unique epochs. It admits post-effect bytes as
    fresh symbolic inputs. Cross-execution equality keeps the default.
    """
    try:
        bits = _bits(width)
        q = _Query(conditions, timeout_ms, single_trace=single_trace)
        feasible = q.solver.check()
        if feasible == z3.unsat:
            return "unsat", None
        if feasible != z3.sat:
            return "unknown", None
        value = q.value(term, bits)
        candidate = q.solver.model().eval(value, model_completion=True)
        q.solver.add(value != candidate)
        alternative = q.solver.check()
        if alternative == z3.unsat:
            return "constant", candidate.as_long()
        # Different assignments to abstract post-effect bytes are not
        # concrete counterexamples for the underlying helper or guest access.
        if alternative == z3.sat and not q.abstract_effects:
            return "varying", None
        return "unknown", None
    except _FAILURES:
        return "unknown", None


def unique_value(term: Term, width: int, conditions: Iterable[Condition] = (), *,
                 timeout_ms: int = 1000) -> int | None:
    """The proven unsigned constant, or None when no such proof was obtained."""
    return constant_value(term, width, conditions, timeout_ms=timeout_ms)[1]


def equivalent(left: Term, right: Term, width: int, conditions: Iterable[Condition] = (), *,
               timeout_ms: int = 1000) -> bool | None:
    """Universal equality for terms with shared entry inputs. None includes infeasible paths."""
    difference = ("sub", width, left, right)
    status, value = constant_value(("Z", width, difference), 1, conditions, timeout_ms=timeout_ms)
    if status in ("unsat", "unknown"):
        return None
    return status == "constant" and value == 1
