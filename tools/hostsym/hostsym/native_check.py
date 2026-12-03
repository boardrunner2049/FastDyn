"""Compare the model of x86-64 instructions against execution on a native x86-64 host."""

from __future__ import annotations

import ctypes
import mmap
import platform
import random
from collections.abc import Iterable
from typing import Any

import capstone

from .semantics import CONCRETE, Unsupported, execute
from .state import State, is_const

_HEAD = bytes.fromhex("4989fb" "498b03" "498b4b08" "498b5310" "52" "9d")
_TAIL = bytes.fromhex("9c" "5a" "498903" "49894b08" "49895310" "c3")
_FLAGBIT = {"CF": 0, "PF": 2, "AF": 4, "ZF": 6, "SF": 7, "OF": 11}
_EDGE = [0, 1, 2, 0x7F, 0x80, 0xFF, 0x7FFF, 0x8000, 0xFFFF, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF,
         0x7FFFFFFFFFFFFFFF, 0x8000000000000000, 0xFFFFFFFFFFFFFFFF, 0x100000000, 0x12345678]


def forms() -> list[bytes]:
    """Every concretely modelled form, on eax/ecx (rax/rcx, ax/cx, al/cl)."""
    out: list[str] = []
    rr = {"add": 0x01, "or": 0x09, "and": 0x21, "sbb": 0x19, "sub": 0x29, "xor": 0x31, "cmp": 0x39,
          "test": 0x85, "mov": 0x89}
    for opc in rr.values():
        out += [f"{opc:02x}c8", f"48{opc:02x}c8", f"66{opc:02x}c8", f"{opc - 1:02x}c8"]
    # Read/write bits 8..15 alongside their low-byte aliases, checking
    # untouched bits in the 64-bit destination and architectural flags.
    out += ["0fb6c5", "88cc", "88e8", "00ec", "80fc80", "0f94c4"]
    out += ["31c0", "85c0", "29c0", "4831c0"]
    out += ["19c0", "4819c0", "0fafc1", "480fafc1", "660fafc1",
            "6bc180", "486bc1ff", "6669c13412", "4869c1ffffffff"]
    out += ["c4e278f2c1", "c4e2f0f2c0"]  # BMI1: andn eax,eax,ecx; andn rax,rcx,rax
    for ext in (0, 1, 3, 4, 5, 6, 7):
        m = 0xC0 | (ext << 3)
        for ib in (0x00, 0x01, 0x7F, 0x80, 0xFF, 0xF8):
            out += [f"83{m:02x}{ib:02x}", f"4883{m:02x}{ib:02x}", f"6683{m:02x}{ib:02x}",
                    f"80{m:02x}{ib:02x}"]
        out += [f"81{m:02x}78563412", f"81{m:02x}000000fc", f"4881{m:02x}000000f0"]
    for one in ("ffc0", "ffc8", "f7d0", "f7d8"):
        out += [one, "48" + one, "66" + one, "fe" + one[2:] if one.startswith("ff")
                else "f6" + one[2:]]
    for ext in (4, 5, 7):  # shl shr sar
        m = 0xC0 | (ext << 3)
        for ib in (0, 1, 2, 5, 31, 32):
            out += [f"c1{m:02x}{ib:02x}", f"48c1{m:02x}{ib:02x}"]
        out += [f"48c1{m:02x}3f"]
    out += ["0fb6c1", "0fb7c1", "0fbec1", "0fbfc1", "480fb6c1", "480fbfc1", "4863c1",
            "660fb6c1", "660fbec1"]
    out += ["8d0408", "488d0408", "488d444810", "8d41fd", "488d84c878563412", "8d4401ff"]
    out += ["b878563412", "48b8efcdab8967452301", "48c7c0f0ffffff", "66b83412", "b0a5",
            "89c8", "4889c8"]
    for cc in range(16):
        out += [f"0f{0x90 + cc:02x}c0", f"0f{0x40 + cc:02x}c1", f"480f{0x40 + cc:02x}c1",
                f"660f{0x40 + cc:02x}c1"]
    return [bytes.fromhex(x) for x in out]


class _NoMem:
    def read(self, *a: Any) -> Any:
        raise Unsupported("memory")

    write = read
    rip_addr = read


