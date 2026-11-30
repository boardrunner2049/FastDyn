"""Copy a returning scalar FP path from the capture-bound QEMU arithmetic body."""
from collections import deque
from functools import lru_cache

from ..analysis.hostops import reg_family
from ..decode.x86 import decoder, sweep, tiles
from .native_inline import NativeInlineError

# These QEMU helpers have a SysV register-only ABI and do not inspect their
# caller. The two float32 bit patterns and the status pointer use integer
# argument registers. Status is private to this vCPU and constants are read-only.
SCALAR_HELPERS = frozenset("helper_vfp_" + op for op in ("adds", "subs", "muls", "divs"))
_ARITH = {"addss", "subss", "mulss", "divss", "sqrtss"}
_REGISTER_OPS = {"endbr64", "nop", "mov", "movzx", "movd", "movss", "cmp", "test",
                 "or", "and", "xor", "shr", "shl", "add", "sub", "andps", "xorps",
                 "ucomiss", "comiss"} | _ARITH


@lru_cache(maxsize=64)
def _returning_trace(body):
    from capstone import CS_AC_WRITE
    from capstone.x86 import X86_OP_MEM
    from .native_helper_graph import _observes_rsp

    insns = sweep(body.code, body.address)
    if not insns or not tiles(insns, body.address, body.address + len(body.code)):
        return ()
    by_pc = {i.address: i for i in insns}
    start = (body.address, False)
    parents = {start: None}
    queue = deque([start])
    # Find a compact path that computes a scalar result and returns without
    # changing the stack or writing memory. All other successors stay in QEMU.
    while queue:
        state = queue.popleft()
        pc, computed = state
        i = by_pc[pc]
        if i.raw == b"\xc3" and computed:
            path = []
            while state is not None:
                path.append(by_pc[state[0]])
                state = parents[state]
            return tuple(reversed(path))
        if i.is_jump:
            if i.branch_target is None:
                continue
            successors = (i.branch_target,) if i.mnemonic == "jmp" else (i.end, i.branch_target)
        elif i.mnemonic in _REGISTER_OPS and not _observes_rsp(i):
            decoded = next(decoder().disasm(i.raw, pc))
            if any(op.type == X86_OP_MEM and op.access & CS_AC_WRITE for op in decoded.operands):
                continue
            successors = (i.end,)
        else:
            continue
        for target in successors:
            follow = (target, computed or i.mnemonic in _ARITH)
            if target in by_pc and target > pc and follow not in parents:
                parents[follow] = state
                queue.append(follow)
    return ()


def _can_replay(trace):
    """Every side exit can call the captured scalar C routine with its original inputs."""
    from capstone.x86 import X86_OP_MEM

    def registers(insn, ids):
        return {family[0] for reg in ids if (family := reg_family(insn.reg_name(reg)))}

    last_guard = max((n for n, i in enumerate(trace) if i.is_jump and i.mnemonic != "jmp"),
                     default=-1)
    for n, i in enumerate(trace[:-1]):
        x = next(decoder().disasm(i.raw, i.address))
        reads, writes = x.regs_access()
        if "r11" in registers(x, (*reads, *writes)):
            return False
        if n <= last_guard and registers(x, writes) & {"rdi", "rsi", "rdx"}:
            return False
        for op in x.operands:
            if op.type == X86_OP_MEM and (
                    x.reg_name(op.mem.base) not in ("rip", "rdx") or op.mem.index or op.mem.segment):
                return False
    return True


@lru_cache(maxsize=128)
def scalar_tail_code(body, bias, prelude, call_size):
    from .native_helper_graph import (_absolute_rip, _ABS_CALL, _CALL_LITERAL, _direct_template,
                                      _asm, _RIP_OPERAND)
    from .native_splice import _PADDING

    trace = _returning_trace(body)
    if not trace or not _can_replay(trace):
        return None
    code = bytearray()
    branches = []
    literal_base = None
    try:
        for i in prelude:
            code.extend(i.raw if i.rip_target is None else _absolute_rip(i, bias + i.rip_target))
        for i, following in zip(trace, trace[1:]):
            if i.mnemonic in ("endbr64", "nop", "jmp"):
                continue
            if i.is_jump:
                encoded = bytearray(_direct_template(i))
                if len(encoded) != 6:
                    return None
                if following.address == i.branch_target:
                    encoded[1] ^= 1
                code.extend(encoded)
                branches.append(len(code) - 4)
            elif i.rip_target is not None:
                # R11 is caller-saved and unused by this trace. Materialize a
                # base only when the next constant cannot use the same disp32.
                target = bias + i.rip_target
                if literal_base is None or not -(1 << 31) <= target - literal_base < 1 << 31:
                    code.extend(_asm(f"mov r11, {target:#x}"))
                    literal_base = target
                delta = target - literal_base
                operands, count = _RIP_OPERAND.subn(f"[r11 {delta:+d}]", i.op_str)
                if count != 1:
                    return None
                code.extend(_asm(f"{i.mnemonic} {operands}"))
            else:
                code.extend(i.raw)
    except NativeInlineError:
        return None

    if branches:
        # Checks and arithmetic preceding a side exit only read original
        # inputs. Replay those checks in QEMU at the ordinary function entry.
        # This also keeps indirect calls compatible with an IBT landing pad.
        stub = _ABS_CALL + (bias + body.address).to_bytes(8, "little") + _CALL_LITERAL
        code.extend(bytes([0xeb, len(stub)]))
        for field in branches:
            code[field:field + 4] = (len(code) - field - 4).to_bytes(4, "little", signed=True)
        code.extend(stub)
    code.extend(_PADDING[(call_size - len(code)) % 8])
    return bytes(code), int(bool(branches))
