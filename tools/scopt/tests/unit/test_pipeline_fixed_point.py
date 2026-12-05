"""The scheduler must revisit earlier passes after later transformations."""
from dataclasses import replace

import pytest

from scopt.manager import PassManager, PassRecord, PipelineError, pipeline_from_mapping
from scopt.model.snapshot import WorkingSet
from scopt.passes.base import Outcome
from tests.synth.fake_snapshot import fake_snapshot


def pipeline(**limits):
    return pipeline_from_mapping({"name": "iteration-test", "fixed_point": limits or {"max_rounds": 8},
        "pass": [{"name": n, "version": 1} for n in ("inline", "specialize", "cleanup")]})


def run_steps(steps, **limits):
    pm = PassManager(fake_snapshot(1), pipeline(**limits))
    uid = pm.initial.unit_ids()[0]
    unit = replace(pm.initial.unit(uid), code=b'A')
    pm.initial = WorkingSet(pm.base, _by_uid={uid: unit}, _order=(uid,))
    seen = []

    def one(index, entry, ws):
        unit = ws.unit(uid)
        code = steps[entry.name].get(unit.code, unit.code)
        seen.append((entry.name, unit.code, code))
        if code != unit.code:
            ws = WorkingSet(pm.base, _by_uid={uid: replace(unit, code=code)},
                            _order=(uid,), generation=ws.generation + 1)
        return PassRecord(index=index, name=entry.name, version=1, params={},
                          params_sha256='test', outcome=Outcome.NO_CHANGE,
                          reason='test', generation=ws.generation), [], ws
    pm._one = one
    return pm.execute(), seen


def test_later_cleanup_exposes_new_inline_opportunity():
    result, seen = run_steps({'inline': {b'A': b'B', b'D': b'E'},
                             'specialize': {b'B': b'C', b'E': b'F'},
                             'cleanup': {b'C': b'D', b'F': b'G'}})
    assert result.working_set.units()[0].code == b'G'
    assert result.convergence['status'] == 'fixed_point'
    assert [r['changed'] for r in result.convergence['rounds']] == [True, True, False]
    assert ('inline', b'D', b'E') in seen


def test_cycle_with_same_round_endpoint_is_not_convergence():
    with pytest.raises(PipelineError, match='cycle'):
        run_steps({'inline': {b'A': b'B'}, 'specialize': {}, 'cleanup': {b'B': b'A'}})


def test_round_exhaustion_is_not_convergence():
    with pytest.raises(PipelineError, match='round budget'):
        run_steps({'inline': {b'A': b'B'}, 'specialize': {}, 'cleanup': {}}, max_rounds=1)


def test_cumulative_growth_is_not_reset_by_cleanup():
    with pytest.raises(PipelineError, match='growth budget'):
        run_steps({'inline': {b'A': b'BBBB', b'D': b'EEEE'},
                   'specialize': {}, 'cleanup': {b'BBBB': b'D'}}, max_growth_bytes=5)


@pytest.mark.parametrize('limits', [{'max_rounds': True}, {'max_rounds': 0},
                                   {'max_growth_bytes': -1}, {'unknown': 1}])
def test_invalid_limits(limits):
    with pytest.raises(PipelineError):
        pipeline(**limits)


def test_unavailable_pass_cannot_report_convergence():
    manager = PassManager(fake_snapshot(1), pipeline())
    with pytest.raises(PipelineError, match='did not complete'):
        manager.execute()
