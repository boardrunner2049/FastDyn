import pytest
import z3

from hostsym.engine import execute_bytes
from hostsym.solver import check_path, constant_value, equivalent, unique_value
from hostsym.state import ByteMem


X = ("in", "rax")
Y = ("in", "rbx")


def equals(term, value, width):
    return ("Z", width, ("sub", width, term, value))


@pytest.mark.parametrize("a,b,borrow", [
    (0, 0, True), (0x80, 0x7F, True), (0x7F, 0xFF, True), (0x10, 1, False),
])
def test_sbb_symbolic_borrow(a, b, borrow):
    path = [(equals(X, a, 1), True), (equals(Y, b, 1), True), (("in", "CF"), borrow)]
    st, = execute_bytes(bytes.fromhex("18d8")).exits()  # sbb al,bl
    r = (a - b - borrow) & 0xFF
    assert unique_value(st.regs["rax"], 1, path) == r
    expected = {"CF": a < b + borrow, "OF": bool((a ^ b) & (a ^ r) & 0x80),
                "AF": bool((a ^ b ^ r) & 0x10), "SF": r >= 128,
                "ZF": r == 0, "PF": r.bit_count() % 2 == 0}
    for flag, value in expected.items():
        assert unique_value(st.flags[flag], 1, path) == int(value)


@pytest.mark.parametrize("a,b", [(0x80000000, -1), (0x7FFFFFFF, 2), (-2, -3), (0, -1)])
def test_signed_imul_symbolic_overflow(a, b):
    path = [(equals(X, a, 4), True), (equals(Y, b, 4), True)]
    st, = execute_bytes(bytes.fromhex("0fafc3")).exits()  # imul eax,ebx
    product = (a if a < 0x80000000 else a - (1 << 32)) * b
    assert unique_value(st.regs["rax"], 8, path) == product & 0xFFFFFFFF
    overflow = int(not -(1 << 31) <= product < (1 << 31))
    for flag in ("CF", "OF"):
        assert unique_value(st.flags[flag], 1, path) == overflow
    for flag in ("AF", "SF", "ZF", "PF"):
        assert unique_value(st.flags[flag], 1, path) is None


def test_proof_requires_satisfiability_and_excludes_an_alternate_value():
    # x >= 9 and x < 10 in the low byte. The upper bytes remain free.
    path = [(("C", "sub", 1, X, 9), False, 0x12), (("C", "sub", 1, X, 10), True, 0x18)]
    assert check_path(iter(path)) == "sat"
    assert constant_value(X, 1, path) == ("constant", 9)
    assert constant_value(X, 2, path) == ("varying", None)
    assert equivalent(X, 9, 1, path) is True
    assert equivalent(X, 9, 2, path) is False
    impossible = [*path, (equals(X, 9, 1), False)]
    assert check_path(impossible) == "unsat"
    assert constant_value(1, 1, impossible) == ("unsat", None)
    assert equivalent(1, 1, 1, impossible) is None


@pytest.mark.parametrize("region", ["mem", "frame", "env"])
def test_initial_memory_reads_share_bytes_and_overlapping_writes(region):
    memory = ByteMem(region)
    path = [(equals(memory.read(-1, 4), 0xFE654321, 4), True)]
    assert unique_value(memory.read(0, 2), 2, path) == 0x6543
    memory.write(1, 1, 0x7F)
    assert unique_value(memory.read(-1, 4), 4, path) == 0xFE7F4321
    assert unique_value(("b0", "independent", 2), 1, path) is None


def test_subregisters_sign_extension_and_little_endian_projection():
    cond = [(equals(X, 0xBADC00008012ABCD, 8), True)]
    assert unique_value(("sx", 2, 4, X), 8, cond) == 0xFFFFABCD
    assert unique_value(("sx", 2, 8, X), 8, cond) == 0xFFFFFFFFFFFFABCD
    assert unique_value(("zx", 4, X), 8, cond) == 0x8012ABCD
    assert unique_value(("ins", 2, X, 0x99), 8, cond) == 0xBADC000080120099
    assert unique_value(("byte", X, 5), 1, cond) == 0
    assert unique_value(("byte", X, 6), 1, cond) == 0xDC
    assert unique_value(("cat", (("byte", X, 7), ("byte", X, 2))), 2, cond) == 0x12BA
    assert unique_value(("lo", 1, X), 4, cond) == 0xCD


