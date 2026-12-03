"""Check linked LLVM specializations of audited scalar VFP arithmetic helpers."""

import re
from pathlib import Path
from struct import pack, unpack_from


_VARIANT = re.compile(r"scopt_spec_(helper_vfp_(adds|subs|muls|divs))_a([01])_i32_(0|[1-9a-f][0-9a-f]{0,7})")
_ENDBR64 = bytes.fromhex("f3 0f 1e fa")


def variant_base(symbol):
    match = _VARIANT.fullmatch(symbol) if isinstance(symbol, str) else None
    return match[1] if match else None


def _function_bytes(image, executable, name, size):
    symbol = image.symbol(name)
    if symbol is None or symbol.size != size or image.bounded_function(name, symbol.value) != symbol:
        return None
    seg = image.segment_for(symbol.value)
    if (seg is None or seg.flags & 3 != 1 or image.segment_for(symbol.value + size - 1) != seg
            or symbol.value + size > seg.vaddr + seg.filesz):
        return None
    executable.seek(seg.offset + symbol.value - seg.vaddr)
    data = executable.read(size)
    return (symbol.value, data) if len(data) == size else None


def _tail_target(function, prefix):
    addr, code = function
    if len(code) != len(prefix) + 5 or code[:-4] != prefix + b"\xe9":
        return None
    return addr + len(code) + unpack_from("<i", code, len(prefix) + 1)[0]


def _same_target(variant, ordinary, target, arg, value):
    # The immediate replaces one by-value i32 argument in EDI or ESI.
    # Both wrappers must jump directly to the same in-image entry with RDX
    # and the caller's return address unchanged.
    if arg not in (0, 1) or not 0 <= value <= 0xffffffff:
        return False
    mov = b"\xbf" if arg == 0 else b"\xbe"
    return (_tail_target(ordinary, _ENDBR64) == target
            and _tail_target(variant, _ENDBR64 + mov + pack("<I", value)) == target)


def reviewed_fp_variants(path, image, bias, ordinary):
    """Extend an authenticated map only when both native bodies establish the same footprint."""
    approved = dict(ordinary)
    with Path(path).open("rb") as executable:
        for item in image.funcs():
            match = _VARIANT.fullmatch(item.name)
            if not match:
                continue
            name, op, arg, value = match.groups()
            callee = image.symbol("float32_" + op[:-1])
            if callee is None or _function_bytes(image, executable, callee.name, callee.size) is None:
                continue
            base = _function_bytes(image, executable, name, 9)
            specialized = _function_bytes(image, executable, item.name, 14)
            if (base is None or ordinary.get(bias + base[0]) != name or specialized is None
                    or specialized[0] != item.value):
                continue
            if _same_target(specialized, base, callee.value, int(arg), int(value, 16)):
                approved[bias + item.value] = item.name
    return approved
