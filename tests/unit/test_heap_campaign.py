"""Keep campaign selection, workload evidence, and failure accounting honest."""
from __future__ import annotations

import importlib.util
import json

import pytest

from fastdyn import paths


@pytest.fixture
def campaign(monkeypatch):
    directory = paths.repo_root() / "benchmarks/heap_profile"
    monkeypatch.syspath_prepend(str(directory))
    spec = importlib.util.spec_from_file_location("heap_campaign_test", directory / "zephyr_campaign.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_selection_counts_applications_not_build_variants(campaign):
    cases = [dict(path="samples/a", name="samples/a/z", runnable=True),
             dict(path="samples/a", name="samples/a/a", runnable=False),
             dict(path="samples/b", name="samples/b/b", runnable=True)]
    assert [case["name"] for case in campaign.select(dict(testsuites=cases))["testsuites"]] == [
        "samples/a/z", "samples/b/b"]


def test_boot_or_missing_console_assertions_do_not_establish_workload_completion(campaign):
    assert campaign.console_evidence("Booted", "unknown", {})["status"] == "unverified"
    config = dict(type="multi_line", ordered=True, regex=["begin", "processed 20", "done"])
    assert campaign.console_evidence("begin\ndone\n", "console", config)["status"] == "incomplete"
    assert campaign.console_evidence("done\nprocessed 20\nbegin", "console", config)[
        "status"] == "incomplete"
    assert campaign.console_evidence("begin\nprocessed 20\ndone", "console", config)[
        "status"] == "matched"


def test_inventory_retains_filtered_and_failed_applications(campaign, tmp_path, monkeypatch):
    source, builds = tmp_path / "source", tmp_path / "builds"
    source.mkdir()
    builds.mkdir()
    cases = [dict(path=f"samples/{name}", name=f"samples/{name}/test.{name}",
                  platform="mps2/an385", toolchain="zephyr", runnable=True)
             for name in ("failure", "filtered")]
    for case in cases:
        app = source / case["path"]
        app.mkdir(parents=True)
        (app / "sample.yaml").write_text(f"tests:\n  {case['name'].split('/')[-1]}:\n    harness: console\n")
    selected = tmp_path / "selected.json"
    selected.write_text(json.dumps(dict(testsuites=cases)))
    (builds / "twister.json").write_text(json.dumps(dict(testsuites=[
        {**cases[0], "status": "error", "reason": "compiler failed"}])))
    (builds / "testplan.json").write_text(json.dumps(dict(testsuites=[
        {**cases[1], "status": "filtered", "reason": "missing hardware"}])))
    monkeypatch.setattr(campaign.subprocess, "check_output", lambda *a, **kw: "revision\n")
    output = tmp_path / "inventory.json"
    campaign.inventory(source, selected, builds, output)
    apps = json.loads(output.read_text())["applications"]
    assert [app["build_status"] for app in apps] == ["error", "filtered"]
    assert all(app["binary"] is None for app in apps)


def test_summary_does_not_promote_an_older_success_over_a_failed_replacement(monkeypatch):
    directory = paths.repo_root() / "benchmarks/heap_profile"
    monkeypatch.syspath_prepend(str(directory))
    from campaign_summary import summarize
    cases = {("RTOS", "app"): dict(cohort="upstream_sample", campaign="replacement", binary_sha256="elf")}
    runs = [dict(family="RTOS", application="app", primary=False,
                 validated_status="workload_observed"),
            dict(family="RTOS", application="app", primary=True,
                 validated_status="guest_failure")]
    summary, apps = summarize(cases, runs)
    assert summary["distinct_firmware_hashes"] == 1
    assert summary["primary_runs"] == 1
    assert apps[0]["status"] == "unverified" and apps[0]["verified_runs"] == 0


def test_summary_keeps_nested_allocator_entries_and_repetitions_separate(monkeypatch):
    directory = paths.repo_root() / "benchmarks/heap_profile"
    monkeypatch.syspath_prepend(str(directory))
    from campaign_summary import summarize
    cases = {("RTOS", "app"): dict(cohort="upstream_sample", campaign="measured", binary_sha256="elf")}
    count = dict(calls=5, requested_bytes=50, under_4k=5, at_4k=0, over_4k=0, zero=0,
                 unknown_size=0, size_overflow=0, max_request=10, projected_payload_if_success=20480)
    row = dict(family="RTOS", application="app", primary=True, validated_status="workload_observed",
               manifest=dict(entries=[dict(symbol="calloc", layer="api", kind="calloc"),
                                      dict(symbol="malloc", layer="inner", kind="allocate")]),
               counts=dict(entries=[count, count]))
    summary, apps = summarize(cases, [row, row, row])
    assert summary["distinct_firmware_hashes"] == 1
    assert apps[0]["busiest_entry_calls"] == 5
    assert apps[0]["verified_runs"] == 3
    assert len(apps[0]["entries"]) == 2
