import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

tools = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(tools / 'scopt'))
sys.path.insert(0, str(tools / 'trebuchet' / 'lib'))
import freertos_stock as bench


@pytest.mark.parametrize(('frequency', 'vectors'), [('168 MHz', 48), ('25 MHz', 256), ('25 MHz', 48)])
def test_live_hardware_check_reads_systick_and_nvic(monkeypatch, frequency, vectors):
    tree = (f'dev: armv7m_systick, id ""\n  clock-in "cpuclk" freq_hz={frequency}\n'
            f'dev: armv7m_nvic, id ""\n  num-irq = {vectors} (0x{vectors:x})\n')
    monkeypatch.setattr(bench.subprocess, 'run', lambda *a, **kw: SimpleNamespace(stdout=json.dumps({'return': tree})))
    if (frequency, vectors) == ('25 MHz', 48):
        assert bench.verify_hardware([], {}) == {'systick_hz': 25_000_000, 'external_irqs': 32}
    else:
        with pytest.raises(ValueError, match='unexpected realized hardware'):
            bench.verify_hardware([], {})


@pytest.mark.parametrize("pipeline", [
    {"pipeline": "O4", "runtime_mode": "sealed"},
    {"pipeline": "O4-emu", "runtime_mode": "sealed"},
    {"pipeline": "O4"},
])
def test_capture_geometry_part_of_timed_artifact(tmp_path, pipeline):
    artifact = tmp_path / ('a' * 64)
    artifact.mkdir()
    image = tmp_path / 'firmware.elf'
    image.write_bytes(b'guest')
    def write(target, value):
        target.write_text(json.dumps(value))
    capture = tmp_path / 'capture.toml'
    generic = '[Machine]\n[[CPU.cpu0]]\ncpu="cortex-m3"\nmachine="cortexm"\n'
    capture.write_text(generic)
    write(artifact / 'cache.sc.scopt.json', {'bundle_id': 'b', 'runtime_identity_id': 'r',
                                              'x_firmware_artifact_id8': '123', 'x_helper_spec': True})
    write(artifact / 'bundle.json', {'bundle_id': 'b', 'image_hash': bench.digest(image)})
    write(artifact / 'runtime_identity.json', {'normalized_config_sha256': bench.normalized_config_sha256(generic),
                                               'qemu_sha256': 'q', 'runtime_identity_id': 'r'})
    receipt = tmp_path / 'optimization.json'
    write(receipt, {'artifact_dir': str(artifact), 'artifact_id': 'sha256:' + artifact.name, 'status': 'published',
                    'o4': {**pipeline, 'helper_spec': {'enabled': True}}, 'passes': [{'pass': 'firmware-inline',
                                                                         'stats': {'whopr_partitions': 4}}]})
    spec = {'capture_config': capture, 'optimization': receipt, 'optimized_elf': image}
    with pytest.raises(ValueError, match='recapture'):
        bench.qualification(spec, 'q')
    capture.write_text(generic + '[Machine.properties]\nnum-irq=32\nsysclk-hz=25000000\n')
    with pytest.raises(ValueError, match='identity'):
        bench.qualification(spec, 'q')
    write(artifact / 'runtime_identity.json', {'normalized_config_sha256': bench.normalized_config_sha256(capture.read_text()),
                                               'qemu_sha256': 'q', 'runtime_identity_id': 'r'})
    assert bench.qualification(spec, 'q') == bench.BenchmarkCache(artifact / 'cache.sc', '123', True)
    published = json.loads(receipt.read_text())
    published['o4']['lowering'] = 'public-tbs'
    published['passes'] = [{'pass': 'chain-static'}]
    write(receipt, published)
    metadata = json.loads((artifact / 'cache.sc.scopt.json').read_text())
    metadata.pop('x_firmware_artifact_id8')
    write(artifact / 'cache.sc.scopt.json', {**metadata, 'x_ext_artifact_id8': '456'})
    assert bench.qualification(spec, 'q') == bench.BenchmarkCache(artifact / 'cache.sc', '456', True)

    published['o4']['helper_spec']['captured_enabled'] = False
    published['o4']['specialize_helper_calls'] = {'enabled': True, 'public_sites': 3}
    write(receipt, published)
    metadata.pop('x_helper_spec')
    metadata['x_specialize_helper_calls'] = {'public_sites': 3}
    write(artifact / 'cache.sc.scopt.json', {**metadata, 'x_ext_artifact_id8': '456'})
    current = bench.qualification(spec, 'q')
    assert current.extension_id == '456'
    assert 'QEMU_TCG_HELPER_SPECIALIZE' not in current.sealed_environment()

    from scopt.formats.artifact import manifest_bytes, read_artifact
    write(artifact / 'cache.sc.scopt.json', metadata)
    (artifact / 'cache.sc').write_bytes(b'public TBs')
    (artifact / 'MANIFEST.sha256').write_bytes(manifest_bytes(artifact))
    published['artifact_id'] = read_artifact(artifact).artifact_id
    renamed = artifact.with_name(published['artifact_id'].removeprefix('sha256:'))
    artifact.rename(renamed)
    published['artifact_dir'] = renamed.name
    write(receipt, published)
    current = bench.qualification(spec, 'q')
    assert current == bench.BenchmarkCache(renamed / 'cache.sc', None, False)
    current.path.write_bytes(b'wrong TBs')
    with pytest.raises(ValueError, match='public cache bytes'):
        bench.qualification(spec, 'q')


def test_public_sealed_admission_requires_actual_restores(tmp_path):
    settings = bench.sealed_stats_files(tmp_path)
    Path(settings['QEMU_SC_V7_STATS']).write_text(json.dumps({
        'sealed_runtime': 'legacy', 'immutable_firmware': True, 'guest_hash_checks': 0,
        'user_trusted_input': True, 'loaded': False,
    }))
    public = {'records_validated': 10, 'immutable_firmware': True, 'guest_hash_checks': 0, 'all': {'attempted': 2}}
    restore = Path(settings['QEMU_SC_RESTORE_STATS'])
    restore.write_text(json.dumps(public))
    artifact = bench.BenchmarkCache(tmp_path / 'cache.sc', None, False)
    assert bench.sealed_admission(artifact, settings)['public'] == public
    public['all']['attempted'] = 0
    restore.write_text(json.dumps(public))
    with pytest.raises(ValueError, match='did not restore'):
        bench.sealed_admission(artifact, settings)


@pytest.mark.parametrize("size", [32, 2048])
def test_replay_uses_captured_code_buffer_size(tmp_path, size):
    from scopt.formats.sc_records import ScHeader
    cache = tmp_path / 'cache.sc'
    header = ScHeader(b'QSCACHE1', 7, 80, size << 20, 0, 0, 1, 0, 4096, 10, 152, 0, 0)
    cache.write_bytes(header.to_bytes(fix_checksum=True))
    argv = bench.qemu_args('qemu', 'image.elf', 'fixture.bin', optimized=True, cache=cache)
    assert argv[argv.index('-accel') + 1] == f'tcg,thread=single,tb-size={size},supercache={cache}'
    control = bench.qemu_args('qemu', 'image.elf', 'fixture.bin', optimized=False,
                              tb_size_mib=bench.cache_buffer_mib(cache))
    assert control[control.index('-accel') + 1] == f'tcg,thread=single,tb-size={size}'
