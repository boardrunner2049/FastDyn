"""Build the same-layout, full-lookup control for the private read experiment.

Run this file in place of `python3 -m scopt` with the same optimize arguments
and a fresh output store. Only the two unconditional branch displacements in
each matched member differ from a read-forwarding build. All descriptors,
relocations, and checksums are produced by the regular compiler and linker.
"""

from struct import pack_into, unpack_from
from unittest.mock import patch

from scopt.analysis.firmware_read_forward import ReadRoute
from scopt.cli import main
from scopt.formats.supercache import SC7_TRUSTED_ENTRY_OFFSET


def restore_lookups(route, code, trailer, start, offsets):
    for hop in (route.fall, route.taken):
        jump = trailer + len(hop.init)
        next_pc = start + jump + 5
        target_start = offsets[hop.member]
        target = next_pc + unpack_from("<i", code, jump + 1)[0]
        if code[trailer:jump] != hop.init or code[jump] != 0xE9 or target != target_start + hop.load:
            raise ValueError("read continuation did not reach the expected native load")
        # The carried path already recomputes the address. Resume immediately
        # after this same address setup in the successor, before its full TLB
        # tag check. Both arms execute exactly one copy of the address setup.
        lookup = target_start + SC7_TRUSTED_ENTRY_OFFSET + len(hop.init)
        pack_into("<i", code, jump + 1, lookup - next_pc)
        trailer = jump + 5


if __name__ == "__main__":
    emit = ReadRoute.emit

    def emit_control(route, code, start, offsets):
        trailer = len(code)
        emit(route, code, start, offsets)
        restore_lookups(route, code, trailer, start, offsets)

    with patch.object(ReadRoute, "emit", emit_control):
        main()
