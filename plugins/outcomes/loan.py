"""Outcome adapter for consumer loans: did the borrower default within 12 months?

Payload::

    {"defaulted": true, "revealed_facts": {"applicant.monthly_debt": 2400, ...}}

An approval was right if the loan did not default; a denial was right if it would
have. An escalation is not judged (a person decided the case). Note the selection
problem in real lending: a denied applicant's default is never observed, so real
outcome data only covers approved loans; the simulator reveals both (counterfactual
ground truth), which a real deployment cannot.
"""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, StrictBool

from core.contracts import AuditTrace, Decision, Outcome, OutcomeReport
from core.contracts.common import ScalarValue
from plugins.outcomes._common import build_outcome, parse_payload

TARGET = "loan.default_12m"


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    defaulted: StrictBool
    revealed_facts: dict[str, ScalarValue] = {}


class LoanRepaymentAdapter:
    name: ClassVar[str] = "loan_repayment"
    version: ClassVar[str] = "1.0.0"

    def outcome(self, report: OutcomeReport, trace: AuditTrace) -> Outcome:
        p = parse_payload(_Payload, report.payload, self.name)
        return build_outcome(
            self.name, report, trace, target=TARGET, actual=p.defaulted, revealed=p.revealed_facts
        )

    def judge(self, trace: AuditTrace, outcome: Outcome) -> bool | None:
        return self.judge_decision(trace.proposal.proposed_decision, outcome)

    def judge_decision(self, decision: Decision, outcome: Outcome) -> bool | None:
        defaulted = outcome.actual is True
        if decision is Decision.APPROVE:
            return not defaulted
        if decision is Decision.DENY:
            return defaulted
        return None
