"""Outcome adapter for refund requests: did the refund turn out to be due?

Payload::

    {"refund_due": false, "revealed_facts": {"shipment.delivered": true, ...}}

The dispute process (a chargeback, the carrier's investigation, the parcel turning up)
settles whether the customer was owed the refund, weeks after the request. An approval
was right if the refund was due; a denial was right if it was not. An escalation is not
judged (a person decided the case).
"""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, StrictBool

from core.contracts import AuditTrace, Decision, Outcome, OutcomeReport
from core.contracts.common import ScalarValue
from plugins.outcomes._common import build_outcome, parse_payload

TARGET = "refund.due"


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refund_due: StrictBool
    revealed_facts: dict[str, ScalarValue] = {}


class RefundResolutionAdapter:
    name: ClassVar[str] = "refund_resolution"
    version: ClassVar[str] = "1.0.0"

    def outcome(self, report: OutcomeReport, trace: AuditTrace) -> Outcome:
        p = parse_payload(_Payload, report.payload, self.name)
        return build_outcome(
            self.name, report, trace, target=TARGET, actual=p.refund_due, revealed=p.revealed_facts
        )

    def judge(self, trace: AuditTrace, outcome: Outcome) -> bool | None:
        return self.judge_decision(trace.proposal.proposed_decision, outcome)

    def judge_decision(self, decision: Decision, outcome: Outcome) -> bool | None:
        due = outcome.actual is True
        if decision is Decision.APPROVE:
            return due
        if decision is Decision.DENY:
            return not due
        return None
