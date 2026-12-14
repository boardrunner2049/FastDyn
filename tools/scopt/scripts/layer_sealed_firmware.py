#!/usr/bin/env python3
"""Reserve verified pre-JIT code during hot O4 training and restore it after linking."""

import argparse
import json
import mmap
import os
from pathlib import Path
import struct
import tempfile

from scopt.formats.sc_records import SC_CODE_OFFSET, ScHeader, ScRecord, read_sc, sparse_copy, write_sc
from scopt.formats.sc_semantic import KNOWN_FEATURES, SC7_SEMANTIC_MARKER, read_semantic_payload
from scopt.formats.sealed_firmware import MANIFEST_SCHEMA, sha256_file
from scopt.formats.supercache import SC7_FEATURE_FIRMWARE_REGIONS, decode_directory, read_region_directory


def coverage_boundary(cache, manifest_path, view):
    manifest = json.loads(manifest_path.read_bytes())
    if (manifest.get("schema") != MANIFEST_SCHEMA or not manifest["coverage"]["complete"]
            or sha256_file(cache) != manifest["identities"]["cache"]):
        raise ValueError("coverage manifest does not certify this cache")
    header = ScHeader.from_bytes(view[:ScHeader.SIZE])
    if (header.problems() or header.reserved or not header.record_count
            or len(view) != header.file_size_for(header.record_count)
            or header.record_count != manifest["coverage"]["cache_records"]):
        raise ValueError("expected a complete ordinary coverage cache")
    last_pos = header.records_offset + (header.record_count - 1) * ScRecord.SIZE
    last = ScRecord.from_bytes(view[last_pos:last_pos + ScRecord.SIZE])
    if err := last.problem(header.code_size, header.tb_size):
        raise ValueError(f"invalid last coverage record: {err}")
    # Record order need not be globally sorted. Only the final record must
    # reserve a high-water mark above every other public translation.
    offsets = struct.Struct("<QQ")
    for pos in range(header.records_offset, last_pos, ScRecord.SIZE):
        start, end = offsets.unpack_from(view, pos)
        if not start < end <= last.tb_offset:
            raise ValueError("cannot reserve the coverage arena with its final record")
    body = view[SC_CODE_OFFSET + last.tc_offset:SC_CODE_OFFSET + last.end_offset]
    return header, last, body


def copy_range(source, dest, start, end, dest_offset):
    source.seek(start)
    dest.seek(dest_offset)
    remaining = end - start
    while remaining:
        block = source.read(min(remaining, 4 * 1024 * 1024))
        if not block:
            raise ValueError("truncated input")
        dest.write(block)
        remaining -= len(block)


def write_hot_layer(path, coverage, header, last, body, hot_path, *, training_only):
    hot = read_sc(hot_path, strict=True)
    expected = header.replace(reserved=hot.header.reserved, record_count=hot.count)
    if expected.to_bytes(fix_checksum=True) != hot.header_bytes:
        raise ValueError("hot and coverage cache runtime headers differ")
    features = hot.header.reserved
    semantic = bool(features & SC7_SEMANTIC_MARKER) and not (features & ~(SC7_SEMANTIC_MARKER | KNOWN_FEATURES))
    if not semantic and features not in (0, SC7_FEATURE_FIRMWARE_REGIONS):
        raise ValueError("this cache extension requires explicit public-slot rebinding")
    seeded = bool(hot.count and hot.record_bytes[0] == last.to_bytes() and hot.bodies[0] == body)
    if not hot.count or any(r.tb_offset < last.end_offset for r in hot.records[int(seeded):]):
        raise ValueError("missing hot translations or overlapping coverage and hot arenas")
    if training_only:
        if not seeded or hot.count < 2 or hot.header.reserved:
            raise ValueError("expected an ordinary hot capture with its initial coverage record")
        # The producer never translated slot zero during SCM capture. Exclude
        # it from helper-site profiling instead of inventing metadata.
        write_sc(path, hot.header, zip(hot.records[1:], hot.bodies[1:], strict=True))
        return
    if semantic:
        # Public slot owners and variant sources are identified by TB offset.
        # Link indices address the extension arrays, which stay in place.
        payload = read_semantic_payload(hot, include_bodies=False)
        if payload.problem or payload.ext is None:
            raise ValueError(f"invalid hot semantic table: {payload.problem}")
        if any(v.tb_offset < last.end_offset for v in payload.ext.variants):
            raise ValueError("semantic variant overlaps the coverage arena")
    elif features:
        directory = read_region_directory(hot_path)
        if directory.trusted or directory.composed:
            raise ValueError("expected safe firmware regions with recoverable side exits")
        if (directory.table_offset < last.end_offset or
                any(region["start_offset"] < last.end_offset
                    for region in decode_directory(directory)["regions"])):
            raise ValueError("firmware region or its directory overlaps the coverage arena")

    prior_count = header.record_count - int(seeded)
    hot_pos = header.records_offset + prior_count * ScRecord.SIZE
    result = hot.header.replace(record_count=prior_count + hot.count)
    sparse_copy(hot_path, path, fsync=False)
    with path.open("r+b") as dest, hot_path.open("rb") as native:
        start = SC_CODE_OFFSET + header.prologue_end
        boundary = last.tb_offset if seeded else last.end_offset
        copy_range(coverage, dest, start, SC_CODE_OFFSET + boundary, start)
        # Newest public descriptor wins on restore. Retain hot duplicates at
        # the end and leave all native code, recovery and extension offsets intact.
        copy_range(coverage, dest, header.records_offset, hot_pos, header.records_offset)
        copy_range(native, dest, header.records_offset, header.file_size_for(hot.count), hot_pos)
        dest.seek(0)
        dest.write(result.to_bytes(fix_checksum=True))
        dest.truncate(result.file_size_for(result.record_count))
        dest.flush()
        os.fsync(dest.fileno())


def run(args):
    with args.cache.open("rb") as coverage, mmap.mmap(coverage.fileno(), 0, access=mmap.ACCESS_READ) as view:
        header, last, body = coverage_boundary(args.cache, args.coverage, view)
        fd, name = tempfile.mkstemp(dir=args.out.parent, prefix="." + args.out.name + "-")
        os.close(fd)
        temp = Path(name)
        try:
            if args.mode == "seed":
                write_sc(temp, header, [(last, body)])
            else:
                write_hot_layer(temp, coverage, header, last, body, args.hot,
                                training_only=args.mode == "extract-hot")
            os.link(temp, args.out)
        finally:
            temp.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    for mode in ("seed", "extract-hot", "compose"):
        command = commands.add_parser(mode)
        command.add_argument("--cache", required=True, type=Path, help="frozen producer SuperCache")
        command.add_argument("--coverage", required=True, type=Path, help="verified coverage manifest")
        command.add_argument("--out", required=True, type=Path, help="new SuperCache path")
        if mode != "seed":
            command.add_argument("--hot", required=True, type=Path, help="captured or optimized cache trained from the seed")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
