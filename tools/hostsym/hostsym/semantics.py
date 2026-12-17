"""Integer instruction semantics for x86-64 HostSym.

Memory is provided by the caller through read, write, and rip_addr methods.
Clients can opt into occurrence-specific uninterpreted instruction summaries.
Control flow is handled by the path explorer.
"""

from __future__ import annotations

from typing import Any

import capstone
from capstone import x86 as X

from .state import State, Term, binop, ins, is_const, lo, mask, sx, unop, zx

__all__ = ["Unsupported", "reg_info", "execute", "cond_of", "cc_of", "bnot", "CONCRETE",
           "FLAG_NAMES", "eval_cond", "apply_cc", "rd_reg", "wr_reg", "lea_addr"]

FLAG_NAMES = ("ZF", "SF", "CF", "OF", "PF", "AF")
CONCRETE = frozenset({"mov", "movabs", "movzx", "movsx", "movsxd", "lea", "add", "sub", "sbb", "imul", "and", "andn",
                      "or", "xor", "not", "neg", "inc", "dec", "test", "cmp", "shl", "shr",
                      "sar", "shlx", "shrx", "sarx", "nop"})


class Unsupported(Exception):
    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


_FAM: dict[str, tuple[str, int]] = {}
for _b, _names in {"rax": "rax eax ax al", "rbx": "rbx ebx bx bl", "rcx": "rcx ecx cx cl",
                   "rdx": "rdx edx dx dl", "rsi": "rsi esi si sil", "rdi": "rdi edi di dil",
                   "rbp": "rbp ebp bp bpl", "rsp": "rsp esp sp spl"}.items():
    for _n in _names.split():
        _FAM[_n] = (_b, 8 if _n.startswith("r") else 4 if _n.startswith("e") else
                    2 if len(_n) == 2 and _n[1] in "xip" else 1)
for _k in range(8, 16):
    for _suf, _w in (("", 8), ("d", 4), ("w", 2), ("b", 1)):
        _FAM[f"r{_k}{_suf}"] = (f"r{_k}", _w)


def reg_info(name: str) -> tuple[str, int]:
    """``"r12d"`` -> ``("r12", 4)``; raises :class:`Unsupported` for ah/bh/xmm/segment regs."""
    f = _FAM.get(name)
    if f is None:
        raise Unsupported(f"register:{name}")
    return f


# ---------------------------------------------------------------------------
# registers
# ---------------------------------------------------------------------------

# High-byte operands can appear in concrete arithmetic and moves. Keep the
# low-register interface used by LDST block recognition strict.
_HIGH_BYTE = {"ah": "rax", "bh": "rbx", "ch": "rcx", "dh": "rdx"}


def rd_reg(st: State, name: str) -> Term:
    if name in _HIGH_BYTE:
        return lo(1, binop("shr", 8, st.regs[_HIGH_BYTE[name]], 8))
    fam, w = reg_info(name)
    return lo(w, st.regs[fam])


def wr_reg(st: State, name: str, v: Term) -> None:
    if name in _HIGH_BYTE:
        family = _HIGH_BYTE[name]
        preserved = binop("and", 8, st.regs[family], mask(8) ^ 0xFF00)
        high_byte = binop("shl", 8, lo(1, v), 8)
        st.regs[family] = binop("or", 8, preserved, high_byte)
        return
    fam, w = reg_info(name)
    if fam in st.protected_registers:
        raise Unsupported(f"write:{fam}")
    if w == 8:
        st.regs[fam] = v
    elif w == 4:
        st.regs[fam] = zx(4, v)
    else:
        st.regs[fam] = ins(w, st.regs[fam], v)


# ---------------------------------------------------------------------------
# flags and conditions
# ---------------------------------------------------------------------------

def _parity(v: int) -> int:
    return 1 - (bin(v & 0xFF).count("1") & 1)


def _msb(v: int, w: int) -> int:
    return (v >> (8 * w - 1)) & 1