class _Native:
    def __init__(self) -> None:
        self.m = mmap.mmap(-1, 1 << 16, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
        self.addr = ctypes.addressof(ctypes.c_char.from_buffer(self.m))
        self.ftype = ctypes.CFUNCTYPE(None, ctypes.c_void_p)
        self.io = (ctypes.c_uint64 * 3)()

    def run(self, code: bytes, rax: int, rcx: int, flags: int) -> tuple[int, int, int]:
        prog = _HEAD + code + _TAIL
        self.m.seek(0)
        self.m.write(prog)
        self.io[0], self.io[1], self.io[2] = rax, rcx, flags
        self.ftype(self.addr)(ctypes.addressof(self.io))
        return self.io[0], self.io[1], self.io[2]


def _model(ci: Any, rax: int, rcx: int, flags: int) -> tuple[int, int, dict[str, Any]]:
    st = State.initial()
    st.regs["rax"] = rax
    st.regs["rcx"] = rcx
    for f, bit in _FLAGBIT.items():
        st.flags[f] = (flags >> bit) & 1
    execute(st, ci, _NoMem())
    return st.regs["rax"], st.regs["rcx"], st.flags


def native_check(trials: int = 48, seed: int = 20261117,
                 only: Iterable[bytes] | None = None) -> dict[str, Any]:
    """Run every form natively and in the model; return counts and the first failures."""
    if platform.machine() not in ("x86_64", "AMD64"):
        return {"status": "not_run", "reason": f"host {platform.machine()} is not x86-64"}
    try:
        nat = _Native()
    except (OSError, ValueError) as e:  # pragma: no cover - hardened hosts
        return {"status": "not_run", "reason": f"mmap(PROT_EXEC) failed: {e}"}
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
    md.detail = True
    rnd = random.Random(seed)
    fails: list[dict[str, Any]] = []
    n_forms = n_trials = n_flag_checks = 0
    mnems: set[str] = set()
    skipped_features: set[str] = set()
    bmi1 = None
    for code in (list(only) if only is not None else forms()):
        ci = next(md.disasm(code, 0x1000), None)
        if ci is None or ci.size != len(code):
            fails.append({"form": code.hex(), "error": "decode"})
            continue
        m = ci.mnemonic
        if m == "andn":
            if bmi1 is None:
                # The harness seeds EAX and ECX. Preserve callee-saved RBX
                # around CPUID, and return EBX for the leaf 7 feature bitmap.
                max_leaf = nat.run(bytes.fromhex("53 0fa2 5b"), 0, 0, 2)[0]
                bmi1 = max_leaf >= 7 and bool(nat.run(bytes.fromhex("53 0fa2 89d8 5b"), 7, 0, 2)[0] & 8)
            if not bmi1:
                skipped_features.add("bmi1")
                continue
        base = m if m in CONCRETE else ("setcc" if m.startswith("set") else
                                        "cmovcc" if m.startswith("cmov") else None)
        if base is None:
            fails.append({"form": code.hex(), "error": f"{m} is not a concrete form"})
            continue
        mnems.add(base)
        n_forms += 1
        for t in range(trials):
            a = rnd.choice(_EDGE) if t % 3 == 0 else rnd.getrandbits(64)
            b = rnd.choice(_EDGE) if t % 4 == 1 else rnd.getrandbits(64)
            fl = 0x2 | sum(1 << bit for bit in _FLAGBIT.values() if rnd.random() < 0.5)
            ra, rc, rf = nat.run(code, a, b, fl)
            try:
                ma, mc, mf = _model(ci, a, b, fl)
            except Unsupported as e:
                fails.append({"form": code.hex(), "insn": f"{m} {ci.op_str}",
                              "error": f"unsupported {e.why}"})
                break
            n_trials += 1
            bad = []
            if not is_const(ma) or ma != ra:
                bad.append(f"rax model {ma} native {ra:#x}")
            if not is_const(mc) or mc != rc:
                bad.append(f"rcx model {mc} native {rc:#x}")
            for f, bit in _FLAGBIT.items():
                v = mf[f]
                if is_const(v):
                    n_flag_checks += 1
                    if v != (rf >> bit) & 1:
                        bad.append(f"{f} model {v} native {(rf >> bit) & 1}")
            if bad:
                fails.append({"form": code.hex(), "insn": f"{m} {ci.op_str}",
                              "in": [hex(a), hex(b), hex(fl)], "diff": bad})
                break
    return {"status": "pass" if not fails else "fail", "forms": n_forms, "trials": n_trials,
            "flag_checks": n_flag_checks, "mnemonics": sorted(mnems),
            "failures": fails[:20], "n_failures": len(fails), "skipped_features": sorted(skipped_features)}
