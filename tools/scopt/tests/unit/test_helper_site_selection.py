"""Exercise site selection independently of LLVM and QEMU build availability."""

import io
import json

import click
from click.testing import CliRunner
import pytest

from scopt.helper_spec.generate import generate_catalog
from scopt.commands.helper_catalog import helper_sites
from scopt.helper_spec.prepare import merge_profiles
from scopt.helper_spec.sites import interactive_sites, read_rows, select_facts, site_id


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def call(unit, pc, *, snapshot="sha256:abc", reason=None):
    return {"snapshot_id": snapshot, "unit": unit, "call_off": 8, "code_sha256": "same",
            "helper": "helper_shift", "reason": reason, "site_calls": 0,
            "constants": {"1": 4} if reason is None else {},
            "selector": {"pc": pc, "cs_base": 0, "flags": 8, "cflags": 1, "ordinal": 0}}


def test_selected_call_limits_manifest_even_when_bindings_match(tmp_path):
    first, second = call("tb:a#0", 16), call("tb:b#0", 32)
    inventory = write_rows(tmp_path / "inventory", [first, second])
    facts = write_rows(tmp_path / "facts", [first, second])
    subset = tmp_path / "selected"
    roots, selectors = select_facts(inventory, facts, (), [site_id(second)], False, subset)
    assert roots == {"helper_shift"}
    assert list(read_rows(subset)) == [second]

    class Cache:
        def get(self, helper, bindings):
            assert (helper, bindings) == ("helper_shift", ((1, 4),))
            return {"helper": helper, "constants": {"1": 4}, "symbol": "scopt_spec_helper_shift_a1_i32_4",
                    "object": "shift.o"}

        def materialize(self, row, output):
            (output / row["object"]).touch()

    bitcode = tmp_path / "module"
    bitcode.touch()
    out = tmp_path / "out"
    assert generate_catalog(bitcode=bitcode, site_facts=subset, llvm_bin=tmp_path,
                            output=out, cache=Cache(), selected_sites=selectors) == 0
    manifest = json.loads((out / "variants.json").read_bytes())
    assert [target["unit"] for target in manifest["proposed_call_targets"]] == ["tb:b#0"]
    assert manifest["selected_sites"] == [{**second["selector"], "symbol": "scopt_spec_helper_shift_a1_i32_4"}]


def test_declined_or_ambiguous_sites_are_reported(tmp_path):
    one = call("tb:a#0", 16)
    same = call("tb:a#0", 16, snapshot="sha256:other")
    declined = call("tb:b#0", 32, reason="backend_ldst_slow_path")
    inventory = write_rows(tmp_path / "all", [one, same, declined])
    facts = write_rows(tmp_path / "facts", [one, same])
    for query, reason in [("missing", "unknown site"), ("tb:a#0@0x8", "ambiguous"),
                          (site_id(one), "same translation site"), (site_id(declined), "backend_ldst_slow_path")]:
        with pytest.raises(ValueError, match=reason):
            select_facts(inventory, facts, (), [query], False, tmp_path / "out")


def test_browse_and_choose_interactively():
    rows = [call("tb:a#0", 16, reason="no_proven_constants"), call("tb:b#0", 32)]

    @click.command()
    def select():
        click.echo(json.dumps(sorted(interactive_sites(rows))))

    result = CliRunner().invoke(select, input="list shift\nshow 1\nadd 1\nadd 2\nbuild\n")
    assert result.exit_code == 0, result.output
    assert "no_proven_constants" in result.output
    assert json.loads(result.output.splitlines()[-1]) == [site_id(rows[1])]


def test_same_snapshot_profiles_merge_counts_once_per_call(tmp_path):
    paths = []
    for n, count in enumerate([None, 0, 5, 3]):
        directory = tmp_path / str(n)
        directory.mkdir()
        row = call("tb:x", 1)
        row["site_calls"] = count
        write_rows(directory / "all-sites.jsonl", [row])
        paths.append(directory)
    out = io.BytesIO()
    merge_profiles(paths, "all-sites.jsonl", out, "sha256:abc")
    assert json.loads(out.getvalue())["site_calls"] == 8


def test_helper_sites_summary_distinguishes_unknown_and_zero(monkeypatch, tmp_path):
    from scopt.helper_spec import collect

    def inventory(snapshot, profile, qemu, out, **kwargs):
        assert kwargs == {"inventory": True, "quiet": True, "helper_model": None}
        rows = [call("tb:one", 16), call("tb:two", 32, reason="no_proven_scalar_constant")]
        for row in rows:
            row.update(kind="helper_call", site_calls=0 if profile else None)
        write_rows(out / "all-sites.jsonl", rows)

    monkeypatch.setattr(collect, "collect", inventory)
    args = ["--snapshot", str(tmp_path), "--qemu", "qemu", "--format", "jsonl", "--summary"]
    for extra, count in [([], None), (["--profile", "profile.json"], 0)]:
        result = CliRunner().invoke(helper_sites, args + extra)
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == {"helper": "helper_shift", "kind": "helper_call", "proven_sites": 1,
                                             "site_calls": count, "sites": 2}
