"""Recreate static relocations from the linked Arm EHABI index of a CubeBlack ELF."""
from collections import defaultdict
from io import BytesIO
import struct

from elftools.elf.elffile import ELFFile


def prel31(word):
    if word & 0x80000000:
        raise ValueError("invalid signed PREL31 field")
    return (word & 0x3fffffff) - (word & 0x40000000)


def repair_unwind_relocations(source, output):
    # GNU Arm ld 2.42 retains relocations for discarded and merged index
    # entries with --emit-relocs. Its allocated table contains the final
    # PREL31 words. Generate a static relocation for each real address field.
    raw = source.read_bytes()
    image = ELFFile(BytesIO(raw))
    if image.elfclass != 32 or not image.little_endian or image["e_machine"] != "EM_ARM":
        raise ValueError("expected an ELF32 little-endian ARM image")
    exidx = image.get_section_by_name(".ARM.exidx")
    rels = image.get_section_by_name(".rel.ARM.exidx")
    extab = image.get_section_by_name(".ARM.extab")
    if not exidx or not rels or rels["sh_info"] != image.get_section_index(".ARM.exidx"):
        raise ValueError("expected static relocations for the linked EHABI index")
    symtab = image.get_section(rels["sh_link"])
    text = image.get_section(exidx["sh_link"])
    owners = defaultdict(list)
    personalities = {}
    for index, sym in enumerate(symtab.iter_symbols()):
        if sym["st_info"]["type"] == "STT_SECTION":
            owners[sym["st_shndx"]].append(index)
        elif sym.name in ("__aeabi_unwind_cpp_pr0", "__aeabi_unwind_cpp_pr1", "__aeabi_unwind_cpp_pr2"):
            if sym.name in personalities or sym["st_info"]["type"] != "STT_FUNC" or not sym["st_value"] & 1:
                raise ValueError("ambiguous EHABI personality definition")
            personalities[sym.name] = index
    text_owner, = owners[exidx["sh_link"]]
    existing = list(rels.iter_relocations())
    required = set()
    for relocation in existing:
        kind, sym = relocation["r_info_type"], relocation["r_info_sym"]
        if kind == 0 and sym in personalities.values():
            required.add(sym)
        elif kind != 42 or symtab.get_symbol(sym)["st_info"]["type"] != "STT_SECTION":
            raise ValueError("unexpected static EHABI relocation")
    entries = []
    referenced = set()
    last = None
    data = exidx.data()
    if len(data) % 8 or rels["sh_entsize"] != 8 or not text["sh_flags"] & 4:
        raise ValueError("malformed EHABI index")
    for offset in range(0, len(data), 8):
        place = exidx["sh_addr"] + offset
        key, value = struct.unpack_from("<II", data, offset)
        start = place + prel31(key)
        if (not text["sh_addr"] <= start <= text["sh_addr"] + text["sh_size"]
                or start & 1 or (last is not None and start <= last)):
            raise ValueError("unwind index does not describe sorted linked Thumb code")
        last = start
        entries.append((place, text_owner << 8 | 42))
        if value == 1:  # EXIDX_CANTUNWIND
            continue
        if not value & 0x80000000:
            target = place + 4 + prel31(value)
            if extab is None or target % 4 or not extab["sh_addr"] <= target <= extab["sh_addr"] + extab["sh_size"] - 4:
                raise ValueError("unwind entry has no linked exception table record")
            ext_owner, = owners[image.get_section_index(".ARM.extab")]
            entries.append((place + 4, ext_owner << 8 | 42))
            value, = struct.unpack_from("<I", extab.data(), target - extab["sh_addr"])
        if value >> 24 not in (0x80, 0x81, 0x82):
            raise ValueError("unrecognized EHABI compact personality encoding")
        symbol = personalities.get(f"__aeabi_unwind_cpp_pr{(value >> 24) & 15}")
        if symbol is None:
            raise ValueError("unresolved EHABI personality")
        if symbol in required and symbol not in referenced:
            entries.append((place, symbol << 8))  # R_ARM_NONE keeps the dependency.
            referenced.add(symbol)
    if required != referenced:
        raise ValueError("could not account for every retained personality dependency")
    encoded = b"".join(struct.pack("<II", *item) for item in entries)
    section_offset = rels["sh_offset"]
    section_id = image.get_section_index(".rel.ARM.exidx")
    size_field = image["e_shoff"] + image["e_shentsize"] * section_id + 20
    if len(encoded) > rels["sh_size"] or rels["sh_flags"] & 2:
        raise ValueError("static EHABI metadata does not fit its original non-allocated section")
    updated = bytearray(raw)
    updated[section_offset:section_offset + len(encoded)] = encoded
    struct.pack_into("<I", updated, size_field, len(encoded))
    checked = ELFFile(BytesIO(updated))
    for before, after in zip(image.iter_segments("PT_LOAD"), checked.iter_segments("PT_LOAD"), strict=True):
        if before.header != after.header or before.data() != after.data():
            raise ValueError("EHABI metadata repair changed a loadable segment")
    result = checked.get_section_by_name(".rel.ARM.exidx")
    if [(r["r_offset"], r["r_info"]) for r in result.iter_relocations()] != entries:
        raise ValueError("static EHABI relocation readback differs")
    output.write_bytes(updated)
