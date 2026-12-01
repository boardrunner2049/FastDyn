#!/usr/bin/env python3
"""Rebind captured metadata after dropping the first SuperCache reservation record."""

import argparse
import hashlib
import json
import os
import struct
import tempfile
from pathlib import Path

from scopt.canon import fnv1a64
from scopt.formats import layouts
from scopt.formats.enums import ChunkType
from scopt.formats.sc_records import read_sc
from scopt.formats.scm_v1 import parse_scm


def require(condition, message):
    if not condition:
        raise ValueError(message)


def rebind_capture(source, target, hot, seen):
    raw = source.read_bytes()
    capture = parse_scm(raw, str(source))
    require(capture.run_info and capture.end and capture.end.clean and not capture.incomplete
            and not capture.rejected_chunks and not capture.skipped_chunks
            and not capture.variants and not capture.warnings,
            f"incomplete or non-ordinary SCM {source}")
    require(capture.run_info.runtime_signature == hot.header.runtime_signature
            and capture.run_info.code_address == hot.header.code_address,
            f"capture runtime mismatch for {source}")
    data = bytearray(raw)
    for chunk in capture.chunks:
        if chunk.type != ChunkType.TB:
            continue
        tb = chunk.body
        slot = tb.slot - 1
        require(0 <= slot < hot.count and slot not in seen,
                f"missing, duplicate or out-of-range hot slot for source slot {tb.slot}")
        require(tb.record == hot.record_bytes[slot] and tb.code_fnv64 == fnv1a64(hot.bodies[slot]),
                f"original metadata does not bind to hot slot {slot}")
        seen.add(slot)
        # Preserve the original frame, including its version-specific annotations
        # and padding. In every supported SCM_TB_HEADER the u32 slot follows the version.
        offset = chunk.offset
        _, length, _ = layouts.SCM_CHUNK_HEADER.unpack_from(data, offset)
        payload = offset + layouts.SCM_CHUNK_HEADER.size
        trailer = payload + layouts.align8(length)
        require(struct.unpack_from("<I", data, payload + 4)[0] == tb.slot, "slot layout mismatch")
        struct.pack_into("<I", data, payload + 4, slot)
        layouts.SCM_CHUNK_TRAILER.pack_into(data, trailer, fnv1a64(memoryview(data)[offset:trailer]))

    with target.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return {"source": str(source), "file": target.name, "tbs": len(capture.tbs),
            "original_sha256": hashlib.sha256(raw).hexdigest(),
            "rebound_sha256": hashlib.sha256(data).hexdigest()}


def rebind(seeded_sc, hot_sc, captures, output):
    """Write complete sidecars for the unchanged hot suffix of an ordinary v7 cache."""
    sources = [path.resolve(strict=True) for path in captures]
    names = [path.name for path in sources]
    require(len(names) == len(set(names)) and "rebinding.json" not in names,
            "capture basename collision")
    require(output.parent.is_dir() and not output.exists(), "output directory must be new")
    seeded = read_sc(seeded_sc, strict=True)
    hot = read_sc(hot_sc, strict=True)
    require(seeded.header.version == hot.header.version == 7
            and seeded.header.reserved == hot.header.reserved == 0 and seeded.count == hot.count + 1,
            "expected exactly one discarded ordinary reservation")
    require(seeded.header.replace(record_count=hot.count).to_bytes(fix_checksum=True)
            == hot.header_bytes, "hot header changed unexpectedly")
    require(seeded.record_bytes[1:] == hot.record_bytes and seeded.bodies[1:] == hot.bodies,
            "hot records or native bodies changed")
    del seeded
    seen = set()
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".rebind-") as tmp:
        staged = Path(tmp) / "output"
        staged.mkdir()
        results = [rebind_capture(source, staged / source.name, hot, seen) for source in sources]
        require(len(seen) == hot.count, "captures do not cover every real hot record")
        summary = {"original_records": hot.count + 1, "rebound_hot_records": hot.count,
                   "captures": results}
        (staged / "rebinding.json").write_text(json.dumps(summary, indent=2) + "\n")
        require(not output.exists(), "output appeared during conversion")
        staged.rename(output)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeded-sc", required=True, type=Path)
    parser.add_argument("--hot-sc", required=True, type=Path)
    parser.add_argument("--capture", required=True, action="append", type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(rebind(args.seeded_sc, args.hot_sc, args.capture, args.out_dir)))


if __name__ == "__main__":
    main()
