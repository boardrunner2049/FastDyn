"""Task-local gains survive dilution while workload regressions still veto promotion."""

from __future__ import annotations

from dataclasses import replace

import pytest

from scopt.task_selection import TaskEvidence, evaluate_tasks


def evidence():
    return [TaskEvidence("control", True, 300, 1000, 8, 5, 11, 20),
            TaskEvidence("navigation", True, 0, 2000, 0, -0.3, 0.3, 20)]


def decide(rows, **kwargs):
    return evaluate_tasks(rows, required_tasks=("control", "navigation"),
                          regression_tolerance_pct=1, **kwargs)


def test_important_task_gain_survives_neutral_mission():
    result = decide(evidence(), mission={"gain_pct": 0, "interval": [-1, 1]})
    assert result["decision"] == "promote"
    assert result["winning_tasks"] == ["control"]
    assert result["tasks"][0]["affected_coverage_pct"] == 30


def test_neutral_pass_remains_eligible():
    rows = [replace(row, throughput_gain_pct=0, gain_lower_pct=-0.3, gain_upper_pct=0.3)
            for row in evidence()]
    assert decide(rows)["decision"] == "eligible"


def test_gain_cannot_hide_regression_or_missing_guard():
    control, navigation = evidence()
    assert decide([control])["decision"] == "eligible"
    assert decide([control, replace(navigation, comparable=False)])["decision"] == "eligible"
    assert decide([control, replace(navigation, throughput_gain_pct=-5,
                                   gain_lower_pct=-6, gain_upper_pct=-4)])["decision"] == "reject"
    assert decide([control, replace(navigation, gain_lower_pct=-3)])["decision"] == "eligible"


def test_unaffected_task_gain_cannot_qualify_pass():
    rows = [replace(row, affected_work=0) for row in evidence()]
    assert decide(rows)["winning_tasks"] == []


@pytest.mark.parametrize("change", [{"affected_work": 1001}, {"throughput_gain_pct": float("nan")},
                                    {"total_work": 0}, {"repetitions": 1}])
def test_invalid_coverage_or_statistics_rejected(change):
    rows = evidence()
    with pytest.raises(ValueError):
        decide([replace(rows[0], **change), rows[1]])


def test_cli_reports_task_gain_without_mission_veto(tmp_path):
    import json
    from click.testing import CliRunner
    from scopt.commands.task_selection import qualify_tasks

    source, output = tmp_path / 'evidence.json', tmp_path / 'report.json'
    source.write_text(json.dumps({'pass': 'cluster-hot', 'required_tasks': ['control', 'navigation'],
                                 'regression_tolerance_pct': 1,
                                 'tasks': [row.__dict__ for row in evidence()],
                                 'mission': {'gain_pct': 0}}))
    result = CliRunner().invoke(qualify_tasks, [str(source), '-o', str(output)])
    assert result.exit_code == 0, result.output
    report = json.loads(output.read_text())
    assert report['decision'] == 'promote'
    assert report['tasks'][0]['affected_coverage_pct'] == 30
    assert report['tasks'][0]['throughput_gain_pct'] == 8
    assert len(report['evidence_sha256']) == 64
