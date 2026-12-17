"""x86-64 lookup prefixes used in the paired vCPU experiment."""

from dataclasses import dataclass

from scopt.passes._b3util import nops
from scopt.validate_sym.native_helper_graph import _asm


@dataclass(frozen=True)
class LookupPrefixes:
    producer: bytes
    consumer: bytes
    before_slow_return: bytes


def lookup_prefixes(pair, kind):
    """Encode only index calculation and invalidation. Permission tests stay in place."""
    a, b = pair.first, pair.second
    if not pair.saved:
        raise ValueError('no available callee-saved register')
    saved = pair.saved[0]
    low = 'ebx' if saved == 'rbx' else saved + 'd'
    if kind == 'shifted':
        first = _asm(f'mov {saved},{a.guest}; shr {saved},{a.shift}; '
                     f'mov edi,[rbp+{a.mask}]; and edi,{low}; add rdi,[rbp+{a.table}]')
        second = _asm(f'mov edi,[rbp+{b.mask}]; and edi,{low}; add rdi,[rbp+{b.table}]')
        remaining = (a.end - a.start) + (b.end - b.start) - len(first) - len(second)
        if remaining < 0:
            raise ValueError('shifted pair exceeds the original combined width')
        return LookupPrefixes(first, second + nops(remaining), b'')
    if kind != 'guarded' or set(pair.volatile) != {'r10', 'r11'}:
        raise ValueError('guarded lookup needs two available volatile registers')
    first = _asm(f'mov rdi,{a.guest}; shr rdi,{a.shift}; mov r10d,[rbp+{a.mask}]; '
                 f'and edi,r10d; mov r11,[rbp+{a.table}]; add rdi,r11; mov {saved},rdi')
    first += nops((a.end - a.start - len(first)) % 8)
    guard = (f'test {saved},{saved}; jz ordinary; cmp r10d,[rbp+{b.mask}]; jne ordinary; '
             f'cmp r11,[rbp+{b.table}]; jne ordinary; mov rdi,{saved}; jmp tag; ordinary: '
             f'mov rdi,{b.guest}; shr rdi,{b.shift}; and edi,[rbp+{b.mask}]; add rdi,[rbp+{b.table}]; ')
    # Align growth for the x86 chain patch fields. The fast edge skips padding.
    unpadded = _asm(guard + 'tag: nop')[:-1]
    padding = (b.end - b.start - len(unpadded)) % 8
    second = _asm(guard + 'nop; ' * padding + 'tag: nop')[:-1]
    invalidate = _asm(f'mov {low},0')
    return LookupPrefixes(first, second, invalidate + nops(-len(invalidate) % 8))