def _set_result_flags(st: State, w: int, r: Term) -> None:
    if is_const(r):
        st.flags["ZF"] = int(r == 0)
        st.flags["SF"] = _msb(r, w)
        st.flags["PF"] = _parity(r)
    else:
        st.flags["ZF"] = ("Z", w, r)
        st.flags["SF"] = ("S", w, r)
        st.flags["PF"] = ("P", r)


def _arith_flags(st: State, name: str, w: int, a: Term, b: Term, r: Term) -> None:
    """Flags of add/sub (cmp) with operands ``a``, ``b`` and result ``r``."""
    _set_result_flags(st, w, r)
    st.flags["AF"] = ("A", name, w, a, b)
    if is_const(a) and is_const(b):
        if name == "add":
            st.flags["CF"] = int(a + b > mask(w))
            st.flags["OF"] = int(_msb(a, w) == _msb(b, w) and _msb(r, w) != _msb(a, w))
        else:
            st.flags["CF"] = int(a < b)
            st.flags["OF"] = int(_msb(a, w) != _msb(b, w) and _msb(r, w) != _msb(a, w))
        st.flags["AF"] = int((((a ^ b ^ r) >> 4) & 1))
    elif b == 0:
        st.flags["CF"] = 0
        st.flags["OF"] = 0
    else:
        st.flags["CF"] = ("C", name, w, a, b)
        st.flags["OF"] = ("O", name, w, a, b)


def _shift(st: State, ci: Any, mem: Any) -> None:
    dst, count = ci.operands
    w = dst.size
    m = ci.mnemonic
    x = _rd_op(st, ci, dst, mem, w)
    c = binop("and", 1, _rd_op(st, ci, count, mem), 63 if w == 8 else 31)
    if c == 0:
        if w == 4 and dst.type == X.X86_OP_REG:
            _wr_op(st, ci, dst, x, mem)
        return
    before = st.flags.copy() if not is_const(c) else None
    result = binop(m, w, x, c)
    _set_result_flags(st, w, result)

    # The last bit shifted out is the sign or low bit immediately before
    # the last single-bit shift. SAR keeps extending the sign past the width.
    previous = binop(m, w, x, binop("sub", 1, c, 1))
    if m == "shl":
        carry = _msb(previous, w) if is_const(previous) else ("S", w, previous)
    else:
        carry = previous & 1 if is_const(previous) else bnot(("Z", 1, binop("and", w, previous, 1)))
    if w < 4 and m != "sar":
        undefined = ("undef", "CF", m, w, x, c, st.steps)
        if is_const(c):
            if c >= 8 * w:
                carry = undefined
        else:
            carry = ("ite", ("C", "sub", 1, c, 8 * w), carry, undefined)
    st.flags["CF"] = carry
    undefined = ("undef", "OF", m, w, x, c, st.steps)
    if is_const(c) and c != 1:
        st.flags["OF"] = undefined
    else:
        if is_const(x):
            sign = _msb(x, w)
            if m == "shl":
                overflow = sign ^ _msb(x << 1, w)
            else:
                overflow = sign if m == "shr" else 0
        else:
            overflow = ("O", m, w, x, 1) if m != "sar" else 0
        st.flags["OF"] = overflow if c == 1 else ("ite", ("Z", 1, binop("sub", 1, c, 1)), overflow, undefined)
    st.flags["AF"] = ("undef", "AF", m, w, x, c, st.steps)
    if before is not None:
        zero = ("Z", 1, c)
        for flag in FLAG_NAMES:
            st.flags[flag] = ("ite", zero, before[flag], st.flags[flag])
    _wr_op(st, ci, dst, result, mem)


def _logic_flags(st: State, w: int, r: Term, ci: Any) -> None:
    _set_result_flags(st, w, r)
    st.flags["CF"] = 0
    st.flags["OF"] = 0
    st.flags["AF"] = ("undef", "AF", ci.mnemonic, w, r, st.steps)


