"""A removed leading seed must not invalidate live guest and helper annotations."""
from dataclasses import replace
from pathlib import Path
from runpy import run_path

import pytest

from scopt.formats.enums import ChunkType
from scopt.formats.scm_v1 import encode_scm, read_scm
from scopt.importer.join import join
from tests.synth.builders import DEFAULT_KEY, SynthUnit, build_sc, build_scm


rebind = run_path(str(Path(__file__).resolve().parents[2] / "scripts/rebind_hot_scm.py"))["rebind"]


def inputs(tmp_path):
    units = [SynthUnit(DEFAULT_KEY, 0x400 + 0x400*i, bytes((0x90, i)),
                       guest_bytes=b"\x00\xbf", vaddr=0x8004000+2*i)
             for i in range(3)]
    before, after = (tmp_path/name for name in ("seeded.sc", "hot.sc"))
    opts = {"version": 7}
    before.write_bytes(build_sc(units, header=opts))
    after.write_bytes(build_sc(units[1:], header=opts))
    files = []
    for i in (1, 2):
        path = tmp_path / f"capture-{i}.scm"
        path.write_bytes(build_scm([units[i]], first_slot=i, sc_header=opts, all_units=units))
        files.append(path)
    return before, after, files


def test_moved_metadata_still_binds_and_other_fields_survive(tmp_path):
    before, after, captures = inputs(tmp_path)
    originals = [p.read_bytes() for p in captures]
    output = tmp_path / "rebound"
    result = rebind(before, after, captures, output)
    assert result["rebound_hot_records"] == 2
    for old_file in captures:
        old = read_scm(old_file)
        updated = read_scm(output / old_file.name)
        assert not updated.rejected_chunks and updated.header == old.header
        expected = tuple(replace(c, body=replace(c.body, slot=c.body.slot-1))
                         if c.type == ChunkType.TB else c for c in old.chunks)
        assert (output / old_file.name).read_bytes() == encode_scm((old.header,expected))
    assert [p.read_bytes() for p in captures] == originals
    assert join(after, [output/p.name for p in captures]).histogram() == {"bound": 2}
    with pytest.raises(ValueError, match="directory must be new"):
        rebind(before, after, captures, output)


def test_missing_capture_does_not_publish_partial_output(tmp_path):
    before, after, captures = inputs(tmp_path)
    output = tmp_path / "rebound"
    with pytest.raises(ValueError, match="do not cover"):
        rebind(before, after, captures[:1], output)
    assert not output.exists()
