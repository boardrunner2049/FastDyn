"""Check the leak capture writer contract through normal machine parsing."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

from fastdyn import toml_parser
from fastdyn.fastdyn import Machine
from fastdyn.host import AnalysisSessionPool
from fastdyn.virtual_preprocessing import (
    RUN_PREPROCESSORS, VirtualPreparationError, _run_context_for_cpu,
)

CONFIG = Path('configs/leak_sanitizer/left.toml')
definition = RUN_PREPROCESSORS['leak_sanitizer']
validate = sys.modules[definition.prepare.__class__.__module__].validate_machine_profile


@pytest.fixture
def config_text(monkeypatch):
    monkeypatch.setattr(Machine, 'add_cmsis_svd', lambda *args, **kwargs: None)
    # Admission checks the machine before firmware analysis; use a tracked ELF
    # so this test also runs without building the generated benchmark corpus.
    return CONFIG.read_text().replace('tests/binaries/heap_sanitizer/queue_workload.elf',
                                      'tests/binaries/freertos_stm32f429i_discovery/freertos_stm32f429i_discovery.elf')


def parse_machine(tmp_path, text):
    config = tmp_path / 'machine.toml'
    config.write_text(text)
    return toml_parser.parser(str(tmp_path), 'queue', str(config), '', load_fmu=False).machines['queue']


@pytest.fixture
def machine(tmp_path, config_text):
    return parse_machine(tmp_path, config_text)


def context(machine, tmp_path):
    return _run_context_for_cpu(machine.cpus[0], tmp_path, 'leak_sanitizer', AnalysisSessionPool())


def test_declared_private_anonymous_sram_and_classic_device_accepted(machine, tmp_path):
    validate(context(machine, tmp_path))


@pytest.mark.parametrize(('backend', 'shared'), [
    ('file', True), ('file', False), ('memfd', True), ('ram', True),
])
def test_rejects_unverified_backing_before_worker_or_guest(tmp_path, config_text, backend, shared):
    text = config_text.replace('backend = "ram"', f'backend = "{backend}"')
    backing = tmp_path / 'shared-bank'
    text = text.replace('share = false', f'share = {str(shared).lower()}\nmemory_file = "{backing}"')
    machine = parse_machine(tmp_path, text)
    with pytest.raises(VirtualPreparationError, match='private SRAM'):
        definition.prepare.prepare(context(machine, tmp_path))
    assert not backing.exists()
    assert not (tmp_path / 'run-artifacts/leak_sanitizer').exists()


def test_rejects_additional_bank_even_when_main_is_private(machine, tmp_path):
    machine.add_memory('second', 'ram1', 0x30000000, '32K', 'SRAM', 'RAM', None, False)
    with pytest.raises(VirtualPreparationError, match='exactly one'):
        validate(context(machine, tmp_path))


@pytest.mark.parametrize('capability', ['device_connections', 'user_instruction_rules',
        'debugger', 'host_processes', 'custom_device_configuration', 'machine_property_overrides'])
def test_rejects_configured_external_services_and_overrides(machine, tmp_path, capability):
    device, = machine.devices.values()
    if capability == 'device_connections':
        device.connections.append({'type': 'endpoint', 'name': 'device.py', 'enabled': True})
    elif capability == 'user_instruction_rules':
        machine.cpus[0].modifiers.append('0x8001000,nop')
    elif capability == 'debugger':
        machine.qemu_target_opts.enable_gdb = True
    elif capability == 'host_processes':
        machine.virtual_capabilities.add('host_processes')
    elif capability == 'custom_device_configuration':
        device.config['custom_provider'] = 'unknown'
    else:
        machine.qemu_target_opts.globals = {'cortexm-soc.ram_baseaddr0': 0x21000000}
    with pytest.raises(VirtualPreparationError, match=capability):
        validate(context(machine, tmp_path))