def bnot(x: Term) -> Term:
    if is_const(x):
        return 1 - x
    if x[0] == "bnot":
        return x[1]
    return ("bnot", x)


def _bor(x: Term, y: Term) -> Term:
    if is_const(x):
        return 1 if x else y
    if is_const(y):
        return 1 if y else x
    if x == y:
        return x
    return ("bor",) + tuple(sorted((x, y), key=hash))


def _bne(x: Term, y: Term) -> Term:
    if is_const(x) and is_const(y):
        return int(x != y)
    if is_const(x):
        return bnot(y) if x else y
    if is_const(y):
        return bnot(x) if y else x
    if x == y:
        return 0
    return ("bne",) + tuple(sorted((x, y), key=hash))


_CC_POS = {"e": "e", "z": "e", "ne": "e", "nz": "e", "l": "l", "nge": "l", "ge": "l", "nl": "l",
           "le": "le", "ng": "le", "g": "le", "nle": "le", "b": "b", "c": "b", "nae": "b",
           "ae": "b", "nb": "b", "nc": "b", "be": "be", "na": "be", "a": "be", "nbe": "be",
           "s": "s", "ns": "s", "o": "o", "no": "o", "p": "p", "pe": "p", "np": "p", "po": "p"}
_CC_NEG = {"ne", "nz", "ge", "nl", "g", "nle", "ae", "nb", "nc", "a", "nbe", "ns", "no", "np",
           "po"}


def cc_of(mnemonic: str, prefix: str) -> tuple[str, bool]:
    """``("jne", "j")`` -> ``("e", False)``: the positive condition and its polarity."""
    s = mnemonic[len(prefix):]
    if s not in _CC_POS:
        raise Unsupported(f"cc:{mnemonic}")
    return _CC_POS[s], s not in _CC_NEG


def eval_cond(st: State, cc: str) -> Term:
    """Truth term (0/1 int or a boolean term) of the positive condition ``cc``."""
    f = st.flags
    if cc == "e":
        return f["ZF"]
    if cc == "l":
        return _bne(f["SF"], f["OF"])
    if cc == "le":
        return _bor(f["ZF"], _bne(f["SF"], f["OF"]))
    if cc == "b":
        return f["CF"]
    if cc == "be":
        return _bor(f["CF"], f["ZF"])
    if cc == "s":
        return f["SF"]
    if cc == "o":
        return f["OF"]
    if cc == "p":
        return f["PF"]
    raise Unsupported(f"cc:{cc}")  # pragma: no cover


def cond_of(st: State, mnemonic: str, prefix: str) -> Term:
    """Truth term of a jcc/setcc/cmovcc condition (polarity applied)."""
    cc, pos = cc_of(mnemonic, prefix)
    t = eval_cond(st, cc)
    return t if pos else bnot(t)


def apply_cc(st: State, t: Term) -> Term:
    """Use what the path already decided about ``t`` (its condition list)."""
    if is_const(t):
        return t
    if not st.known:
        return t
    if t in st.known:
        return int(st.known[t])
    if t[0] == "bnot" and t[1] in st.known:
        return int(not st.known[t[1]])
    return t


# ---------------------------------------------------------------------------
# operands
# ---------------------------------------------------------------------------

def _rd_op(st: State, ci: Any, op: Any, mem: Any, w: int | None = None) -> Term:
    if op.type == X.X86_OP_REG:
        return rd_reg(st, ci.reg_name(op.reg))
    if op.type == X.X86_OP_IMM:
        return op.imm & mask(w or op.size or 8)
    if op.type == X.X86_OP_MEM:
        return mem.read(st, ci, op, w or op.size)
    raise Unsupported("operand")


def _wr_op(st: State, ci: Any, op: Any, v: Term, mem: Any) -> None:
    if op.type == X.X86_OP_REG:
        wr_reg(st, ci.reg_name(op.reg), v)
    elif op.type == X.X86_OP_MEM:
        mem.write(st, ci, op, op.size, v)
    else:
        raise Unsupported("operand")