@pytest.mark.parametrize("op", ["add", "sub"])
@pytest.mark.parametrize("width,a,b", [
    (1, 0x7F, 1), (1, 0x80, 1), (1, 0xFF, 1), (2, 0, 1),
    (4, 0x80000000, 0x80000000), (8, (1 << 64) - 1, 0xF0),
])
def test_arithmetic_flags_at_operand_width(op, width, a, b):
    sign = 1 << (8 * width - 1)
    modulo = 2 * sign
    actual = a + b if op == "add" else a - b
    result = actual % modulo
    sa = (a ^ sign) - sign
    sb = (b ^ sign) - sign
    signed = sa + sb if op == "add" else sa - sb
    expected = [int(actual != result), int(not -sign <= signed < sign),
                ((a ^ b ^ result) >> 4) & 1, int(result == 0),
                int(result >= sign), int((result & 255).bit_count() % 2 == 0)]
    r = (op, width, X, Y)
    flags = [(flag, op, width, X, Y) for flag in ("C", "O", "A")]
    flags.extend([("Z", width, r), ("S", width, r), ("P", r)])
    cond = [(equals(X, a, width), True), (equals(Y, b, width), True)]
    assert unique_value(("cat", tuple(flags)), len(flags), cond) == int.from_bytes(expected, "little")
    assert unique_value(r, width, cond) == result


def test_shift_results_and_defined_flags():
    x = 0x80000003
    cond = [(equals(X, x, 4), True)]
    for op, expected, carry, overflow in [
        ("shl", 6, 1, 1), ("shr", 0x40000001, 1, 1), ("sar", 0xC0000001, 1, 0),
    ]:
        assert unique_value((op, 4, X, 1), 8, cond) == expected
        assert unique_value(("C", op, 4, X, 1), 1, cond) == carry
        assert unique_value(("O", op, 4, X, 1), 1, cond) == overflow
        assert constant_value(("O", op, 4, X, 2), 1, cond) == ("unknown", None)
    assert unique_value(("C", "shl", 4, X, 2), 1, cond) == 0
    assert unique_value(("C", "shr", 4, X, 2), 1, cond) == 1


def test_bitvector_identities_and_conditionals_on_all_inputs():
    minus_x = ("neg", 8, X)
    assert equivalent(("add", 8, X, minus_x), 0, 8) is True
    assert equivalent(("not", 8, minus_x), ("sub", 8, X, 1), 8) is True
    assert equivalent(("mul", 8, X, 2), ("shl", 8, X, 1), 8) is True
    assert equivalent(("or", 8, X, ("and", 8, X, Y)), X, 8) is True
    assert equivalent(("xor", 8, ("xor", 8, X, Y), Y), X, 8) is True
    cf = ("in", "CF")
    sf = ("in", "SF")
    test = ("bor", cf, ("bne", sf, ("bnot", cf)))
    assert unique_value(("ite", test, X, 24), 1, [(test, False)]) == 24
    assert equivalent(("b2i", test), ("ite", test, 1, 0), 8) is True
    assert equivalent(("C", "neg", 4, X), ("bnot", ("Z", 4, X)), 1) is True
    assert equivalent(("O", "neg", 4, X), equals(X, 0x80000000, 4), 1) is True


@pytest.mark.parametrize("term", [
    ("uf", ("rdrand",), (), 0, 4), ("undef", "OF", "shl", 4, X, 2),
    ("hmem", 0, X, 4), ("clob", "call", 3, "rax"), ("gld", 0, 1, X, 3, 4),
    ("ret", 2, ("helper", "a", 0)), ("hv", 3, 0), ("unmodeled", X),
])
def test_ambiguous_dynamic_observations_do_not_establish_equality(term):
    assert equivalent(term, term, 4) is None
    assert constant_value(term, 4) == ("unknown", None)
    assert check_path([(equals(term, term, 4), False)]) == "unknown"


def test_havoced_bytes_with_identical_old_values_have_distinct_terms():
    mem = ByteMem("mem", {0: 0xCC, 1: 0xCC})
    mem.havoc(0)
    assert mem.byte(0) != mem.byte(1)
    assert equivalent(mem.byte(0), mem.byte(1), 1) is None


