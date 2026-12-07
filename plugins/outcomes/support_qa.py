"""Outcome adapter for product-support answers: was the answer that was sent right?

Payload::

    {"revealed_facts": {"product.warranty_months": 24}}

A customer who comes back (a warranty claim, a follow-up) reveals the true facts the
answer was about. Unlike a loan or a refund, whether an answer was right depends on what
it *says*, not only on the decision to send it: the adapter compares the answer's
claims on the answered fields with the revealed facts. The outcome's ``actual`` is the
true warranty.

- ``judge``: the proposal as made. An approval (send the answer) was right if every
  answered field it claims matches; it cannot be judged if it claims none of them.
  An escalation is not judged.
- ``judge_proposal``: the same, for any proposal (a re-run or reference agent's), so
  counterfactual answers are judged by their content.
- ``judge_decision``: a bare decision without its answer cannot be judged (None).
"""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from core.contracts import AuditTrace, Decision, DecisionProposal, Outcome, OutcomeReport
from core.contracts.common import ScalarValue
from plugins.outcomes._common import build_outcome, parse_payload

TARGET = "product.warranty_months"
#: The fields an answer states, and how far a number may be off and still be right.
ANSWER_FIELDS: dict[str, float] = {"product.warranty_months": 0.5}


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revealed_facts: dict[str, ScalarValue]


def _agrees(stated: ScalarValue, actual: ScalarValue, tolerance: float) -> bool:
    def number(x: ScalarValue) -> bool:
        return isinstance(x, int | float) and not isinstance(x, bool)

    if number(stated) and number(actual):
        return abs(float(stated) - float(actual)) <= tolerance  # type: ignore[arg-type]
    return stated == actual


class AnswerFeedbackAdapter:
    name: ClassVar[str] = "answer_feedback"
    version: ClassVar[str] = "1.0.0"

    def outcome(self, report: OutcomeReport, trace: AuditTrace) -> Outcome:
        p = parse_payload(_Payload, report.payload, self.name)
        return build_outcome(
            self.name,
            report,
            trace,
            target=TARGET,
            actual=p.revealed_facts.get(TARGET),
            revealed=p.revealed_facts,
        )

    def judge(self, trace: AuditTrace, outcome: Outcome) -> bool | None:
        return self.judge_proposal(trace.proposal, outcome)

    def judge_proposal(self, proposal: DecisionProposal, outcome: Outcome) -> bool | None:
        if proposal.proposed_decision is not Decision.APPROVE:
            return None
        verdicts = [
            _agrees(c.value, outcome.revealed_facts[c.field], ANSWER_FIELDS[c.field])
            for c in proposal.claims
            if c.field in ANSWER_FIELDS and outcome.revealed_facts.get(c.field) is not None
        ]
        return all(verdicts) if verdicts else None

    def judge_decision(self, decision: Decision, outcome: Outcome) -> bool | None:
        return None
