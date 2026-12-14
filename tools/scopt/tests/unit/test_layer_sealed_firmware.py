import argparse
import importlib.util
import json
from pathlib import Path

import pytest

from scopt.formats.sc_records import read_sc
from scopt.formats.sealed_firmware import MANIFEST_SCHEMA, sha256_file
from ..synth.builders import DEFAULT_KEY, SynthUnit, build_sc


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/layer_sealed_firmware.py"
spec = importlib.util.spec_from_file_location("layer_sealed_firmware", SCRIPT)
layer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(layer)


def test_restore_whole_coverage_after_removing_unannotated_seed(tmp_path):
    cold, sentinel, hot = [SynthUnit(DEFAULT_KEY, offset, code, guest_bytes=b"\x00\xbf")
                           for offset, code in [(0x100, b"\x90"), (0x300, b"\xc3"),
                                                (0x500, b"\x90" * 7 + b"\xc3")]]
    coverage = tmp_path / "coverage.sc"
    raw = tmp_path / "capture.sc"
    extracted = tmp_path / "hot.sc"
    manifest = tmp_path / "coverage.json"
    coverage.write_bytes(build_sc([cold, sentinel]))
    raw.write_bytes(build_sc([sentinel, hot]))
    manifest.write_text(json.dumps({"schema": MANIFEST_SCHEMA,
                                    "coverage": {"complete": True, "cache_records": 2},
                                    "identities": {"cache": sha256_file(coverage)}}))

    def run(mode, path, hot_input=None):
        layer.run(argparse.Namespace(mode=mode, cache=coverage, coverage=manifest,
                                     out=path, hot=hot_input))

    seed = tmp_path / "seed.sc"
    run("seed", seed)
    captured = read_sc(raw, strict=True)
    assert read_sc(seed, strict=True).record_bytes == captured.record_bytes[:1]
    run("extract-hot", extracted, raw)
    standalone = read_sc(extracted, strict=True)
    assert standalone.record_bytes == captured.record_bytes[1:]
    expected = build_sc([cold, sentinel, hot])
    for source in (extracted, raw):
        result = tmp_path / (source.stem + "-composed.sc")
        run("compose", result, source)
        assert result.read_bytes() == expected
        layered = read_sc(result, strict=True)
        # All three records have the same guest identity and distinct native
        # bodies. The hot artifact's #0 now names the older coverage record.
        uid, = standalone.unit_ids()
        assert layered.unit_ids().index(uid) == 0
        assert layered.records[0].tb_offset != standalone.records[0].tb_offset
        assert layered.bodies[0] != standalone.bodies[0]
        first_hot = layered.count - standalone.count
        assert layered.record_bytes[first_hot:] == standalone.record_bytes
        assert layered.bodies[first_hot:] == standalone.bodies
        with pytest.raises(FileExistsError):
            run("compose", result, source)
        assert result.read_bytes() == expected

    from scopt.canon import fnv1a64
    from scopt.formats.sc_semantic import (EXIT_STATIC, KIND_SPEC, ExtTable, LinkEntry, SlotEntry,
                                           VariantEntry, read_semantic_cache)
    from scopt.formats.supercache import write_semantic_cache

    src, = standalone.records
    body, = standalone.bodies
    src = src.replace(jmp_insn_offset=(0, 0xffff), jmp_reset_offset=(4, 0xffff))
    src = src.from_bytes(src.to_bytes(fix_checksum=True))
    guard = SlotEntry(src.tb_offset, 0, KIND_SPEC, EXIT_STATIC, src.page_addr0 & 0xfff,
                      0, src.tc_size, fnv1a64(body[:src.tc_size]))
    semantic = tmp_path / "semantic.sc"
    for offset in (0x800, 0x100):
        delta = offset - src.tb_offset
        variant = VariantEntry(src.tb_offset, offset, src.tc_offset + delta, src.tc_size,
                               src.end_offset + delta, fnv1a64(body), 0)
        table = ExtTable(variants=(variant,), slots=(guard,), links=(LinkEntry(0, 0),),
                         artifact_id8=b"semantic")
        write_semantic_cache(semantic, standalone.header, [(src, body)], table, [body])
        layered_path = tmp_path / f"layered-{offset}.sc"
        if offset < sentinel.tb_offset:
            with pytest.raises(ValueError, match="variant overlaps"):
                run("compose", layered_path, semantic)
            assert not layered_path.exists()
            continue
        run("compose", layered_path, semantic)
        payload = read_semantic_cache(layered_path)
        assert payload.problem is None and payload.ext.variants == (variant,)
        assert payload.ext.artifact_id8 == table.artifact_id8 and payload.variant_bodies == (body,)
        assert list(payload.sc.record_bytes) == [*read_sc(coverage).record_bytes, src.to_bytes()]

    overlap = tmp_path / "overlap.sc"
    overlap.write_bytes(build_sc([cold]))
    with pytest.raises(ValueError, match="overlap"):
        run("compose", tmp_path / "invalid.sc", overlap)
    assert not (tmp_path / "invalid.sc").exists()