def lea_addr(st: State, ci: Any, op: Any) -> Term:
    """The effective address term of memory operand ``op`` (no RIP)."""
    mo = op.mem
    if mo.segment != 0:
        raise Unsupported("segment")
    a: Term = 0
    if mo.base == X.X86_REG_EIP:
        a = ci.address + ci.size
    elif mo.base != 0:
        a = rd_reg(st, ci.reg_name(mo.base))
    # SIB index 4 without REX.X means no index, printed as RIZ/EIZ by Capstone.
    idx = ci.reg_name(mo.index) if mo.index else ""
    if idx and idx not in ("riz", "eiz"):
        iv = rd_reg(st, idx)
        if mo.scale != 1:
            iv = binop("mul", 8, iv, mo.scale)
        a = binop("add", 8, a, iv)
    return zx(ci.addr_size, lo(ci.addr_size, binop("add", 8, a, mo.disp & mask(8))))


# ---------------------------------------------------------------------------
# instructions
# ---------------------------------------------------------------------------

def execute(st: State, ci: Any, mem: Any, *, allow_lock: bool = False,
            allow_uninterpreted: bool = True) -> None:
    """Execute one non-control instruction on ``st`` (raises :class:`Unsupported`)."""
    m = ci.mnemonic
    ops = ci.operands
    if m == "nop" or m.startswith("nop"):
        return
    if ci.prefix[0] == 0xF0 or m.startswith("lock "):
        if not allow_lock:  # lock (rep/repne string forms are refused by mnemonic)
            raise Unsupported(f"prefix:{m}")
        m = m.removeprefix("lock ")
    if m in ("mov", "movabs"):
        a, b = ops
        v = _rd_op(st, ci, b, mem, a.size)
        _wr_op(st, ci, a, v, mem)
        return
    if m in ("movzx", "movsx", "movsxd"):
        a, b = ops
        v = _rd_op(st, ci, b, mem)
        v = zx(b.size, v) if m == "movzx" else sx(b.size, a.size, v)
        _wr_op(st, ci, a, lo(a.size, v), mem)
        return
    if m == "lea":
        a, b = ops
        if b.mem.base == X.X86_REG_RIP:
            v = mem.rip_addr(st, ci, b)
        else:
            v = lea_addr(st, ci, b)
        _wr_op(st, ci, a, lo(a.size, v), mem)
        return
    if m == "sbb":
        dst, src = ops
        w = dst.size
        x = _rd_op(st, ci, dst, mem, w)
        y = _rd_op(st, ci, src, mem, w)
        carry = st.flags["CF"]
        borrow = carry if is_const(carry) else ("b2i", carry)
        r = binop("sub", w, binop("sub", w, x, y), borrow)
        _set_result_flags(st, w, r)
        if is_const(x) and is_const(y) and is_const(carry):
            st.flags["CF"] = int(x < y + carry)
            st.flags["OF"] = _msb((x ^ y) & (x ^ r), w)
            st.flags["AF"] = ((x ^ y ^ r) >> 4) & 1
        else:
            for flag, tag in (("CF", "C"), ("OF", "O"), ("AF", "A")):
                st.flags[flag] = (tag, "sbb", w, x, y, carry)
        _wr_op(st, ci, dst, r, mem)
        return
    if m == "imul" and len(ops) in (2, 3):
        dst = ops[0]
        w = dst.size
        a = _rd_op(st, ci, ops[-2], mem, w)
        b = _rd_op(st, ci, ops[-1], mem, w)
        r = binop("mul", w, a, b)
        if is_const(a) and is_const(b):
            sign = 1 << (8 * w - 1)
            product = ((a ^ sign) - sign) * ((b ^ sign) - sign)
            overflow = int(not -sign <= product < sign)
        else:
            overflow = ("O", "imul", w, a, b)
        st.flags["CF"] = st.flags["OF"] = overflow
        for flag in ("PF", "AF", "ZF", "SF"):
            st.flags[flag] = ("undef", flag, m, w, a, b, st.steps)
        _wr_op(st, ci, dst, r, mem)
        return
    if m == "andn":
        dst, left, right = ops
        w = dst.size
        r = binop("and", w, unop("not", w, _rd_op(st, ci, left, mem, w)),
                  _rd_op(st, ci, right, mem, w))
        _logic_flags(st, w, r, ci)
        st.flags["PF"] = ("undef", "PF", m, w, r, st.steps)
        _wr_op(st, ci, dst, r, mem)
        return
    if m in ("add", "sub", "and", "or", "xor", "test", "cmp"):
        a, b = ops
        w = a.size
        if m == "xor" and a.type == b.type == X.X86_OP_REG and a.reg == b.reg:
            x = y = 0
        else:
            x = _rd_op(st, ci, a, mem, w)
            y = _rd_op(st, ci, b, mem, w)
            if b.type == X.X86_OP_IMM:
                y = (b.imm & mask(8)) & mask(w)  # sign-extended imm, truncated to w
        name = {"test": "and", "cmp": "sub"}.get(m, m)
        r = binop(name, w, x, y)
        if name in ("add", "sub"):
            _arith_flags(st, name, w, x, y, r)
        else:
            _logic_flags(st, w, r, ci)
        if m not in ("test", "cmp"):
            _wr_op(st, ci, a, r, mem)
        return
    if m in ("inc", "dec"):
        (a,) = ops
        w = a.size
        x = _rd_op(st, ci, a, mem, w)
        name = "add" if m == "inc" else "sub"
        r = binop(name, w, x, 1)
        cf = st.flags["CF"]
        _arith_flags(st, name, w, x, 1, r)
        st.flags["CF"] = cf
        _wr_op(st, ci, a, r, mem)
        return
    if m in ("not", "neg"):
        (a,) = ops
        w = a.size
        x = _rd_op(st, ci, a, mem, w)
        r = unop(m, w, x)
        if m == "neg":
            _arith_flags(st, "sub", w, 0, x, r)
            if not is_const(x):
                st.flags["CF"] = ("C", "neg", w, x)
                st.flags["OF"] = ("O", "neg", w, x)
        _wr_op(st, ci, a, r, mem)
        return
    if m in ("shlx", "shrx", "sarx"):
        dst, src, count = ops
        w = dst.size
        value = _rd_op(st, ci, src, mem, w)
        amount = binop("and", 1, _rd_op(st, ci, count, mem), 8 * w - 1)
        _wr_op(st, ci, dst, binop(m[:-1], w, value, amount), mem)
        return
    if m in ("shl", "shr", "sar") and len(ops) == 2 and (ops[0].type == X.X86_OP_REG or
            (ops[0].size in (4, 8) and ops[1].type == X.X86_OP_IMM)):
        _shift(st, ci, mem)
        return
    if m.startswith("set") and len(ops) == 1 and ops[0].size == 1:
        t = apply_cc(st, cond_of(st, m, "set"))
        _wr_op(st, ci, ops[0], t if is_const(t) else ("b2i", t), mem)
        return
    if m.startswith("cmov") and len(ops) == 2 and ops[0].type == X.X86_OP_REG:
        a, b = ops
        w = a.size
        t = apply_cc(st, cond_of(st, m, "cmov"))
        x = _rd_op(st, ci, a, mem, w)
        y = _rd_op(st, ci, b, mem, w)
        if is_const(t):
            r = y if t else x
        elif x == y:
            r = x
        else:
            r = ("ite", t, y, x)
        _wr_op(st, ci, a, r, mem)  # 32-bit cmov zero-extends even when false
        return
    if not allow_uninterpreted:
        raise Unsupported(f"mnemonic:{m}")
    _uninterpreted(st, ci, mem)


