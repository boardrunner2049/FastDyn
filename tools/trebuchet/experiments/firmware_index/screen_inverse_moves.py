"""Count adjacent inverse Thumb MOVs and the corresponding published host operations.

Run in the scopt Python environment. Inputs are the ARM firmware ELF, its
original and published ordinary (pre-seal) SuperCaches, and its steady profile.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from capstone import Cs, CS_ARCH_X86, CS_MODE_64
from elftools.elf.elffile import ELFFile

from scopt.canon import fnv1a64
from scopt.decode.search import decode_search, is_pcrel
from scopt.formats.sc_records import SC_CODE_OFFSET, ScHeader, ScRecord
from scopt.ids import unit_ids


def read_records(cache):
    cache.seek(0)
    header = ScHeader.from_bytes(cache.read(ScHeader.SIZE))
    cache.seek(SC_CODE_OFFSET + header.code_size)
    records = [ScRecord.from_bytes(cache.read(ScRecord.SIZE)) for _ in range(header.record_count)]
    return dict(zip(unit_ids(r.tb_uid for r in records), records, strict=True))


def guest_key(r):
    return (r.pc, r.cs_base, r.flags, r.cflags, r.guest_hash, r.guest_size, r.icount,
            r.page_addr0, r.page_addr1)


def move(halfword):
    if halfword & 0xff00 != 0x4600:
        return None
    source = (halfword >> 3) & 15
    destination = (halfword & 7) | ((halfword >> 4) & 8)
    if max(source, destination) > 12 or source == destination:
        return None
    return source, destination


def thumb_instructions(sections, r):
    for address, data in sections:
        offset = r.pc - address
        if 0 <= offset and offset + r.guest_size <= len(data):
            guest = data[offset:offset+r.guest_size]
            break
    else:
        raise ValueError(f"Missing executable guest bytes at {r.pc:#x}")
    if fnv1a64(guest) != r.guest_hash:
        raise ValueError(f"Guest hash mismatch at {r.pc:#x}")
    result = []
    pos = 0
    it = r.cs_base >> 24 & 255
    while pos < len(guest):
        halfword = int.from_bytes(guest[pos:pos+2], "little")
        wide = halfword >> 11 >= 29
        result.append((r.pc + pos, None if wide or it else move(halfword)))
        if not wide and halfword & 0xff00 == 0xbf00 and halfword & 15 and (halfword >> 4 & 15) < 15:
            it = halfword & 255
        elif it:
            it = (it & 0xe0) | ((it << 1) & 0x1f) if it & 7 else 0
        pos += 4 if wide else 2
    if pos != len(guest) or len(result) != r.icount:
        raise ValueError(f"Guest instruction boundary mismatch at {r.pc:#x}")
    return result


def screen(args):
    with args.firmware.open("rb") as guest:
        sections = [(s["sh_addr"], s.data()) for s in ELFFile(guest).iter_sections()
                    if s["sh_flags"] & 6 == 6]
    with args.original.open("rb") as src:
        originals = read_records(src)
    profile = json.loads(args.profile.read_bytes())
    counts = {u["unit"]: u["phase"][args.phase] for u in profile["units"] if u["status"] == "exact"}
    md = Cs(CS_ARCH_X86, CS_MODE_64)
    entries = Counter()
    pairs = Counter()
    moves = {}
    totals = Counter()
    shapes = defaultdict(Counter)
    with args.published.open("rb") as cache:
        published = read_records(cache)
        for uid, r in originals.items():
            z = published[uid]
            if guest_key(r) != guest_key(z):
                raise ValueError(f"Published record does not match original {uid}")
            guest = thumb_instructions(sections, r)
            phase = counts.get(uid, {})
            n = phase.get("entries", 0)
            totals["records"] += 1
            totals["entries"] += n
            totals["guest_instruction_upper"] += n * r.icount
            entries[r.pc] += n
            moves.update((pc, regs) for pc, regs in guest if regs is not None)
            for index in range(1, len(guest)):
                pc, reverse = guest[index]
                first = guest[index-1][1]
                if first is None or reverse != first[::-1]:
                    continue
                pairs[pc] += n
                if n == 0:
                    continue
                totals["same_tb_upper"] += n
                totals["same_tb_complete_lower"] += max(0, n-phase["aborted"]-phase["longjmp"])
                cache.seek(SC_CODE_OFFSET + z.tc_offset)
                body = cache.read(z.end_offset - z.tc_offset)
                rows = decode_search(body[z.tc_size:], z.icount, is_pcrel(z.cflags), pc=z.pc)
                if any(row.words[0] - rows[0].words[0] != address - r.pc
                       for row, (address, _) in zip(rows, guest, strict=True)):
                    raise ValueError(f"Published unwind rows do not match guest at {uid}")
                native = body[rows[index-1].host_end:rows[index].host_end]
                insns = list(md.disasm(native, 0))
                if sum(i.size for i in insns) != len(native):
                    raise ValueError(f"Incomplete host decode at {uid}, guest PC {pc:#x}")
                shape = "; ".join(f"{i.mnemonic} {i.op_str}".strip() for i in insns) or "empty"
                shapes[shape]["records_and_sites"] += 1
                shapes[shape]["visits"] += n
    candidates = {pc for pc, regs in moves.items() if moves.get(pc-2) == regs[::-1]}
    totals.update(dict(candidate_sites=len(candidates), active_same_tb_sites=sum(n > 0 for n in pairs.values()),
                       direct_entry_sites=sum(entries[pc] > 0 for pc in candidates),
                       direct_entry_visits=sum(entries[pc] for pc in candidates)))
    return dict(totals=totals, published_native_shapes=shapes,
                profile_only_rows_excluded=len(profile["profile_only"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("firmware", "original", "published", "profile"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--phase", default="1")
    print(json.dumps(screen(parser.parse_args()), indent=2))
