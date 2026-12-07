"""Outcome adapter for code-change review: did the change turn out to be bad?

Payload::

    {"bad_change": true, "revealed_facts": {"ci.tests_failed": 2, ...}}

A bad change (a defect or a leaked secret) shows up as an incident after it is merged,
or is found when the observation window closes (a clean re-run, a later review). An
approval (merge) was right if the change was not bad; a denial (request changes) was
right if it was. An escalation is not judged. As with loans, a real deployment rarely
learns what an unmerged change would have done; the simulator reveals it.
"""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, StrictBool

from core.contracts import AuditTrace, Decision, Outcome, OutcomeReport
from core.contracts.common import ScalarValue
from plugins.outcomes._common import build_outcome, parse_payload

TARGET = "change.bad"


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bad_change: StrictBool
    revealed_facts: dict[str, ScalarValue] = {}


class ChangeOutcomeAdapter:
    name: ClassVar[str] = "change_outcome"
    version: ClassVar[str] = "1.0.0"

    def outcome(self, report: OutcomeReport, trace: AuditTrace) -> Outcome:
        p = parse_payload(_Payload, report.payload, self.name)
        return build_outcome(
            self.name, report, trace, target=TARGET, actual=p.bad_change, revealed=p.revealed_facts
        )

    def judge(self, trace: AuditTrace, outcome: Outcome) -> bool | None:
        return self.judge_decision(trace.proposal.proposed_decision, outcome)

    def judge_decision(self, decision: Decision, outcome: Outcome) -> bool | None:
        bad = outcome.actual is True
        if decision is Decision.APPROVE:
            return not bad
        if decision is Decision.DENY:
            return bad
        return None
