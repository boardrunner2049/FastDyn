import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runner"))
from arducopter_task_report import ARMS, summarize


def campaign(root):
    cases = []
    for block in (1, 2):
        for arm in ARMS:
            # Vary the work mix while holding each task's active service cost fixed.
            calls = [10, 1] if arm == "fastdyn-o0" else [10, 9]
            costs = [100 if arm == "scopt" else 200, 1000]
            tasks = [{"calls": n, "samples": n, "active_ns": n * cost} for n, cost in zip(calls, costs)]
            cases.append(
                dict(
                    block=block,
                    arm=arm,
                    step_ns=10,
                    observed_ticks=10,
                    missed_ticks=0,
                    kept_ticks=10,
                    window_ns=50000,
                    runnable_ns=40000,
                    tasks=tasks,
                )
            )
            folder = root / f"block-{block:02d}-{arm}"
            folder.mkdir()
            for name, receipt in (
                ("result", {"valid": True}),
                ("vcpu", {"wall_ns": 50000, "running_ns": 40000, "runnable_wait_ns": 0}),
                ("restore", {"records_validated": 1, "all": {"attempted": 1}}),
            ):
                (folder / f"{name}.json").write_text(json.dumps(receipt))
    path = root / "cases.json"
    path.write_text(json.dumps({"names": ["fast*", "occasional"], "artifact": "fixture", "cases": cases}))
    return path


def test_per_task_capacity_and_fixed_work_mix(tmp_path):
    campaign(tmp_path)
    report = summarize(tmp_path)
    # The input completion vector costs 3000 ns on plain and 2000 ns on scopt.
    assert report["fixed_mix"]["scopt"]["percent"] == pytest.approx(50)
    assert report["fixed_mix"]["warm"]["percent"] == pytest.approx(0)
    assert report["tasks"][0]["full_vs_plain"]["percent"] == pytest.approx(100)
    assert report["tasks"][1]["full_vs_plain"]["percent"] == pytest.approx(0)
    assert report["matched_tasks"] == 2


def test_missing_fast_callback_invalidates_a_sweep(tmp_path):
    path = campaign(tmp_path)
    doc = json.loads(path.read_bytes())
    doc["cases"][0]["tasks"][0]["calls"] -= 1
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="fast-task counters"):
        summarize(tmp_path)


def test_immutable_campaign_requires_matching_receipts(tmp_path):
    path = campaign(tmp_path)
    doc = json.loads(path.read_bytes())
    doc["immutable_firmware"] = True
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="guest-code policy"):
        summarize(tmp_path)
    for arm in ("scopt", "warm"):
        for receipt in tmp_path.glob(f"block-*-{arm}/restore.json"):
            stats = json.loads(receipt.read_bytes())
            receipt.write_text(json.dumps(dict(stats, immutable_firmware=True, guest_hash_checks=0)))
    assert summarize(tmp_path)["immutable_firmware"] is True
