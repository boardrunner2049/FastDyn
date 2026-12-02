from collections import Counter
from itertools import pairwise, permutations
from pathlib import Path
import sys

import pytest

tools = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(tools / 'scopt'))
sys.path.insert(0, str(tools / 'trebuchet' / 'lib'))
import freertos_stages as bench


def test_every_case_balances_order_and_previous_arm():
    cases = [('w', 1), ('other', 2)]
    blocks = bench.design(cases)
    for case in cases:
        sequences = [dict(block)[case] for block in blocks]
        assert all(Counter(column) == dict.fromkeys(bench.ARMS, 2) for column in zip(*sequences, strict=True))
        assert Counter(p for seq in sequences for p in pairwise(seq)) == dict.fromkeys(permutations(bench.ARMS, 2), 2)


def test_throughput_uses_matched_input_ratios_and_equal_workload_weights():
    samples = {}
    for b in range(1, bench.BLOCKS + 1):
        for i in range(1, 4):
            for n, speedup in [('one', 1), ('four', 4)]:
                ns = dict.fromkeys(bench.ARMS, b * i * 400)
                ns['full'] //= speedup
                samples[b, n, i] = ns
    report = bench.summarize(samples)
    assert len(report) == 6
    assert report['full-vs-fastdyn']['suite']['change_pct'] == pytest.approx(100)
    assert report['fastdyn-vs-stock']['suite']['change_pct'] == 0


def test_plugin_contract_rejects_changed_virtuals(tmp_path):
    import json

    plugin = tmp_path / 'libfastdyn.so'
    plugin.write_bytes(b'release')
    content = {}
    for k in ('dev', 'virtual', 'modifier'):
        p = tmp_path / k
        p.write_bytes(b'{}' if k == 'dev' else b'')
        content[k] = {'path': str(p), 'sha256': bench.digest(p)}
    arg = ','.join([str(plugin), *(f"{k}={v['path']}" for k, v in content.items())])
    data = {'path': str(plugin), 'sha256': bench.digest(plugin), 'argument': arg, 'content': content}
    contract = tmp_path / 'plugin.json'
    contract.write_text(json.dumps(data))
    assert bench.checked_plugin(contract) == data
    (tmp_path / 'virtual').write_bytes(b'changed')
    with pytest.raises(ValueError, match='virtual path or content hash mismatch'):
        bench.checked_plugin(contract)