def test_malformed_conditions_and_solver_unknown_are_inconclusive(monkeypatch):
    assert check_path([(X, True)]) == "unknown"
    assert check_path([(0, None)]) == "unknown"
    assert check_path([], timeout_ms=0) == "unknown"
    assert constant_value(0, 0) == ("unknown", None)
    # Simulate Z3 returning unknown (e.g. a timeout), at each independent check.
    monkeypatch.setattr(z3.Solver, "check", lambda self: z3.unknown)
    assert check_path([(equals(X, 0xFF6CD518B602959E, 8), True)]) == "unknown"
    assert constant_value(1, 1) == ("unknown", None)


def test_timeout_on_uniqueness_check_discards_the_first_model(monkeypatch):
    original = z3.Solver.check
    checks = 0

    def check_once(solver):
        nonlocal checks
        checks += 1
        return original(solver) if checks == 1 else z3.unknown

    monkeypatch.setattr(z3.Solver, "check", check_once)
    assert constant_value(X, 8) == ("unknown", None)
    assert checks == 2

def test_fact_on_one_trace_keeps_each_post_effect_byte_independent():
    mem = ByteMem("env", {0: 0, 1: 0})
    mem.havoc(("ldst", 0, 0))
    after = mem.byte(0)
    guards = [(equals(after, 7, 1), True)]
    assert constant_value(after, 1, guards, single_trace=True) == ("constant", 7)
    assert constant_value(mem.byte(1), 1, guards, single_trace=True) == ("unknown", None)
    mem.havoc(("ldst", 1, 1))
    assert constant_value(mem.byte(0), 1, guards, single_trace=True) == ("unknown", None)
    assert constant_value(0, 4, guards, single_trace=True) == ("constant", 0)
    assert constant_value(0, 4, guards + [(equals(after, 8, 1), True)], single_trace=True) == ("unsat", None)
    assert constant_value(after, 1, guards) == ("unknown", None)
    assert equivalent(after, after, 1, guards) is None


@pytest.mark.parametrize("code,count,value,expected,carry,zero", [
    ("d3e0", 32, 0xFFFFFFFF00000001, 1, 1, 0),
    ("48d3e0", 32, 1, 1 << 32, 0, 0),
    ("d3e8", 1, 1, 0, 1, 1),
    ("d3f8", 31, 0x80000000, 0xFFFFFFFF, 0, 0),
    ("d2f8", 31, 0x1280, 0x12FF, 1, 0),
])
def test_register_count_shift_on_symbolic_path(code, count, value, expected, carry, zero):
    # cmp eax,-1 establishes CF=1 and ZF=0 at the masked-zero test input.
    st, = execute_bytes(bytes.fromhex("83f8ff" + code)).exits()
    path = [(equals(X, value, 8), True), (equals(("in", "rcx"), count, 1), True)]
    assert unique_value(st.regs["rax"], 8, path) == expected
    assert unique_value(st.flags["ZF"], 1, path) == zero
    assert unique_value(st.flags["CF"], 1, path) == carry


def test_prior_compare_remains_observable_through_variable_shift():
    # With CL zero, changing CMP changes SETE. With CL one, the shift defines ZF.
    left, = execute_bytes(bytes.fromhex("39ff d3e0 0f94c2")).exits()
    right, = execute_bytes(bytes.fromhex("39f7 d3e0 0f94c2")).exits()
    assert equivalent(left.regs["rdx"], right.regs["rdx"], 1, ()) is False
    path = [(equals(("in", "rcx"), 1, 1), True)]
    assert equivalent(left.regs["rdx"], right.regs["rdx"], 1, path) is True


@pytest.mark.parametrize("opcode,value,count,expected", [
    ("c4e271f7d0", 3, 33, 6), ("c4e273f7d0", 0x80000000, 31, 1),
    ("c4e2f2f7d0", 0x8000000000000000, 127, 0xFFFFFFFFFFFFFFFF),
])
def test_bmi2_shift_preserves_all_flags(opcode, value, count, expected):
    st, = execute_bytes(bytes.fromhex(opcode)).exits()
    path = [(equals(X, value, 8), True), (equals(("in", "rcx"), count, 8), True)]
    assert unique_value(st.regs["rdx"], 8, path) == expected
    for flag in ("CF", "OF", "AF", "ZF", "SF", "PF"):
        assert st.flags[flag] == ("in", flag)
