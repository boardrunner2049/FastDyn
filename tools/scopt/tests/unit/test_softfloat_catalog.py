import json
from pathlib import Path

import pytest

from scopt.helper_spec.softfloat import _checked_object, _rank


def test_rank_overlapping_profiles_before_selecting_forms():
    original = [{"helper": h, "constants": {"1": k}, "object": f"{k}.o"}
                for h, k in [("helper_vfp_subs", 4), ("helper_vfp_cmpes", 0), ("helper_other", 3)]]
    rows = [(1, 6), (0, 9), (2, 50), (1, 5)]
    profile = b"\n".join(json.dumps({**original[i], "site_calls": n}).encode() for i, n in rows)
    ranks = _rank({"variants": original}, profile, (), 2)
    assert [(n, i) for n, _, i in ranks] == [(11, 1), (9, 0)]
    assert _rank({"variants": original}, profile, {"helper_vfp_subs"}, 1) == ranks[1:]
    with pytest.raises(ValueError, match="positive"):
        _rank({"variants": original}, profile, (), 0)


def test_copy_requires_digest_of_input_object(tmp_path: Path):
    dest = tmp_path / "copies"
    dest.mkdir()
    (tmp_path / "root.o").write_bytes(b"original code")
    with pytest.raises(ValueError, match="SHA-256"):
        _checked_object(tmp_path, dest, {"object": "root.o", "sha256": "0" * 64})
    with pytest.raises(ValueError, match="object name"):
        _checked_object(tmp_path, dest, {"object": "../root.o", "sha256": "0" * 64})
