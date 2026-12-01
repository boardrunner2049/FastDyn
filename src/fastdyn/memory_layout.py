"""Memory bank facts shared by target construction and run preprocessing."""
from __future__ import annotations

from dataclasses import dataclass
import re


_MEMORY_SIZE_RE = re.compile(r"^(0x[0-9a-fA-F]+|\d+)\s*([kmgtpeKMGTPE]?)(?:i?[bB])?$")
_MEMORY_SIZE_MULTIPLIERS = {
    "": 1,
    "K": 1024,
    "M": 1024 ** 2,
    "G": 1024 ** 3,
    "T": 1024 ** 4,
    "P": 1024 ** 5,
    "E": 1024 ** 6,
}


def parse_memory_size(size):
    """Parse the integer and suffixed memory sizes accepted by QEMU."""
    if isinstance(size, int):
        return size

    text = str(size).strip()
    match = _MEMORY_SIZE_RE.match(text)
    if not match:
        raise ValueError(f"Unsupported QEMU memory size: {size!r}")

    value = int(match.group(1), 0)
    suffix = match.group(2).upper()
    return value * _MEMORY_SIZE_MULTIPLIERS[suffix]


@dataclass(frozen=True)
class RunMemoryBank:
    name: str
    base: str | int | None
    size: str | int
    kind: str
    backend: str
    shared: bool

    @property
    def size_bytes(self) -> int:
        return parse_memory_size(self.size)
