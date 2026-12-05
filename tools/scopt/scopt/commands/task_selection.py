"""Report native-pass eligibility from predeclared task-level measurements."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import click

from ..task_selection import TaskEvidence, evaluate_tasks


def register(group: click.Group) -> None:
    """Install the task qualification report command."""
    group.add_command(qualify_tasks)


@click.command('qualify-tasks')
@click.argument('evidence', type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option('--output', '-o', required=True, type=click.Path(dir_okay=False, path_type=Path))
def qualify_tasks(evidence: Path, output: Path) -> None:
    """Evaluate task coverage/throughput; mission timing cannot veto a task win.

    EVIDENCE contains pass, required_tasks, regression_tolerance_pct and tasks
    (TaskEvidence records with adjusted confidence bounds). Optional mission
    data is reported as context only. This does not invent benchmark results
    or silently edit the packaged O4 configuration.
    """
    from ..manager import default_pass_registry

    try:
        raw = evidence.read_bytes()
        doc = json.loads(raw)
        if doc['pass'] not in default_pass_registry().names():
            raise ValueError('unknown pass')
        report = evaluate_tasks((TaskEvidence(**row) for row in doc['tasks']),
                                required_tasks=doc['required_tasks'],
                                regression_tolerance_pct=doc['regression_tolerance_pct'],
                                mission=doc.get('mission'))
        report.update(pass_name=doc['pass'], evidence_sha256=hashlib.sha256(raw).hexdigest())
        output.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"{doc['pass']}: {report['decision']} ({report['reason']}); {output}")
