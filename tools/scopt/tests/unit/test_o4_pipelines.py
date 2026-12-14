"""Contracts of the emulator preset and its instruction-counted runtime."""

from dataclasses import replace

from scopt.manager import DEFAULT_DISABLED_PASSES, PIPELINES_DIR, PassManager, R, load_pipeline
from scopt.manager_b3 import B3Env
from tests.synth.fake_snapshot import fake_snapshot

_CHAIN_PASSES = {"specialize-returns", "chain-returns", "chain-static"}


def test_o4_has_one_canonical_definition():
    assert {p.stem for p in PIPELINES_DIR.glob("O4*.toml")} == {"O4"}
    assert load_pipeline("O4").name == "O4"


def test_emulator_uses_fixed_point_host_inlining_and_public_tbs():
    pl = load_pipeline("O4")
    entries = {e.name: e for e in pl.passes}
    assert pl.fixed_point["max_rounds"] > 1
    assert entries["host-inline"].params["mode"] == "maximal"
    assert entries["host-inline"].params["trusted_selected_root"]
    assert entries["host-inline"].params["hot_site_policy"] == "trace-or-firmlooper"
    from scopt.manager import default_pass_registry
    from scopt.passes.base import EditKind

    assert "firmware-inline" not in default_pass_registry().names()
    for path in PIPELINES_DIR.rglob("*.toml"):
        preset = load_pipeline(path)
        assert all(e.name != "firmware-inline" for e in preset.passes)
        assert {cap.name for cap in preset.allowed_capabilities} <= EditKind.__members__.keys()


def test_o4_runs_chaining_without_explicit_enable():
    # Exercise pass selection on a short synthetic capture.
    pl = replace(load_pipeline("O4"), fixed_point={})
    assert {e.name for e in pl.passes if e.enabled} == DEFAULT_DISABLED_PASSES.intersection(
        e.name for e in pl.passes) == _CHAIN_PASSES
    pm = PassManager(fake_snapshot(2), pl, b3=B3Env())
    assert pm.disabled_by_default == frozenset()
    run = pm.execute()
    for name in _CHAIN_PASSES:
        assert run.outcome(name).reason not in (R.DISABLED_BY_DEFAULT, R.ABLATION_DISABLED)


def test_irq_contract_keeps_live_interrupts_and_counts_with_same_public_policy():
    emulator = load_pipeline("O4")
    irq = load_pipeline(PIPELINES_DIR / "runtime/irq.toml")
    assert irq.name == emulator.name and irq.pipeline_id != emulator.pipeline_id
    assert irq.allowed_capabilities == emulator.allowed_capabilities
    assert emulator.passes == irq.passes
