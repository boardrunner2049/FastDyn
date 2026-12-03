import pytest

from scopt import memory_bl_contract as contract


def board():
    return (
        {"qemu_sha256": contract._DISPATCH_QEMU, "plugin_sha256": contract._PLUGIN,
         "normalized_config_sha256": contract._ISOLATED_CONFIG,
         "admission": {"cpu_model": "cortex-m4", "exe_sha256": contract._DISPATCH_QEMU,
                       "envlayout_id": contract._DISPATCH_LAYOUT, "tb_start_cb_possible": False}},
        {"target": {"cpu": "cortex-m4", "isa": "armv7-m", "mode": "thumb", "endianness": "little"},
         "device_model_hash": contract._DEVICES, "memory_map_hash": contract._MEMORY,
         "instrumentation_hash": contract._INSTRUMENTATION},
    )


def test_capture_requires_all_reviewed_identities():
    runtime, bundle = board()
    contract.check_memory_board(runtime, bundle)
    for owner, key in [(runtime, 'qemu_sha256'), (runtime, 'plugin_sha256'),
                       (runtime, 'normalized_config_sha256'), (bundle, 'device_model_hash'),
                       (bundle, 'memory_map_hash'), (bundle, 'instrumentation_hash'),
                       (bundle['target'], 'cpu'), (runtime['admission'], 'envlayout_id'),
                       (runtime['admission'], 'tb_start_cb_possible')]:
        original = owner.pop(key)
        with pytest.raises(ValueError, match='no reviewed return contract'):
            contract.check_memory_board(runtime, bundle)
        owner[key] = original


def test_old_runtime_cannot_publish_shared_exit():
    runtime, bundle = board()
    runtime.update(qemu_sha256=contract._QEMU, normalized_config_sha256=contract._CONFIG)
    runtime['admission'].update(exe_sha256=contract._QEMU, envlayout_id=contract._LAYOUT)
    with pytest.raises(ValueError, match='no reviewed return contract'):
        contract.check_memory_board(runtime, bundle)
