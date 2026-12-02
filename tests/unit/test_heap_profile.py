"""Coverage and ABI preparation gates for the allocator-entry census."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fastdyn.virtual_preprocessing import VirtualPreparationError, prepare_run_preprocessors


def prepare(tmp_path, model, architecture="arm"):
    binary = (Path("tests/binaries/freertos_stm32f429i_discovery/freertos_stm32f429i_discovery.elf")
              if model == "freertos" else Path(f"tests/binaries/rtos/{model}.elf"))
    cpu = SimpleNamespace(binary=str(binary.resolve()), arch=architecture, machine="cortexm",
                          cpu="cortex-m4", symbol_dict={},
                          machine_obj=SimpleNamespace(irq_map={}),
                          plugin_config={"heap_profile": {"enabled": True, "allocator_model": model}})
    machine = SimpleNamespace(cpus=[cpu])
    prepare_run_preprocessors(machine, tmp_path)
    return json.loads((tmp_path / "run-artifacts/heap_profile/manifest.json").read_text()), machine


def test_threadx_counts_one_byte_pool_layer_and_does_not_claim_success(tmp_path):
    data, machine = prepare(tmp_path, "threadx")
    entries = {entry["symbol"]: entry for entry in data["entries"]}
    assert entries["_tx_byte_allocate"]["size_arg"] == 2
    assert "_txe_byte_allocate" not in entries
    assert entries["_tx_block_allocate"]["size_arg"] == -1
    assert data["successes"] is None and data["peak_live_objects"] is None
    assert "_tx_byte_release" in data["missing_symbols"]


def test_zero_symbol_zephyr_profile_exposes_missing_coverage(tmp_path):
    data, machine = prepare(tmp_path, "zephyr")
    assert not data["entries"]
    assert "k_malloc" in data["missing_symbols"]
    rules = next(iter(machine.generated_virtual_rules.values()))
    assert len(rules) == 1 and rules[0].virtual.args == ["-1"]


def test_rtthread_realloc_and_calloc_keep_their_abi_and_layer(tmp_path):
    data, _ = prepare(tmp_path, "rtthread")
    entries = {entry["symbol"]: entry for entry in data["entries"]}
    assert entries["rt_calloc"]["multiplier_arg"] == 1
    assert entries["rt_realloc"]["size_arg"] == 1
    assert entries["rt_memheap_alloc"]["layer"] != entries["rt_malloc"]["layer"]


def test_profile_rejects_unvalidated_architecture(tmp_path):
    with pytest.raises(VirtualPreparationError, match="ARM32"):
        prepare(tmp_path, "threadx", "riscv64")
