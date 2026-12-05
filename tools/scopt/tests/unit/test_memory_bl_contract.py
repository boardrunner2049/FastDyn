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


@pytest.mark.parametrize('plugin', sorted(contract._FREERTOS_PLUGINS))
def test_freertos_board_relocation_still_binds_captured_config_image_and_hooks(tmp_path, monkeypatch, plugin):
    from scopt.canon import canonical_json, sha256_id
    from scopt.run.toml_rewrite import normalized_config, normalized_config_sha256

    template = ('[Machine]\nqemu_path="{qemu}"\n[[CPU.cpu0]]\n'
                'cpu="cortex-m3"\nbinary="{elf}"\nplugin_library="{plugin}"\n')
    reviewed = template.format(qemu='@qemu', elf='@binary', plugin='@plugin_library')
    config_id = sha256_id(canonical_json(normalized_config(reviewed)))
    devices, memory = contract._FREERTOS_PLATFORM
    runtime = {'plugin_sha256': plugin}
    bundle = {'image_hash': 'elf-digest', 'instrumentation_hash': 'hook-digest',
              'device_model_hash': devices, 'memory_map_hash': memory}
    monkeypatch.setattr(contract, '_FREERTOS_IMAGES', {(config_id, 'elf-digest', 'hook-digest')})
    for path in ('/original', '/relocated'):
        text = template.format(qemu=path+'/qemu', elf=path+'/image', plugin=path+'/plugin')
        (tmp_path/'run.toml').write_text(text)
        runtime['normalized_config_sha256'] = normalized_config_sha256(text)
        assert contract._reviewed_freertos(runtime, bundle, tmp_path)
        assert not contract._reviewed_freertos({**runtime, 'plugin_sha256': 'unknown'}, bundle, tmp_path)
        for name in bundle:
            assert not contract._reviewed_freertos(runtime, {**bundle, name: 'changed'}, tmp_path)
    (tmp_path/'run.toml').write_text(text.replace('cortex-m3', 'cortex-m4'))
    assert not contract._reviewed_freertos(runtime, bundle, tmp_path)
    runtime['normalized_config_sha256'] = normalized_config_sha256((tmp_path/'run.toml').read_text())
    assert not contract._reviewed_freertos(runtime, bundle, tmp_path)