_FLAG_BITS = {"CF": "CF", "PF": "PF", "AF": "AF", "ZF": "ZF", "SF": "SF", "OF": "OF"}


def _eflags(ci: Any) -> tuple[list[str], list[str]]:
    ef = ci.eflags
    rd: list[str] = []
    wr: list[str] = []
    for nm in dir(X):
        if not nm.startswith("X86_EFLAGS_"):
            continue
        parts = nm[len("X86_EFLAGS_"):].split("_", 1)
        if len(parts) != 2 or parts[1] not in _FLAG_BITS:
            continue
        if ef & getattr(X, nm):
            (rd if parts[0] == "TEST" else wr).append(parts[1])
    return sorted(set(rd)), sorted(set(wr))


_EF_CACHE: dict[int, tuple[list[str], list[str]]] = {}


def _uninterpreted(st: State, ci: Any, mem: Any) -> None:
    m = ci.mnemonic
    ops = ci.operands
    if m in ("push", "pop", "pushfq", "popfq", "leave", "enter", "cpuid", "rdtsc", "rdtscp",
             "rdrand", "rdseed", "rdpmc", "syscall",
             "xchg", "cmpxchg", "xadd", "hlt", "ud2", "lfence", "mfence", "sfence") or \
            m.startswith("rep") or m.startswith("lods") or m.startswith("stos") or \
            m.startswith("movs") and m not in ("movsx", "movsxd"):
        raise Unsupported(f"mnemonic:{m}")
    try:
        rr, rw = ci.regs_access()
    except capstone.CsError as e:  # pragma: no cover
        raise Unsupported(f"regs_access:{m}") from e
    explicit = {ci.reg_name(o.reg) for o in ops if o.type == X.X86_OP_REG}
    imp_r = sorted(n for n in (ci.reg_name(r) for r in rr)
                   if n not in explicit and n not in ("rflags", "eflags", "flags"))
    imp_w = sorted(n for n in (ci.reg_name(r) for r in rw)
                   if n not in explicit and n not in ("rflags", "eflags", "flags"))
    key = ci.eflags
    ef = _EF_CACHE.get(key)
    if ef is None:
        ef = _EF_CACHE[key] = _eflags(ci)
    f_rd, f_wr = ef
    # An opaque rotate or double shift can preserve its incoming flags.
    # A matching instruction is equivalent only for matching inputs.
    if m in ("rol", "ror", "rcl", "rcr", "shld", "shrd", "shl", "shr", "sar"):
        f_rd = sorted(set(f_rd) | set(f_wr))
    inputs: list[Term] = []
    sig: list[Any] = [m]
    for o in ops:
        acc = getattr(o, "access", 0)
        sig.append((o.type, o.size))
        if o.type == X.X86_OP_IMM:
            inputs.append(o.imm & mask(8))
        elif (acc & capstone.CS_AC_READ) or acc == 0 or m.startswith("cmov") or \
                m in ("bsr", "bsf"):  # conditional destinations depend on their old value
            inputs.append(_rd_op(st, ci, o, mem))
        else:
            inputs.append(None)
    for n in imp_r:
        inputs.append(rd_reg(st, n))
    for f in f_rd:
        inputs.append(st.flags[f])
    # Capstone does not identify every architecturally undefined result
    # (e.g. BSF/BSR destination with zero input, IMUL status flags). Two
    # executions may differ even with identical register and memory inputs.
    st.uninterpreted_count += 1
    sig_t = tuple(sig)
    in_t = (*inputs, ("occurrence", st.uninterpreted_count))
    j = 0
    for o in ops:
        acc = getattr(o, "access", 0)
        if o.type != X.X86_OP_IMM and (acc & capstone.CS_AC_WRITE):
            _wr_op(st, ci, o, ("uf", sig_t, in_t, j, o.size), mem)
        j += 1
    for n in imp_w:
        fam, w = reg_info(n)
        wr_reg(st, n, ("uf", sig_t, in_t, n, w))
    for f in f_wr:
        st.flags[f] = ("uf", sig_t, in_t, f)
