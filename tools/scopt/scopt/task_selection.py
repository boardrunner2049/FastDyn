"""Qualify native optimizations using their affected tasks and regression guards."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable


@dataclass(frozen=True)
class TaskEvidence:
    """Paired throughput evidence for a predeclared task or hot region.

    Confidence bounds must account for the campaign's multiple comparisons.
    Coverage counts describe executed work touched by the transformation, not
    the fraction of static TBs that happened to be rewritten.
    """

    name: str
    important: bool
    affected_work: int
    total_work: int
    throughput_gain_pct: float
    gain_lower_pct: float
    gain_upper_pct: float
    repetitions: int
    comparable: bool = True

    def report(self) -> dict:
        """Return throughput and coverage together, without mission weighting."""
        if (not isinstance(self.name, str) or not self.name
                or type(self.important) is not bool or type(self.comparable) is not bool
                or type(self.repetitions) is not int
                or type(self.affected_work) is not int
                or type(self.total_work) is not int or self.total_work <= 0
                or not 0 <= self.affected_work <= self.total_work
                or self.repetitions < 2
                or not all(math.isfinite(x) for x in
                           (self.throughput_gain_pct, self.gain_lower_pct, self.gain_upper_pct))
                or not -100 < self.gain_lower_pct <= self.throughput_gain_pct <= self.gain_upper_pct):
            raise ValueError(f"invalid task evidence: {self.name}")
        return {**self.__dict__, "affected_coverage_pct": 100 * self.affected_work / self.total_work}


def evaluate_tasks(tasks: Iterable[TaskEvidence], *, required_tasks: Iterable[str],
                   regression_tolerance_pct: float, mission: dict | None = None) -> dict:
    """Promote a task win only with complete, noninferior regression guards.

    A neutral aggregate cannot veto a task win. Missing/uncertain task evidence
    keeps a pass eligible for evaluation rather than declaring it ineffective.
    The regression tolerance is a campaign input, never an implicit constant.
    """
    if not math.isfinite(regression_tolerance_pct) or not 0 <= regression_tolerance_pct < 100:
        raise ValueError("regression tolerance must be finite and in [0, 100)")
    rows = [task.report() for task in tasks]
    names = [row["name"] for row in rows]
    required = set(required_tasks)
    if len(set(names)) != len(names) or not required or not required.issuperset(names):
        raise ValueError("task evidence must uniquely match the predeclared evaluation set")
    missing = sorted(required - set(names))
    gains = [row["name"] for row in rows if row["important"] and row["affected_work"] > 0
             and row["gain_lower_pct"] > 0 and row["comparable"]]
    regressions = [row["name"] for row in rows
                   if row["gain_upper_pct"] < -regression_tolerance_pct and row["comparable"]]
    uncertain = [row["name"] for row in rows
                 if row["gain_lower_pct"] < -regression_tolerance_pct or not row["comparable"]]
    if regressions:
        decision, reason = "reject", "meaningful_task_regression"
    elif missing or uncertain:
        decision, reason = "eligible", "task_evidence_incomplete"
    elif gains:
        decision, reason = "promote", "reproducible_important_task_gain"
    else:
        decision, reason = "eligible", "no_demonstrated_task_gain"
    return {"schema": "scopt.task-selection/1", "decision": decision, "reason": reason,
            "tasks": rows, "required_tasks": sorted(required), "missing_tasks": missing,
            "winning_tasks": gains, "regressing_tasks": regressions,
            "uncertain_tasks": uncertain, "regression_tolerance_pct": regression_tolerance_pct,
            "mission_context": mission}
