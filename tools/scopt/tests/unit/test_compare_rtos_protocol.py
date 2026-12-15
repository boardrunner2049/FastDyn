from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_PATH = Path(__file__).resolve().parents[2] / "experiments/hot-loop-inline/compare_rtos.py"


def _load():
    try:
        import fastdyn.compiled_launch  # noqa: F401
    except ImportError:
        sys.path.insert(0, str(_REPO / "src"))
    spec = importlib.util.spec_from_file_location("compare_rtos", _PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ImportError as exc:  # pragma: no cover - environment without FastDyn
        pytest.skip(f"compare_rtos dependencies unavailable: {exc}")
    return module


_M = _load()


@pytest.mark.parametrize("count_args,mode", [([], "1"), (["-icount", "shift=0"], "icount")])
def test_stage_keeps_plugin_outputs_in_each_replay_directory(tmp_path, count_args, mode):
    source = tmp_path / "source.json"
    source.write_text(json.dumps({
        "argv": ["qemu-system-arm", *count_args, "-object", "memory-backend-file,id=input,size=1M,share=off,mem-path=old"],
        "cwd": str(tmp_path),
        "env_set": {"FASTDYN_WORK_DIR": str(tmp_path / "training"),
                    "QEMU_SC_SEALED": "icount", "QEMU_SC_TRUSTED": "1",
                    "QEMU_SC_PROFILE": "training.qprof", "QEMU_SC_PROFILE_PHASES": "training@0x20",
                    "QEMU_SC_V7_STATS": "training.json",
                    "QEMU_SC_STABLE_PLUGIN_LAYOUT": "1"},
    }))
    sample = tmp_path / "sample"
    sample.write_bytes(b"input")
    for name, cache in [("uncached", None), ("candidate", tmp_path / "cache.sc")]:
        directory = tmp_path / name
        _M.stage({"launch": str(source), "sealed": cache is not None}, sample, directory, cache)
        env = json.loads((directory / "launch.json").read_text())["env_set"]
        assert env.get("QEMU_SC_SEALED") == (mode if cache else None)
        assert env.get("QEMU_SC_TRUSTED") == ("1" if cache else None)
        assert not {"QEMU_SC_PROFILE", "QEMU_SC_PROFILE_PHASES", "QEMU_SC_V7_STATS"} & env.keys()
        assert env["QEMU_SC_STABLE_PLUGIN_LAYOUT"] == "1"
        assert Path(env["FASTDYN_WORK_DIR"]) == directory
        assert Path(env["FASTDYN_TIMING_FILE"]) == directory / "window.jsonl"


def test_execute_times_the_selected_guest_marker(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    log = "Reg 0:0x1\n" * 16 + "[BENCH][fw] elapsed_ns=73\n[BENCH][compute] elapsed_ns=49\n"
    monkeypatch.setattr(_M.subprocess, "run", lambda *a, **kw: CompletedProcess([], 0, log, ""))
    assert _M.execute(tmp_path, "default")[0] == 73
    assert _M.execute(tmp_path, "counted", benchmark_tag="compute")[0] == 49
    with pytest.raises(RuntimeError):
        _M.execute(tmp_path, "missing", benchmark_tag="absent")


def _plan(comparisons, **extra):
    arms = {name: {"launch": f"/x/{name}.json", "cache": f"/x/{name}.sc", "sealed": True}
            for name in ("sealed", "pgo", "looper", "v2")}
    return {"arms": arms, "comparisons": comparisons, "cases": {"a": {}, "b": {}},
            "blocks": 8, "seed": 11, **extra}


def test_resolve_aa_picks_most_frequent_reference():
    plan = _plan([["v2", "sealed"], ["pgo", "sealed"], ["v2", "looper"]])
    assert _M.resolve_aa(plan) == ("v2-aa", "v2")
    plan = _plan([["sealed", "pgo"], ["v2", "looper"]])
    assert _M.resolve_aa(plan) == ("sealed-aa", "sealed")  # tie: first occurrence


def test_resolve_aa_options():
    comparisons = [["sealed", "pgo"]]
    assert _M.resolve_aa(_plan(comparisons, aa_control=False)) is None
    assert _M.resolve_aa(_plan(comparisons), disabled=True) is None
    assert _M.resolve_aa(_plan(comparisons, aa_control="pgo")) == ("pgo-aa", "pgo")
    assert _M.resolve_aa(_plan(comparisons, aa_name="twin")) == ("twin", "sealed")
    with pytest.raises(ValueError):
        _M.resolve_aa(_plan(comparisons, aa_name="pgo"))
    with pytest.raises(ValueError):
        _M.resolve_aa(_plan(comparisons, aa_control="missing"))


def test_resolve_aa_reuses_a_written_plan():
    plan = _plan([["sealed", "pgo"]])
    plan["arms"]["sealed-aa"] = dict(plan["arms"]["sealed"])
    plan["aa_control_resolved"] = {"arm": "sealed-aa", "reference": "sealed"}
    assert _M.resolve_aa(plan) == ("sealed-aa", "sealed")
    plan["arms"]["sealed-aa"]["cache"] = "/other.sc"
    with pytest.raises(ValueError):
        _M.resolve_aa(plan)


def _times(plan, scale):
    times = {}
    for b in range(plan["blocks"]):
        for arm in plan["arms"]:
            for i, case in enumerate(plan["cases"]):
                times[b, arm, case] = int((1000 + 10 * i + (b % 3)) * scale.get(arm, 1.0))
    return times


def test_summarize_keeps_legacy_keys_and_adds_protocol_fields():
    plan = _plan([["sealed", "pgo"], ["sealed", "v2"]])
    plan["arms"]["sealed-aa"] = dict(plan["arms"]["sealed"])
    times = _times(plan, {"pgo": 1.05, "v2": 1.001})
    for (b, arm, case), ns in times.items():
        if arm == "sealed-aa":  # a +/-2% harness floor
            times[b, arm, case] = int(ns * (1.02 if b % 2 else 0.98))
    report = _M.summarize(times, plan, ("sealed-aa", "sealed"))
    pgo = report["paired"]["sealed/pgo"]
    assert set(pgo) >= {"median", "interval", "blocks", "n_blocks", "blocks_above_one",
                        "sign_test_p", "underpowered", "within_noise", "verdict"}
    assert len(pgo["blocks"]) == 8 and pgo["median"] < 1
    assert pgo["verdict"] == "below_floor"
    assert report["paired"]["sealed/v2"]["verdict"] == "within_noise"
    floor = report["noise_floor"]
    assert floor["arm"] == "sealed-aa" and floor["band"][0] < 0.99 < 1.01 < floor["band"][1]
    assert report["primary_statistic"] == "paired_block_ratio_median"
    assert set(report["case_ms"]) == {"a", "b"} and "sealed-aa" in report["mean_median_ms"]
    # Deterministic for a given plan seed.
    assert _M.summarize(times, plan, ("sealed-aa", "sealed")) == report


def test_summarize_marks_six_blocks_underpowered():
    plan = _plan([["sealed", "pgo"]], blocks=6)
    report = _M.summarize(_times(plan, {"pgo": 1.05}), plan)
    assert report["noise_floor"] is None
    assert report["paired"]["sealed/pgo"]["verdict"] == "underpowered"


def test_check_aa_identity():
    ident = {"launch": {"path": "/l", "sha256": "1"}, "qemu": {"path": "/q", "sha256": "2"},
             "cache_copy": {"path": "/a/cache.sc", "sha256": "3"}}
    good = {"sealed": ident, "sealed-aa": dict(ident, cache_copy={"path": "/b/cache.sc",
                                                                  "sha256": "3"})}
    _M.check_aa_identity(good, ("sealed-aa", "sealed"))
    for bad in ({"path": "/a/cache.sc", "sha256": "3"}, {"path": "/b/cache.sc", "sha256": "4"}):
        with pytest.raises(RuntimeError):
            _M.check_aa_identity({"sealed": ident, "sealed-aa": dict(ident, cache_copy=bad)},
                                 ("sealed-aa", "sealed"))


def test_arm_env_accepts_runtime_switches_only():
    assert _M.arm_env({}) == {}
    env = {"QEMU_SC_V7_EXPERIMENT": "no-trusted-exit-chain"}
    assert _M.arm_env({"env": env}) == env
    for bad in ({"QEMU_SC_SEALED": "0"}, {"QEMU_SC_V7_STATS": "/x"}, {"PATH": "/x"},
                {"QEMU_SC_V7_EXPERIMENT": 1}, ["QEMU_SC_V7_EXPERIMENT"]):
        with pytest.raises(ValueError):
            _M.arm_env({"env": bad})


def test_check_aa_identity_compares_env():
    ident = {"launch": {"path": "/l", "sha256": "1"},
             "cache_copy": {"path": "/a/cache.sc", "sha256": "3"},
             "env": {"QEMU_SC_V7_EXPERIMENT": "no-trusted-exit-chain"}}
    copy = dict(ident, cache_copy={"path": "/b/cache.sc", "sha256": "3"})
    _M.check_aa_identity({"x": ident, "x-aa": copy}, ("x-aa", "x"))
    with pytest.raises(RuntimeError):
        _M.check_aa_identity({"x": ident, "x-aa": dict(copy, env={})}, ("x-aa", "x"))


def test_region_identity_check_only_for_firmware_directories():
    assert _M.has_firmware_directory(1)                      # plain trusted v7
    assert _M.has_firmware_directory((1 << 31) | (1 << 30) | 0xF)  # composed v7
    assert not _M.has_firmware_directory(0)                  # plain sealed cache
    assert not _M.has_firmware_directory((1 << 31) | 0xD)    # sc6-only (6 + B3)
