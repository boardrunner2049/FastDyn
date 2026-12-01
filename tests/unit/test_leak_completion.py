"""Reconcile real report formats, including absent ACKs and interrupted runs."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import signal
from pathlib import Path

import pytest


MODULE = Path(__file__).resolve().parents[2] / 'virtuals/leak_sanitizer/host/completion.py'
spec = importlib.util.spec_from_file_location('leak_completion', MODULE)
completion = importlib.util.module_from_spec(spec)
spec.loader.exec_module(completion)


@pytest.fixture
def campaign(tmp_path):
    profile = dict(input_id='workload', firmware_sha256='hash', configuration_sha256='config',
                   placement='left', root_profile='freertos_queue_v1')
    manifest = dict(profile, expected_checkpoints=2, settings=dict(
        analysis_mode='async', snapshot_bytes=1024, save_all_snapshots=False))
    results = [dict(profile, instance='a'*32, generation=1, candidates=[], status='completed',
                    snapshot_bytes=1024, checkpoint=checkpoint) for checkpoint in (1, 2)]
    (tmp_path / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in results))
    (tmp_path / 'worker.json').write_text(json.dumps(dict(
        captured=2, analyzed=2, failed=0, diagnostic=0, drained=True, unique_candidate_objects=0)))
    (tmp_path / 'capture.json').write_text(json.dumps(dict(
        requested=2, failed=0, pending=0, snapshot_bytes=2048)))
    return manifest


@pytest.mark.parametrize('absent', ['capture.json', 'worker.json', 'results.jsonl'])
def test_each_report_required_for_success(campaign, tmp_path, absent):
    assert completion.reconcile(campaign, tmp_path, 0, False)['status'] == 'completed'
    (tmp_path / absent).unlink()
    result = completion.reconcile(campaign, tmp_path, 0, False)
    assert result['status'] == 'analysis_incomplete' and result['evidence_errors']


def test_failure_preserves_completed_checkpoint_count(campaign, tmp_path):
    rows = (tmp_path / 'results.jsonl').read_text().splitlines()
    (tmp_path / 'results.jsonl').write_text(rows[0] + '\n')
    (tmp_path / 'worker.json').unlink()
    result = completion.reconcile(campaign, tmp_path, -9, False)
    assert result['status'] == 'worker_error'
    assert completion.reconcile(campaign, tmp_path, -9, True)['status'] == 'worker_error'
    assert result['checkpoint_counts']['completed'] == 1 and result['missing_checkpoints'] == 1


def test_missing_ack_or_interruption_prevents_success(campaign, tmp_path):
    assert completion.reconcile(campaign, tmp_path, 0, True)['status'] == 'analysis_incomplete'
    capture = json.loads((tmp_path / 'capture.json').read_text())
    capture['pending'] = 1
    (tmp_path / 'capture.json').write_text(json.dumps(capture))
    assert completion.reconcile(campaign, tmp_path, 0, False)['status'] == 'analysis_incomplete'


def test_duplicated_result_cannot_satisfy_count(campaign, tmp_path):
    first = (tmp_path / 'results.jsonl').read_text().splitlines()[0]
    (tmp_path / 'results.jsonl').write_text((first + '\n') * 2)
    assert completion.reconcile(campaign, tmp_path, 0, False)['status'] == 'analysis_incomplete'


def test_reconciliation_checks_retained_snapshot_contents(campaign, tmp_path):
    path = tmp_path / 'results.jsonl'
    first, second = (json.loads(line) for line in path.read_text().splitlines())
    finding = bytes(first['snapshot_bytes'])
    snapshot_path = tmp_path / f'{first["instance"]}-1-1.fdleak'
    snapshot_path.write_bytes(finding)
    first.update(candidates=[{'allocation_id': 1}], snapshot=snapshot_path.name,
                 snapshot_sha256=hashlib.sha256(finding).hexdigest())
    path.write_text(json.dumps(first) + '\n' + json.dumps(second) + '\n')
    summary_path = tmp_path / 'worker.json'
    summary = json.loads(summary_path.read_text())
    summary['unique_candidate_objects'] = 1
    summary_path.write_text(json.dumps(summary))
    assert completion.reconcile(campaign, tmp_path, 0, False)['status'] == 'completed'

    with snapshot_path.open('r+b') as stream:
        stream.write(b'X')
    result = completion.reconcile(campaign, tmp_path, 0, False)
    assert result['status'] == 'analysis_incomplete'
    assert any('content differs' in error for error in result['evidence_errors'])


@pytest.mark.parametrize('wrong_count', [None, 0, 2])
def test_repeated_candidate_requires_one_unique_object_in_worker_summary(campaign, tmp_path, wrong_count):
    results = tmp_path / 'results.jsonl'
    reports = [json.loads(line) for line in results.read_text().splitlines()]
    for report in reports:
        filename = f'{report["instance"]}-1-{report["checkpoint"]}.fdleak'
        raw = bytes(report['snapshot_bytes'])
        (tmp_path / filename).write_bytes(raw)
        report.update(candidates=[dict(allocation_id=101)], snapshot=filename,
                      snapshot_sha256=hashlib.sha256(raw).hexdigest())
    results.write_text(''.join(json.dumps(report) + '\n' for report in reports))
    worker = tmp_path / 'worker.json'
    summary = json.loads(worker.read_text())
    summary['unique_candidate_objects'] = 1
    worker.write_text(json.dumps(summary))
    assert completion.reconcile(campaign, tmp_path, 0, False)['status'] == 'completed'

    if wrong_count is None:
        del summary['unique_candidate_objects']
    else:
        summary['unique_candidate_objects'] = wrong_count
    worker.write_text(json.dumps(summary))
    result = completion.reconcile(campaign, tmp_path, 0, False)
    assert result['status'] == 'analysis_incomplete'
    assert any('candidate count' in reason for reason in result['evidence_errors'])


def test_terminal_interrupt_keeps_prior_checkpoint_evidence(campaign, tmp_path):
    report = tmp_path / 'results.jsonl'
    report.write_text(report.read_text().splitlines()[0] + '\n')
    (tmp_path / 'worker.json').unlink()
    result = completion.reconcile(campaign, tmp_path, -signal.SIGINT, True)
    assert result['status'] == 'analysis_incomplete'
    assert result['checkpoint_counts']['completed'] == 1
    assert result['missing_checkpoints'] == 1
    assert completion.reconcile(campaign, tmp_path, -signal.SIGINT, False)['status'] == 'worker_error'
    assert completion.reconcile(campaign, tmp_path, -signal.SIGKILL, True)['status'] == 'worker_error'
